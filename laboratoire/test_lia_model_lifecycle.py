import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from laboratoire.admin import LIAModelCandidateAdmin
from laboratoire.lia_model_lifecycle import (
    activate_model_candidate,
    prepare_model_candidate,
    reject_model_candidate,
    rollback_model_candidate,
)
from laboratoire.models import LIAModelCandidate


class LIAModelCandidateLifecycleTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.superadmin = user_model.objects.create_superuser(
            username='lia-reviewer',
            email='lia-reviewer@example.com',
            password='ReviewPassword123!',
            telephone='+237600000001',
        )
        self.staff = user_model.objects.create_user(
            username='lia-staff',
            email='lia-staff@example.com',
            password='StaffPassword123!',
            telephone='+237600000002',
            is_staff=True,
        )
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.model_path = Path(self.temp_dir.name) / 'lia_model.json'

    def make_candidate(self, *, status='pending', payload=None, report=None, **extra):
        return LIAModelCandidate.objects.create(
            status=status,
            model_payload=payload if payload is not None else {'version': 'candidate'},
            evaluation_report=report if report is not None else {'passed': True},
            **extra,
        )

    def test_only_active_superadmin_can_access_candidate_admin(self):
        model_admin = LIAModelCandidateAdmin(LIAModelCandidate, admin.site)
        request = RequestFactory().get('/admin/laboratoire/liamodelcandidate/')
        request.user = self.staff

        self.assertFalse(model_admin.has_module_permission(request))
        self.assertFalse(model_admin.has_view_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))

        request.user = self.superadmin
        self.assertTrue(model_admin.has_module_permission(request))
        self.assertTrue(model_admin.has_view_permission(request))
        self.assertTrue(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))

    def test_approval_is_the_only_action_that_replaces_active_model_and_rollback_restores_backup(self):
        previous_payload = {'version': 'currently-active'}
        self.model_path.write_text(json.dumps(previous_payload), encoding='utf-8')
        previous = self.make_candidate(
            status='active',
            payload={},
            deployed_at=None,
        )
        candidate_payload = {'version': 'awaiting-review'}
        candidate = self.make_candidate(payload=candidate_payload)

        with patch('laboratoire.lia_model_lifecycle.MODEL_PATH', self.model_path):
            backup = activate_model_candidate(candidate, reviewer=self.superadmin)

            self.assertEqual(json.loads(self.model_path.read_text(encoding='utf-8')), candidate_payload)
            candidate.refresh_from_db()
            previous.refresh_from_db()
            self.assertEqual(candidate.status, 'active')
            self.assertEqual(candidate.model_payload, {})
            self.assertEqual(previous.status, 'superseded')
            self.assertTrue(backup and backup.is_file())
            self.assertEqual(json.loads(backup.read_text(encoding='utf-8')), previous_payload)

            rollback_model_candidate(candidate, reviewer=self.superadmin, note='Vérification en production')

        self.assertEqual(json.loads(self.model_path.read_text(encoding='utf-8')), previous_payload)
        candidate.refresh_from_db()
        previous.refresh_from_db()
        self.assertEqual(candidate.status, 'rolled_back')
        self.assertEqual(previous.status, 'active')
        self.assertIn('Vérification en production', candidate.review_note)

    def test_scheduled_training_prepares_candidate_without_changing_active_file(self):
        active_payload = {'version': 'currently-active'}
        self.model_path.write_text(json.dumps(active_payload), encoding='utf-8')
        built = {
            'model_payload': {'version': 'candidate'},
            'training_stats': {'num_samples': 10},
            'evaluation': {'accuracy': 0.9},
        }

        with (
            patch('laboratoire.lia_model_lifecycle.MODEL_PATH', self.model_path),
            patch('laboratoire.lia_model_lifecycle.build_model_payload', return_value=built),
            patch(
                'laboratoire.lia_model_lifecycle.evaluate_candidate_payload',
                return_value={'passed': True, 'case_count': 50},
            ),
        ):
            candidate = prepare_model_candidate(include_conversations=True)

        self.assertEqual(candidate.status, 'pending')
        self.assertEqual(candidate.model_payload, built['model_payload'])
        self.assertEqual(json.loads(self.model_path.read_text(encoding='utf-8')), active_payload)

    def test_first_activation_tracks_existing_model_for_later_rollback(self):
        previous_payload = {'version': 'legacy-active'}
        self.model_path.write_text(json.dumps(previous_payload), encoding='utf-8')
        candidate = self.make_candidate(payload={'version': 'reviewed-candidate'})

        with patch('laboratoire.lia_model_lifecycle.MODEL_PATH', self.model_path):
            activate_model_candidate(candidate, reviewer=self.superadmin)
            candidate.refresh_from_db()
            previous = candidate.previous_candidate
            self.assertIsNotNone(previous)
            self.assertEqual(previous.model_payload, previous_payload)

            rollback_model_candidate(candidate, reviewer=self.superadmin)

        previous.refresh_from_db()
        self.assertEqual(previous.status, 'active')
        self.assertEqual(json.loads(self.model_path.read_text(encoding='utf-8')), previous_payload)

    def test_regression_requires_review_note_and_rejection_does_not_change_active_model(self):
        active_payload = {'version': 'currently-active'}
        self.model_path.write_text(json.dumps(active_payload), encoding='utf-8')
        candidate = self.make_candidate(report={'passed': False})

        with patch('laboratoire.lia_model_lifecycle.MODEL_PATH', self.model_path):
            with self.assertRaises(ValueError):
                activate_model_candidate(candidate, reviewer=self.superadmin)

            reject_model_candidate(candidate, reviewer=self.superadmin, note='Régression détectée')

        self.assertEqual(json.loads(self.model_path.read_text(encoding='utf-8')), active_payload)
        candidate.refresh_from_db()
        self.assertEqual(candidate.status, 'rejected')
        self.assertEqual(candidate.model_payload, {})
        self.assertEqual(candidate.reviewed_by, self.superadmin)

    def test_staff_user_cannot_activate_or_reject_candidate(self):
        candidate = self.make_candidate()

        with patch('laboratoire.lia_model_lifecycle.MODEL_PATH', self.model_path):
            with self.assertRaises(PermissionError):
                activate_model_candidate(candidate, reviewer=self.staff)
            with self.assertRaises(PermissionError):
                reject_model_candidate(candidate, reviewer=self.staff)

        candidate.refresh_from_db()
        self.assertEqual(candidate.status, 'pending')

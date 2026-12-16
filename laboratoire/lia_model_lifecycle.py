"""Préparation, comparaison, activation et retour arrière des modèles Lia."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from laboratoire.lia_local_model import (
    MODEL_PATH,
    LiaNaiveBayesIntentClassifier,
    build_model_payload,
)
from laboratoire.models import LIAModelCandidate

REGRESSION_DATA_PATH = Path(__file__).resolve().parent / 'lia_regression_data.json'
MAX_PER_INTENT_REGRESSION = 0.10


def _load_regression_cases() -> tuple[str, list[dict]]:
    with REGRESSION_DATA_PATH.open('r', encoding='utf-8') as stream:
        payload = json.load(stream)
    cases = payload.get('cases') or []
    if not cases:
        raise ValueError('Le jeu fixe de régression Lia est vide.')
    return payload.get('version', 'unknown'), cases


def _score_classifier(classifier: LiaNaiveBayesIntentClassifier, cases: list[dict]) -> dict:
    by_intent: dict[str, dict[str, int]] = defaultdict(lambda: {'total': 0, 'correct': 0})
    errors = []
    skipped_cases = []
    correct_total = 0
    for case in cases:
        text = str(case.get('text') or '').strip()
        expected = str(case.get('intent') or '').strip()
        if not text or expected not in classifier.classes:
            skipped_cases.append(case)
            continue
        predicted, confidence, _ = classifier.predict(text)
        row = by_intent[expected]
        row['total'] += 1
        is_correct = predicted == expected
        if is_correct:
            row['correct'] += 1
            correct_total += 1
        else:
            errors.append({
                'text': text,
                'expected': expected,
                'predicted': predicted,
                'confidence': round(float(confidence), 4),
            })
    total = sum(item['total'] for item in by_intent.values())
    per_intent = {
        intent: {
            'correct': counts['correct'],
            'total': counts['total'],
            'accuracy': round(counts['correct'] / counts['total'], 4) if counts['total'] else 0,
        }
        for intent, counts in sorted(by_intent.items())
    }
    macro = sum(item['accuracy'] for item in per_intent.values()) / max(1, len(per_intent))
    return {
        'accuracy': round(correct_total / max(1, total), 4),
        'macro_accuracy': round(macro, 4),
        'correct': correct_total,
        'total': total,
        'skipped': len(skipped_cases),
        'skipped_cases': skipped_cases,
        'per_intent': per_intent,
        'errors': errors,
    }


def evaluate_candidate_payload(model_payload: dict) -> dict:
    suite_version, cases = _load_regression_cases()
    candidate_classifier = LiaNaiveBayesIntentClassifier.from_dict(
        model_payload.get('classifier') or {}
    )
    candidate_score = _score_classifier(candidate_classifier, cases)

    try:
        active_payload = json.loads(MODEL_PATH.read_text(encoding='utf-8'))
        baseline_classifier = LiaNaiveBayesIntentClassifier.from_dict(
            active_payload.get('classifier') or {}
        )
        baseline_score = _score_classifier(baseline_classifier, cases)
    except (OSError, ValueError, KeyError, TypeError):
        baseline_score = None

    regressions = []
    improvements = []
    if baseline_score:
        for intent, candidate_metrics in candidate_score['per_intent'].items():
            old_metrics = baseline_score['per_intent'].get(intent)
            if not old_metrics:
                continue
            delta = round(candidate_metrics['accuracy'] - old_metrics['accuracy'], 4)
            row = {
                'intent': intent,
                'baseline': old_metrics['accuracy'],
                'candidate': candidate_metrics['accuracy'],
                'delta': delta,
            }
            if delta < 0:
                regressions.append(row)
            elif delta > 0:
                improvements.append(row)

    overall_delta = (
        round(candidate_score['accuracy'] - baseline_score['accuracy'], 4)
        if baseline_score else None
    )
    macro_delta = (
        round(candidate_score['macro_accuracy'] - baseline_score['macro_accuracy'], 4)
        if baseline_score else None
    )
    passed = bool(
        baseline_score
        and candidate_score['total'] == len(cases)
        and baseline_score['total'] == len(cases)
        and overall_delta >= 0
        and all(row['delta'] >= -MAX_PER_INTENT_REGRESSION for row in regressions)
    )
    return {
        'suite_version': suite_version,
        'case_count': len(cases),
        'complete_suite': bool(
            candidate_score['total'] == len(cases)
            and baseline_score
            and baseline_score['total'] == len(cases)
        ),
        'baseline': baseline_score,
        'candidate': candidate_score,
        'overall_delta': overall_delta,
        'macro_delta': macro_delta,
        'per_intent_regressions': regressions,
        'per_intent_improvements': improvements,
        'passed': passed,
        'policy': {
            'requires_no_overall_regression': True,
            'maximum_allowed_per_intent_drop': MAX_PER_INTENT_REGRESSION,
        },
    }


def prepare_model_candidate(*, data_path=None, include_conversations=True) -> LIAModelCandidate:
    """Entraîne et conserve un candidat en base sans changer le modèle actif."""
    built = build_model_payload(
        data_path=data_path,
        include_conversations=include_conversations,
    )
    model_payload = built['model_payload']
    evaluation = evaluate_candidate_payload(model_payload)
    evaluation['training_cross_validation'] = built['evaluation']
    cutoff = timezone.now() - timedelta(days=30)
    LIAModelCandidate.objects.filter(status='pending', created_at__lt=cutoff).update(
        status='expired', model_payload={},
    )
    return LIAModelCandidate.objects.create(
        status='pending',
        model_payload=model_payload,
        training_stats=built['training_stats'],
        evaluation_report=evaluation,
    )


def compare_candidate_prompt(candidate: LIAModelCandidate, prompt: str) -> dict:
    """Compare le classifieur actif et le candidat sur une phrase saisie par l'admin."""
    candidate_classifier = LiaNaiveBayesIntentClassifier.from_dict(
        (candidate.model_payload or {}).get('classifier') or {}
    )
    active_classifier = LiaNaiveBayesIntentClassifier.from_dict(
        (get_loaded_model().get('classifier') or {})
    )
    old_intent, old_confidence, _ = active_classifier.predict(prompt)
    new_intent, new_confidence, _ = candidate_classifier.predict(prompt)
    return {
        'prompt': prompt,
        'active': {'intent': old_intent, 'confidence': round(float(old_confidence), 4)},
        'candidate': {'intent': new_intent, 'confidence': round(float(new_confidence), 4)},
    }


def _atomic_write_model(payload: dict, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=str(target.parent),
            prefix=f'.{target.name}.', suffix='.tmp', delete=False,
        ) as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
            temp_path = Path(stream.name)
        os.replace(temp_path, target)
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink(missing_ok=True)


def activate_model_candidate(candidate: LIAModelCandidate, *, reviewer, note='') -> Path | None:
    """Active le candidat; une régression impose une justification explicite."""
    if not reviewer.is_active or not reviewer.is_superuser:
        raise PermissionError('Seul un superadmin Django actif peut activer un modèle Lia.')
    note = (note or '').strip()
    if not report_passed(candidate) and not note:
        raise ValueError('Le candidat présente une régression : une justification est obligatoire.')

    backup_path = None
    model_was_written = False
    try:
        with transaction.atomic():
            locked = LIAModelCandidate.objects.select_for_update().get(pk=candidate.pk)
            if locked.status != 'pending' or not locked.model_payload:
                raise ValueError('Ce candidat n’est plus en attente ou son modèle est indisponible.')

            active_candidates = list(
                LIAModelCandidate.objects.select_for_update()
                .filter(status='active')
                .order_by('-deployed_at')
            )
            previous_candidate_id = active_candidates[0].pk if active_candidates else None
            active_exists = MODEL_PATH.exists()
            if active_exists:
                previous_payload = json.loads(MODEL_PATH.read_text(encoding='utf-8'))
                if not isinstance(previous_payload, dict):
                    raise ValueError('Le modèle actif ne contient pas un objet JSON valide.')
                backup_dir = MODEL_PATH.parent / 'lia_model_backups'
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup_path = backup_dir / (
                    f"lia-model-before-{locked.pk}-{timezone.now():%Y%m%dT%H%M%S%f}.json"
                )
                shutil.copy2(MODEL_PATH, backup_path)
                if previous_candidate_id is None:
                    baseline = LIAModelCandidate.objects.create(
                        status='superseded',
                        model_payload=previous_payload,
                        training_stats=previous_payload.get('training_stats') or {},
                        evaluation_report={'baseline_snapshot': True},
                        deployed_at=timezone.now(),
                    )
                    previous_candidate_id = baseline.pk

            _atomic_write_model(locked.model_payload, MODEL_PATH)
            model_was_written = True

            LIAModelCandidate.objects.filter(status='active').update(status='superseded')
            locked.status = 'active'
            locked.reviewed_by = reviewer
            locked.reviewed_at = timezone.now()
            locked.deployed_at = locked.reviewed_at
            locked.review_note = note
            locked.backup_path = str(backup_path) if backup_path else ''
            locked.previous_candidate_id = previous_candidate_id
            locked.model_payload = {}
            locked.save(update_fields=[
                'status', 'reviewed_by', 'reviewed_at', 'deployed_at', 'review_note',
                'backup_path', 'previous_candidate', 'model_payload',
            ])
    except Exception:
        if model_was_written:
            if backup_path and backup_path.is_file():
                _atomic_write_model(json.loads(backup_path.read_text(encoding='utf-8')), MODEL_PATH)
            else:
                MODEL_PATH.unlink(missing_ok=True)
        raise

    return backup_path


def report_passed(candidate: LIAModelCandidate) -> bool:
    return bool((candidate.evaluation_report or {}).get('passed'))


def reject_model_candidate(candidate: LIAModelCandidate, *, reviewer, note='') -> None:
    """Rejette un candidat en attente sans modifier le modèle actif."""
    if not reviewer.is_active or not reviewer.is_superuser:
        raise PermissionError('Seul un superadmin Django actif peut rejeter un modèle Lia.')
    with transaction.atomic():
        locked = LIAModelCandidate.objects.select_for_update().get(pk=candidate.pk)
        if locked.status != 'pending':
            raise ValueError('Seul un candidat en attente peut être rejeté.')
        locked.status = 'rejected'
        locked.reviewed_by = reviewer
        locked.reviewed_at = timezone.now()
        locked.review_note = (note or '').strip()
        locked.model_payload = {}
        locked.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_note', 'model_payload'])


def rollback_model_candidate(candidate: LIAModelCandidate, *, reviewer, note='') -> None:
    """Restaure atomiquement la sauvegarde créée au déploiement du candidat actif."""
    if not reviewer.is_active or not reviewer.is_superuser:
        raise PermissionError('Seul un superadmin Django actif peut restaurer un modèle Lia.')
    if candidate.status != 'active' or not candidate.backup_path:
        raise ValueError('Aucune sauvegarde exploitable n’est associée à ce modèle actif.')
    backup = Path(candidate.backup_path).resolve()
    backup_root = (MODEL_PATH.parent / 'lia_model_backups').resolve()
    if backup_root not in backup.parents or not backup.is_file():
        raise ValueError('Le fichier de sauvegarde est absent ou son chemin est invalide.')
    restored = json.loads(backup.read_text(encoding='utf-8'))
    current = json.loads(MODEL_PATH.read_text(encoding='utf-8')) if MODEL_PATH.is_file() else None
    try:
        with transaction.atomic():
            locked = LIAModelCandidate.objects.select_for_update().get(pk=candidate.pk)
            if locked.status != 'active':
                raise ValueError('Seul le modèle actif peut être restauré.')
            _atomic_write_model(restored, MODEL_PATH)
            locked.status = 'rolled_back'
            locked.rolled_back_at = timezone.now()
            locked.reviewed_by = reviewer
            if (note or '').strip():
                locked.review_note = f"{locked.review_note}\nRetour arrière : {note.strip()}".strip()
            locked.save(update_fields=['status', 'rolled_back_at', 'reviewed_by', 'review_note'])
            if locked.previous_candidate_id:
                LIAModelCandidate.objects.filter(pk=locked.previous_candidate_id).update(status='active')
    except Exception:
        if current is None:
            MODEL_PATH.unlink(missing_ok=True)
        else:
            _atomic_write_model(current, MODEL_PATH)
        raise

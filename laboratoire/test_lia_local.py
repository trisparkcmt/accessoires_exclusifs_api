from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from catalogue.models import Accessoire, DiffuseurParfum, Essence, Flacon, LotEssence, Parfum, TypeAccessoire
from laboratoire.lia_local_model import (
    detecter_langue,
    extraire_contraintes,
    recommander_local,
    train_and_save_model,
)
from laboratoire.utils_ia import (
    demander_recommandation_ia,
    meubler_contexte_historique,
    validate_ia_response_schema,
)


class LiaLocalModelTests(TestCase):
    def setUp(self):
        self.flacon_30 = Flacon.objects.create(
            nom='Flacon Élégance 30ml',
            reference_sku='FL-LOCAL-30',
            contenance_ml=30,
            prix_unitaire=Decimal('2500.00'),
            stock_quantite=10,
            actif=True,
        )
        self.flacon_50 = Flacon.objects.create(
            nom='Flacon Prestige 50ml',
            reference_sku='FL-LOCAL-50',
            contenance_ml=50,
            prix_unitaire=Decimal('4000.00'),
            stock_quantite=10,
            actif=True,
        )
        self.flacon_100 = Flacon.objects.create(
            nom='Flacon Royal 100ml',
            reference_sku='FL-LOCAL-100',
            contenance_ml=100,
            prix_unitaire=Decimal('7500.00'),
            stock_quantite=10,
            actif=True,
        )

        self.essence_vanille = Essence.objects.create(
            nom='Vanille Bourbon Douce',
            marque='Grasse Lab',
            code_reference='ESS-VAN-LOC',
            categorie='premium',
            genre_cible='femme',
            intensite='moyenne',
            notes_tete='Bergamote',
            notes_coeur='Fleur blanche, Caramel',
            notes_fond='Vanille Bourbon, Fève tonka, Musc blanc',
            description_ia='Essence douce sucrée gourmande à la vanille pour femme',
            prix_par_ml=Decimal('200.00'),
            actif=True,
        )
        LotEssence.objects.create(essence=self.essence_vanille, stock_ml=Decimal('150.00'), actif=True)

        self.essence_oud = Essence.objects.create(
            nom='Oud Royal Boisé',
            marque='Grasse Lab',
            code_reference='ESS-OUD-LOC',
            categorie='super_premium',
            genre_cible='homme',
            intensite='forte',
            notes_tete='Poivre noir, Cardamome',
            notes_coeur='Cèdre de l Atlas, Cuir',
            notes_fond='Oud du Cambodge, Santal, Ambre',
            description_ia='Essence boisée intense masculine longue tenue',
            prix_par_ml=Decimal('300.00'),
            actif=True,
        )
        LotEssence.objects.create(essence=self.essence_oud, stock_ml=Decimal('150.00'), actif=True)

        self.essence_frais = Essence.objects.create(
            nom='Agrumes Menthe Frais',
            marque='Grasse Lab',
            code_reference='ESS-FRA-LOC',
            categorie='high',
            genre_cible='mixte',
            intensite='légère',
            notes_tete='Citron, Bergamote, Menthe fraîche',
            notes_coeur='Thé vert, Néroli',
            notes_fond='Musc léger, Cèdre',
            description_ia='Essence fraîche et légère pour le bureau et l été',
            prix_par_ml=Decimal('150.00'),
            actif=True,
        )
        LotEssence.objects.create(essence=self.essence_frais, stock_ml=Decimal('150.00'), actif=True)

        self.parfum_sauvage = Parfum.objects.create(
            nom='Élixir Sauvage Intense',
            marque='Accessoires Exclusifs',
            inspire_de='Sauvage Dior',
            reference_sku='PAR-SAUV-LOC',
            contenance_ml=50,
            prix_unitaire=Decimal('12000.00'),
            stock_quantite=8,
            genre_cible='homme',
            intensite='forte',
            notes_tete='Bergamote, Poivre',
            notes_coeur='Lavande, Poivre rose',
            notes_fond='Ambroxan, Cèdre',
            description_ia='Parfum boisé frais inspiré de Sauvage Dior',
            actif=True,
        )
        self.parfum_rose = Parfum.objects.create(
            nom='Rose Douceur',
            marque='Accessoires Exclusifs',
            reference_sku='PAR-ROSE-LOC',
            contenance_ml=50,
            prix_unitaire=Decimal('9000.00'),
            stock_quantite=6,
            genre_cible='femme',
            intensite='moyenne',
            notes_tete='Pêche, Mandarine',
            notes_coeur='Rose de Mai, Jasmin',
            notes_fond='Musc blanc, Vanille',
            description_ia='Parfum floral romantique à la rose',
            actif=True,
        )

        self.type_acc = TypeAccessoire.objects.create(nom='Vaporisateurs', actif=True)
        self.accessoire_vapo = Accessoire.objects.create(
            type_accessoire=self.type_acc,
            nom='Vaporisateur de poche Or',
            reference_sku='ACC-VAPO-LOC',
            description_courte='Vaporisateur rechargeable pratique pour sac à main',
            prix_unitaire=Decimal('5000.00'),
            stock_quantite=12,
            actif=True,
        )
        self.diffuseur_salon = DiffuseurParfum.objects.create(
            nom='Diffuseur Élégance Salon',
            reference_sku='DIFF-SALON-LOC',
            description='Diffuseur d ambiance pour maison et salon',
            prix_unitaire=Decimal('15000.00'),
            stock_quantite=5,
            actif=True,
        )

    def test_context_contains_summary_recent_messages_and_proposal_details(self):
        context = meubler_contexte_historique(
            resume="Le client préfère les parfums boisés.",
            history=[
                {'role': 'assistant', 'content': 'Quel est votre budget maximal ?'},
                {'role': 'user', 'content': '200000'},
                {
                    'role': 'assistant',
                    'content': 'Je vous propose cette composition.',
                    'metadata': {
                        'budget_max_fcfa': 200000,
                        'quantite_demandee_ml': 50,
                        'flacon_id': 9,
                        'essences_pre_faites': [
                            {'id': 42, 'nom': 'Oud Royal', 'quantite_ml': 22.5, 'prix_total_quantite': '6750.00'},
                        ],
                    },
                },
            ],
        )

        self.assertIn('Le client préfère les parfums boisés.', context)
        self.assertIn('Quel est votre budget maximal ?', context)
        self.assertIn('Client : 200000', context)
        self.assertIn('"budget_max_fcfa":200000', context)
        self.assertIn('"nom":"Oud Royal"', context)

    def test_recall_saved_proposal_after_many_unrelated_messages(self):
        prompt = "Tu nas pas acces a la derniere composition que tu ma fait ?"
        saved_proposals = [
            {
                'content': 'Je vous ai proposé une création en 30 ml.',
                'metadata': {
                    '_lia_request_prompt': 'Je veux un parfum doux à la vanille en 30 ml.',
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_30.id,
                        'quantite_demandee_ml': 30,
                        'essences_pre_faites': [
                            {'id': self.essence_vanille.id, 'quantite_ml': 13.5},
                        ],
                    },
                },
            },
        ]
        response = recommander_local(
            prompt,
            saved_proposals=saved_proposals,
        )

        self.assertEqual(response['flacon_id'], self.flacon_30.id)
        self.assertEqual(response['essences_pre_faites'], [
            {'id': self.essence_vanille.id, 'quantite_ml': 13.5},
        ])
        self.assertIn('Vanille Bourbon Douce', response['message'])

        with patch.dict('os.environ', {
            'LLM_PROVIDER': 'gemini',
            'GEMINI_API_KEY': 'not-used-for-saved-recall',
        }):
            provider_response = demander_recommandation_ia(
                prompt,
                saved_proposals=saved_proposals,
            )
        self.assertNotIn('error', provider_response)
        self.assertEqual(provider_response['flacon_id'], self.flacon_30.id)

    def test_recalls_budget_from_saved_proposal_instead_of_recommending_again(self):
        response = recommander_local(
            "Tu te rappelles quel budget je t'avais donné ?",
            history=[{'role': 'user', 'content': 'Je cherche un parfum boisé.'}],
            saved_proposals=[{
                'role': 'assistant',
                'content': 'Voici une création sur mesure.',
                'metadata': {
                    '_lia_request_prompt': 'Je cherche un parfum boisé avec un budget de 20 000 FCFA.',
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_50.id,
                        'budget_max_fcfa': 20000,
                        'essences_pre_faites': [{'id': self.essence_oud.id, 'quantite_ml': 22.5}],
                    },
                },
            }],
        )

        self.assertIn('20 000 FCFA', response['message'])
        self.assertEqual(response['essences_pre_faites'], [])

    def test_budget_recall_routes_through_local_provider_even_when_gemini_is_default(self):
        saved_proposals = [{
            'role': 'assistant',
            'content': 'Voici une création sur mesure.',
            'metadata': {
                '_lia_request_prompt': 'Je veux un parfum avec un budget de 20 000 FCFA.',
                '_lia_saved_proposal': {
                    'flacon_id': self.flacon_50.id,
                    'budget_max_fcfa': 20000,
                    'essences_pre_faites': [{'id': self.essence_oud.id, 'quantite_ml': 22.5}],
                },
            },
        }]

        with patch.dict('os.environ', {
            'LLM_PROVIDER': 'gemini',
            'GEMINI_API_KEY': 'not-used-for-local-fact-recall',
        }):
            response = demander_recommandation_ia(
                "Tu te rappelles quel budget je t'avais donné ?",
                saved_proposals=saved_proposals,
            )

        self.assertIn('20 000 FCFA', response['message'])
        self.assertEqual(response['essences_pre_faites'], [])

    def test_recalls_essence_from_previous_custom_formula(self):
        response = recommander_local(
            "Quelle essence tu avais choisie pour moi ?",
            saved_proposals=[{
                'role': 'assistant',
                'content': 'Voici une création sur mesure.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_50.id,
                        'essences_pre_faites': [{'id': self.essence_oud.id, 'quantite_ml': 22.5}],
                    },
                },
            }],
        )

        self.assertIn('Oud Royal Boisé', response['message'])
        self.assertEqual(response['essences_pre_faites'], [])

    def test_recalls_last_custom_formula_from_natural_composition_question(self):
        saved_proposals = [{
            'role': 'assistant',
            'content': 'Voici une création sur mesure.',
            'metadata': {
                '_lia_saved_proposal': {
                    'flacon_id': self.flacon_50.id,
                    'quantite_demandee_ml': 50,
                    'essences_pre_faites': [
                        {'id': self.essence_oud.id, 'quantite_ml': 13.5},
                        {'id': self.essence_frais.id, 'quantite_ml': 9},
                    ],
                },
            },
        }]
        prompts = [
            'De quoi était composer le dernier parfums tu ma composer ??',
            'Quelle était la composition de ta dernière recommandation ?',
            "C'était quoi la compo du dernier parfum que tu m'as proposé ?",
            'Quels ingrédients tu avais mis dans ma dernière création ?',
            'What was in your last recommendation?',
        ]
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                response = recommander_local(prompt, saved_proposals=saved_proposals)

                self.assertIn('50 ml', response['message'])
                self.assertIn('Oud Royal Boisé (13.5 ml)', response['message'])
                self.assertIn('Agrumes Menthe Frais (9 ml)', response['message'])
                self.assertEqual(response['flacon_id'], 0)
                self.assertEqual(response['essences_pre_faites'], [])

    def test_composition_recall_reads_notes_from_latest_ready_to_wear_selection(self):
        response = recommander_local(
            'Quelle était la composition de ta dernière recommandation ?',
            saved_proposals=[{
                'role': 'assistant',
                'content': 'Je vous recommande Élixir Sauvage Intense.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [self.parfum_sauvage.id],
                        'snapshot': {
                            'parfums_existants': [{
                                'id': self.parfum_sauvage.id,
                                'nom': self.parfum_sauvage.nom,
                            }],
                        },
                    },
                },
            }],
        )

        self.assertIn('Élixir Sauvage Intense', response['message'])
        self.assertIn('Bergamote, Poivre', response['message'])
        self.assertIn('Lavande, Poivre rose', response['message'])
        self.assertIn('Ambroxan, Cèdre', response['message'])
        self.assertEqual(response['parfums_existants_recommandes'], [])

    def test_finds_cheapest_perfume_in_previous_saved_selection(self):
        response = recommander_local(
            'Parmi ceux-là, lequel était le moins cher ?',
            saved_proposals=[{
                'role': 'assistant',
                'content': 'Voici les parfums proposés.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [
                            self.parfum_sauvage.id,
                            self.parfum_rose.id,
                        ],
                        'snapshot': {
                            'parfums_existants': [
                                {
                                    'id': self.parfum_sauvage.id,
                                    'nom': self.parfum_sauvage.nom,
                                    'prix_actuel': '12000.00',
                                },
                                {
                                    'id': self.parfum_rose.id,
                                    'nom': self.parfum_rose.nom,
                                    'prix_actuel': '9000.00',
                                },
                            ],
                        },
                    },
                },
            }],
        )

        self.assertIn('Rose Douceur', response['message'])
        self.assertIn('9 000 FCFA', response['message'])
        self.assertEqual(response['parfums_existants_recommandes'], [])

    def test_disliking_proposal_acknowledges_saved_items_instead_of_claiming_missing_stock(self):
        prompt = "Je n'aime pas ce que tu m'as proposé"
        saved_proposals = [
            {
                'content': 'Voici les parfums proposés.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [1, 2],
                        'snapshot': {
                            'parfums_existants': [
                                {'id': 1, 'nom': 'Beau Parfum'},
                                {'id': 2, 'nom': 'One Million Parfum'},
                            ],
                        },
                    },
                },
            },
        ]

        with patch.dict('os.environ', {
            'LLM_PROVIDER': 'gemini',
            'GEMINI_API_KEY': 'not-used-for-feedback',
        }):
            response = demander_recommandation_ia(
                prompt,
                saved_proposals=saved_proposals,
            )

        self.assertNotIn('error', response)
        self.assertIn('Beau Parfum', response['message'])
        self.assertIn('One Million Parfum', response['message'])
        self.assertIn('ne vais pas te les reproposer', response['message'])
        self.assertNotIn('introuvable', response['message'].lower())
        self.assertEqual(response['parfums_existants_recommandes'], [])

    def test_common_rejection_phrasings_use_proposal_context(self):
        from laboratoire.lia_local_model import _is_proposal_feedback

        recent_proposal = [{
            'role': 'assistant',
            'content': 'Voici les parfums sélectionnés.',
            'metadata': {'parfums_existants_recommandes': [1, 2]},
        }]
        for prompt in (
            "Je n'aime pas ce que tu m'as proposé",
            "Ça ne me plaît pas",
            "Ce parfum ne me convient pas",
            "Ce n'est pas ce que je cherche",
            "Propose-moi autre chose",
            "Ce n'est pas mon style",
            "Aucun de ces parfums ne me plaît",
            "Je naime pas ce que tu ma proposer",
            "Je suis pas convaincu par cette sélection",
        ):
            with self.subTest(prompt=prompt):
                self.assertTrue(
                    _is_proposal_feedback(prompt, history=recent_proposal),
                )

        self.assertFalse(_is_proposal_feedback("Je n'aime pas la pluie"))
        self.assertFalse(_is_proposal_feedback("Ça ne me plaît pas"))

    def test_preference_after_rejecting_ready_made_perfumes_stays_in_catalogue(self):
        history = [
            {'role': 'user', 'content': "Je cherche un parfum prêt à l'emploi"},
            {
                'role': 'assistant',
                'content': "Voici nos parfums prêts à l'emploi sélectionnés pour toi.",
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [self.parfum_sauvage.id],
                        'snapshot': {
                            'parfums_existants': [
                                {'id': self.parfum_sauvage.id, 'nom': self.parfum_sauvage.nom},
                            ],
                        },
                    },
                },
            },
            {'role': 'user', 'content': "Je n'aime pas trop ça"},
            {
                'role': 'assistant',
                'content': (
                    "Je comprends, cette sélection ne te convient pas. "
                    "Qu'est-ce qui ne t'a pas plu : l'odeur, la marque, le prix ou le style ?"
                ),
            },
        ]

        for preference in ('Un truc boisé', 'Du boisé', 'Plutôt boisé'):
            with self.subTest(preference=preference):
                response = recommander_local(preference, history=history)

                self.assertEqual(response['flacon_id'], 0)
                self.assertEqual(response['essences_pre_faites'], [])
                self.assertTrue(response['parfums_existants_recommandes'])
                self.assertNotIn(self.parfum_sauvage.id, response['parfums_existants_recommandes'])

        exhausted_history = [
            *history[:1],
            {
                **history[1],
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [
                            self.parfum_sauvage.id,
                            self.parfum_rose.id,
                        ],
                    },
                },
            },
            *history[2:],
        ]
        no_alternative_response = recommander_local('Un truc boisé', history=exhausted_history)

        self.assertEqual(no_alternative_response['flacon_id'], 0)
        self.assertEqual(no_alternative_response['essences_pre_faites'], [])
        self.assertEqual(no_alternative_response['parfums_existants_recommandes'], [])
        self.assertIn("parfums prêts à l'emploi", no_alternative_response['message'])
        self.assertNotIn("sur-mesure", no_alternative_response['message'])

        custom_response = recommander_local(
            'Je veux une création sur mesure boisée',
            history=history,
        )
        self.assertGreater(custom_response['flacon_id'], 0)

    def test_request_for_another_option_does_not_repeat_rejection_acknowledgement(self):
        history = [
            {'role': 'user', 'content': "Je cherche un parfum prêt à l'emploi"},
            {
                'role': 'assistant',
                'content': "Voici nos parfums prêts à l'emploi sélectionnés pour toi.",
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [self.parfum_sauvage.id],
                        'snapshot': {
                            'parfums_existants': [
                                {'id': self.parfum_sauvage.id, 'nom': self.parfum_sauvage.nom},
                            ],
                        },
                    },
                },
            },
            {'role': 'user', 'content': "Je n'aime pas ça"},
            {
                'role': 'assistant',
                'content': (
                    "Je comprends, cette sélection ne te convient pas. "
                    "Qu'est-ce qui ne t'a pas plu : l'odeur, la marque, le prix ou le style ?"
                ),
            },
        ]

        response = recommander_local('Propose-moi autre chose', history=history)

        self.assertNotIn('je comprends', response['message'].lower())
        self.assertEqual(response['flacon_id'], 0)
        self.assertEqual(response['essences_pre_faites'], [])
        self.assertTrue(response['parfums_existants_recommandes'])
        self.assertNotIn(self.parfum_sauvage.id, response['parfums_existants_recommandes'])

    def test_language_detection_and_constraint_extraction(self):
        self.assertEqual(detecter_langue("Bonjour, je veux un parfum doux"), 'fr')
        self.assertEqual(detecter_langue("Hello, I want a sweet vanilla perfume"), 'en')

        c = extraire_contraintes("Je veux un parfum boisé fort pour homme 50ml à moins de 15k fcfa sans vanille")
        self.assertEqual(c['quantite_demandee_ml'], 50)
        self.assertEqual(c['budget_max_fcfa'], 15000)
        self.assertEqual(c['genre'], 'homme')
        self.assertEqual(c['intensite'], 'forte')
        self.assertTrue(any('vanill' in x for x in c['exclusions']))

        date_context = extraire_contraintes('Je veux un parfum pour sortir avec un homme')
        self.assertEqual(date_context['genre'], 'femme')
        explicit_male_recipient = extraire_contraintes('Je cherche un parfum pour un homme')
        self.assertEqual(explicit_male_recipient['genre'], 'homme')

        # Révision de budget dans la même phrase + fautes de frappe
        c_rev = extraire_contraintes(
            "bonjor javais un budgetr de 50000 mais je ùe sui rendu copte que ca sera top beaucoup ducoup pour un budget de 20000 je veux un parfumperso"
        )
        self.assertEqual(c_rev['budget_max_fcfa'], 20000)

        # Budget suivi d'un montant annulé ("au lieu de 50000", "pas 50000")
        c_neg = extraire_contraintes("Finalement 20000 fcfa au lieu de 50000 fcfa")
        self.assertEqual(c_neg['budget_max_fcfa'], 20000)

        c_neg2 = extraire_contraintes("50000 fcfa mais finalement 15000 suffit")
        self.assertEqual(c_neg2['budget_max_fcfa'], 15000)

        c_missing = extraire_contraintes("avec un budget maximal")
        self.assertEqual(c_missing['budget_max_fcfa'], 0)
        self.assertTrue(c_missing['budget_non_precise'])

        c_unlimited = extraire_contraintes("je nai pas de budget limite")
        self.assertTrue(c_unlimited['reset_budget'])
        self.assertFalse(c_unlimited['low_budget'])
        self.assertFalse(c_unlimited['budget_non_precise'])
        self.assertEqual(c_unlimited['exclusions'], [])

        c_unlimited_short = extraire_contraintes("aucune limite")
        self.assertTrue(c_unlimited_short['reset_budget'])

    def test_premium_constraints_select_largest_flacon_and_expensive_essences(self):
        from laboratoire.lia_local_model import extraire_contraintes

        largest_prompt = extraire_contraintes('je veux le plus grand flacon')
        self.assertEqual(largest_prompt['quantite_demandee_ml'], 0)
        self.assertTrue(largest_prompt['prefer_largest_flacon'])

        unlimited_prompt = extraire_contraintes("jai pas de limite de budget")
        self.assertTrue(unlimited_prompt['prefer_largest_flacon'])
        self.assertTrue(unlimited_prompt['prefer_expensive_essences'])

        premium_prompt = extraire_contraintes("cest le plus chers que tu peux me composer ?")
        self.assertTrue(premium_prompt['prefer_largest_flacon'])
        self.assertTrue(premium_prompt['prefer_expensive_essences'])

    def test_unlimited_budget_and_expensive_followup_choose_largest_compatible(self):
        flacon_200 = Flacon.objects.create(
            nom='Flacon Maximum 200ml',
            reference_sku='FL-LOCAL-200-PREMIUM',
            contenance_ml=200,
            prix_unitaire=Decimal('12000.00'),
            stock_quantite=10,
            actif=True,
        )
        initial = recommander_local('propose moi un truc')
        history = [
            {'role': 'user', 'content': 'propose moi un truc'},
            {'role': 'assistant', 'content': initial['message']},
        ]

        unlimited = recommander_local('jai pas de limite de budget', history=history)
        self.assertEqual(unlimited['flacon_id'], flacon_200.id)
        self.assertEqual(unlimited['essences_pre_faites'][0]['id'], self.essence_oud.id)

        history.extend([
            {'role': 'user', 'content': 'jai pas de limite de budget'},
            {'role': 'assistant', 'content': unlimited['message']},
        ])
        premium = recommander_local(
            'cest le plus chers que tu peux me composer ?',
            history=history,
        )
        self.assertEqual(premium['flacon_id'], flacon_200.id)
        self.assertEqual(premium['essences_pre_faites'][0]['id'], self.essence_oud.id)

    def test_premium_selection_falls_back_to_largest_flacon_supported_by_essence_stock(self):
        Flacon.objects.create(
            nom='Flacon Maximum 200ml',
            reference_sku='FL-LOCAL-200-LIMITED-ESSENCE',
            contenance_ml=200,
            prix_unitaire=Decimal('12000.00'),
            stock_quantite=10,
            actif=True,
        )
        LotEssence.objects.filter(
            essence__in=[self.essence_vanille, self.essence_oud, self.essence_frais]
        ).update(stock_ml=Decimal('30.00'))

        res = recommander_local('aucune limite de budget')

        self.assertEqual(res['flacon_id'], self.flacon_100.id)
        total_ml = sum(item['quantite_ml'] for item in res['essences_pre_faites'])
        self.assertAlmostEqual(total_ml, 45.0, places=2)
        self.assertTrue(
            all(item['quantite_ml'] <= 30.0 for item in res['essences_pre_faites'])
        )

    def test_missing_budget_amount_asks_for_budget(self):
        res = recommander_local("avec un budget maximal")
        self.assertIn('budget maximal', res['message'].lower())
        self.assertIn('fcfa', res['message'].lower())
        self.assertEqual(res['budget_max_fcfa'], 0)

    def test_price_maximum_without_amount_asks_for_budget(self):
        res = recommander_local("prix maximum")
        self.assertIn('budget maximal', res['message'].lower())
        self.assertIn('fcfa', res['message'].lower())
        self.assertEqual(res['budget_max_fcfa'], 0)
        self.assertEqual(res['flacon_id'], 0)

    def test_numeric_answer_to_budget_question_is_applied(self):
        history = [
            {'role': 'user', 'content': 'prix maximum'},
            {'role': 'assistant', 'content': 'Quel est votre budget maximal en FCFA ?'},
        ]
        res = recommander_local('200000', history=history)
        self.assertEqual(res['budget_max_fcfa'], 200000)
        self.assertGreater(res['flacon_id'], 0)
        self.assertTrue(res['essences_pre_faites'])
        self.assertNotIn('budget maximal', res['message'].lower())

    def test_isolated_numeric_message_asks_for_context(self):
        res = recommander_local('200000')
        self.assertIn('budget maximal', res['message'].lower())
        self.assertIn("prêt à l'emploi", res['message'].lower())
        self.assertEqual(res['flacon_id'], 0)
        self.assertEqual(res['essences_pre_faites'], [])

    def test_typo_ready_made_request_returns_existing_perfume(self):
        res = recommander_local("un parfum pret aq lemploi")
        self.assertEqual(res['flacon_id'], 0)
        self.assertIn(self.parfum_sauvage.id, res['parfums_existants_recommandes'])
        self.assertEqual(res['essences_pre_faites'], [])
        self.assertIn("prêts à l'emploi", res['message'])

    def test_unlimited_budget_answer_continues_recommendation(self):
        history = [
            {'role': 'user', 'content': 'Je veux un parfum boisé pour homme en 100ml, budget maximal'},
            {'role': 'assistant', 'content': 'Quel est votre budget maximal en FCFA Greg ?'},
        ]
        for answer in ('aucune limite', 'je nai pas de budget limite'):
            with self.subTest(answer=answer):
                res = recommander_local(answer, history=history)
                self.assertNotIn('quel est votre budget', res['message'].lower())
                self.assertGreater(res['flacon_id'], 0)
                self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_oud.id)
                self.assertEqual(res['quantite_demandee_ml'], 100)
                self.assertEqual(res['budget_max_fcfa'], 0)

    def test_largest_option_followup_after_budget_question(self):
        flacon_200 = Flacon.objects.create(
            nom='Flacon Maximum 200ml',
            reference_sku='FL-LOCAL-200',
            contenance_ml=200,
            prix_unitaire=Decimal('12000.00'),
            stock_quantite=10,
            actif=True,
        )
        history = [
            {'role': 'user', 'content': 'budget maximal'},
            {'role': 'assistant', 'content': 'Quel est votre budget maximal en FCFA Greg ?'},
        ]
        res = recommander_local(
            'fait moi le plus gros truc que tu puisse trouver',
            history=history,
        )
        self.assertNotIn('je suis là pour discuter', res['message'].lower())
        self.assertEqual(res['quantite_demandee_ml'], 200)
        self.assertEqual(res['flacon_id'], flacon_200.id)
        self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_oud.id)
        self.assertEqual(res['budget_max_fcfa'], 0)

    def test_unrecognized_request_asks_for_clarification(self):
        res = recommander_local('ghrtz xyz qqq')
        self.assertIn("pas sûr d'avoir compris", res['message'].lower())

    def test_budget_revision_in_single_message_end_to_end(self):
        res = recommander_local(
            "bonjor javais un budgetr de 50000 mais je ùe sui rendu copte que ca sera top beaucoup ducoup pour un budget de 20000 je veux un parfumperso"
        )
        valid, err = validate_ia_response_schema(res)
        self.assertTrue(valid, msg=err)
        self.assertEqual(res['budget_max_fcfa'], 20000)
        self.assertGreater(res['flacon_id'], 0)
        self.assertTrue(len(res['essences_pre_faites']) >= 1)

    def test_train_and_evaluate_accuracy(self):
        result = train_and_save_model(evaluate=True)
        self.assertGreaterEqual(result['training_stats']['num_samples'], 200)
        self.assertGreaterEqual(result['evaluation']['accuracy'], 0.70)

    def test_salutation_respects_current_language_only(self):
        history = [
            {'role': 'user', 'content': 'Bonjour, je cherche un parfum'},
            {'role': 'assistant', 'content': 'Bonjour ! Que souhaitez-vous ?'},
        ]
        res = recommander_local("Hello!", history=history, client_info={'prenom': 'Awa'})
        valid, err = validate_ia_response_schema(res)
        self.assertTrue(valid, msg=err)
        self.assertIn('Hello Awa', res['message'])
        self.assertIn('Numba AI', res['message'])
        self.assertEqual(res['flacon_id'], 0)
        self.assertEqual(res['essences_pre_faites'], [])
        self.assertEqual(res['parfums_existants_recommandes'], [])

    def test_custom_perfume_matches_notes_and_45_percent_rule(self):
        res = recommander_local("Je veux un parfum sucré et doux à la vanille en 50ml pour femme")
        valid, err = validate_ia_response_schema(res)
        self.assertTrue(valid, msg=err)
        self.assertEqual(res['flacon_id'], self.flacon_50.id)
        self.assertTrue(len(res['essences_pre_faites']) >= 1)
        self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_vanille.id)
        total_ml = sum(e['quantite_ml'] for e in res['essences_pre_faites'])
        self.assertAlmostEqual(total_ml, 22.5, places=2)
        self.assertEqual(res['parfums_existants_recommandes'], [])
        self.assertEqual(res['accessoires'], [])
        self.assertEqual(res['diffuseurs'], [])

    def test_custom_perfume_woody_men_matches_oud(self):
        res = recommander_local("Fais moi un parfum boisé très intense pour homme 100ml")
        self.assertEqual(res['flacon_id'], self.flacon_100.id)
        self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_oud.id)
        total_ml = sum(e['quantite_ml'] for e in res['essences_pre_faites'])
        self.assertAlmostEqual(total_ml, 45.0, places=2)

    def test_date_with_a_man_targets_wearer_not_companion(self):
        from laboratoire.lia_local_model import get_catalogue_context

        context = get_catalogue_context()
        constraints = extraire_contraintes('Je veux un parfum pour sortir avec un homme')

        self.assertEqual(constraints['genre'], 'femme')
        self.assertIn(f"ID: {self.essence_vanille.id}, Nom: {self.essence_vanille.nom}, Genre cible: femme", context)

    def test_explicit_existing_perfume_and_inspire_de(self):
        res = recommander_local("Je veux un parfum déjà fait inspiré de Sauvage Dior")
        valid, err = validate_ia_response_schema(res)
        self.assertTrue(valid, msg=err)
        self.assertEqual(res['flacon_id'], 0)
        self.assertEqual(res['essences_pre_faites'], [])
        self.assertIn(self.parfum_sauvage.id, res['parfums_existants_recommandes'])

    def test_ready_to_wear_phrase_selects_existing_perfumes(self):
        response = recommander_local('Je cherche un parfum prêt à porter boisé')

        self.assertEqual(response['flacon_id'], 0)
        self.assertEqual(response['essences_pre_faites'], [])
        self.assertIn(self.parfum_sauvage.id, response['parfums_existants_recommandes'])

    def test_explicit_accessoire_and_diffuseur(self):
        res_acc = recommander_local("Montre-moi un vaporisateur de poche accessoire")
        self.assertEqual(res_acc['flacon_id'], 0)
        self.assertIn(self.accessoire_vapo.id, res_acc['accessoires'])
        self.assertEqual(res_acc['diffuseurs'], [])

        res_diff = recommander_local("Je cherche un diffuseur pour mon salon")
        self.assertEqual(res_diff['flacon_id'], 0)
        self.assertIn(self.diffuseur_salon.id, res_diff['diffuseurs'])
        self.assertEqual(res_diff['accessoires'], [])

    def test_budget_downsizes_custom_creation(self):
        # 50ml avec Vanille coûterait 4000 + 22.5*200 = 8500 > 6000
        # 30ml avec Vanille coûte 2500 + 13.5*200 = 5200 <= 6000
        res = recommander_local("Je veux un parfum à la vanille 50ml budget max 6000 FCFA")
        self.assertEqual(res['flacon_id'], self.flacon_30.id)
        total_ml = sum(e['quantite_ml'] for e in res['essences_pre_faites'])
        self.assertAlmostEqual(total_ml, 13.5, places=2)

    def test_low_budget_uses_cheapest_compatible_essence(self):
        res = recommander_local("Fais-moi un parfum le moins cher avec un petit budget de 6000 FCFA")
        self.assertEqual(res['flacon_id'], self.flacon_30.id)
        self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_frais.id)

    def test_blend_selects_multiple_essences_with_stock_and_budget(self):
        from laboratoire.lia_local_model import _select_essence_blend

        candidates = [
            {'id': 1, 'score': 1.0, 'prix_par_ml': 200.0, 'stock_ml': 8.0},
            {'id': 2, 'score': 0.9, 'prix_par_ml': 100.0, 'stock_ml': 6.0},
            {'id': 3, 'score': 0.8, 'prix_par_ml': 50.0, 'stock_ml': 9.0},
        ]
        blend, cost = _select_essence_blend(
            candidates,
            required_ml=13.5,
            budget_max=1000,
            prefer_cheap=True,
        )
        self.assertEqual({item['id'] for item in blend}, {2, 3})
        self.assertAlmostEqual(sum(item['quantite_ml'] for item in blend), 13.5, places=2)
        self.assertLessEqual(cost, 1000)

    def test_unlimited_budget_prefers_expensive_relevant_essences(self):
        from laboratoire.lia_local_model import _select_essence_blend

        candidates = [
            {'id': 1, 'score': 1.0, 'prix_par_ml': 400.0, 'stock_ml': 9.0},
            {'id': 2, 'score': 0.9, 'prix_par_ml': 300.0, 'stock_ml': 7.0},
            {'id': 3, 'score': 0.8, 'prix_par_ml': 50.0, 'stock_ml': 20.0},
        ]
        blend, _ = _select_essence_blend(
            candidates,
            required_ml=13.5,
            prefer_expensive=True,
        )
        self.assertEqual({item['id'] for item in blend}, {1, 2})

    def test_followup_refinement_preserves_context(self):
        history = [
            {'role': 'user', 'content': 'Je veux un parfum boisé pour homme 100ml'},
            {'role': 'assistant', 'content': 'Je vous ai composé une création 100 ml avec Oud Royal Boisé.'},
        ]
        res = recommander_local("En 30ml plutôt", history=history)
        self.assertEqual(res['flacon_id'], self.flacon_30.id)
        self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_oud.id)

    def test_discussion_generale_sans_vente(self):
        res_fr = recommander_local("Qui es-tu et comment se passe ta journée ?", client_info={'prenom': 'Paul'})
        valid, err = validate_ia_response_schema(res_fr)
        self.assertTrue(valid, msg=err)
        self.assertIn('Numba AI', res_fr['message'])
        self.assertEqual(res_fr['flacon_id'], 0)
        self.assertEqual(res_fr['essences_pre_faites'], [])
        self.assertEqual(res_fr['parfums_existants_recommandes'], [])
        self.assertEqual(res_fr['accessoires'], [])
        self.assertEqual(res_fr['diffuseurs'], [])

        res_en = recommander_local("I just want to chat, how is your day going?")
        self.assertEqual(res_en['flacon_id'], 0)
        self.assertEqual(res_en['essences_pre_faites'], [])
        self.assertTrue(any(w in res_en['message'].lower() for w in ('chat', 'talk', 'doing well')))

    def test_demande_non_reconnue_n_est_pas_rejetee_comme_hors_contexte(self):
        from laboratoire.lia_local_model import _is_clear_topic_switch

        prompt = "Peux-tu m'aider à rédiger un message pour ma sœur ?"
        self.assertFalse(_is_clear_topic_switch(prompt))

        result = recommander_local(prompt)
        self.assertNotIn('hors du contexte', result['message'].lower())

    def test_changement_de_sujet_explicite_reste_detecte(self):
        from laboratoire.lia_local_model import _is_clear_topic_switch

        self.assertTrue(_is_clear_topic_switch("J'ai faim, que puis-je manger ?"))
        self.assertTrue(_is_clear_topic_switch("Autre sujet, aide-moi pour mes devoirs."))

    def test_social_small_talk_answers_the_question_naturally(self):
        for prompt in ('comment tu vas ?', 'esce tu va bien ??', 'ça va bien ?', 'how are you doing?'):
            with self.subTest(prompt=prompt):
                result = recommander_local(prompt, client_info={'prenom': 'Greg'})
                self.assertNotIn("pas sûr d'avoir compris", result['message'].lower())
                self.assertNotIn('parfum sur mesure', result['message'].lower())
                if prompt.lower().startswith('how'):
                    self.assertIn('doing', result['message'].lower())
                else:
                    self.assertIn('bien', result['message'].lower())
                    self.assertIn('Greg', result['message'])

    def test_social_followup_answers_wellbeing_and_activity_question(self):
        history = [
            {'role': 'user', 'content': 'Bonjour Lia, comment tu vas ?'},
            {'role': 'assistant', 'content': 'Ça va très bien, merci de demander ! Et toi, comment ça va ?'},
        ]
        result = recommander_local(
            'Ça va bien aussi, merci. Tu fais quoi aujourd’hui ?',
            history=history,
        )

        self.assertIn('ravie que tu ailles bien', result['message'].lower())
        self.assertIn('aujourd’hui', result['message'].lower())
        self.assertNotIn('comment ça va', result['message'].lower())
        self.assertEqual(result['flacon_id'], 0)
        self.assertEqual(result['parfums_existants_recommandes'], [])

    def test_is_available_and_chat_request_gets_a_direct_answer(self):
        result = recommander_local('Je voulais juste discuter un peu, tu es là ?')

        self.assertIn('oui, je suis là', result['message'].lower())
        self.assertIn('discuter', result['message'].lower())
        self.assertEqual(result['flacon_id'], 0)

    def test_available_perfume_question_returns_catalogue_perfume_not_custom_formula(self):
        result = recommander_local('Quels parfums boisés avez-vous ?')

        self.assertEqual(result['flacon_id'], 0)
        self.assertEqual(result['essences_pre_faites'], [])
        self.assertTrue(result['parfums_existants_recommandes'])
        self.assertEqual(result['accessoires'], [])
        self.assertEqual(result['diffuseurs'], [])

    def test_composition_rationale_answers_from_saved_formula_and_original_request(self):
        history = [
            {'role': 'user', 'content': 'Je veux un parfum boisé et frais en 50 ml.'},
            {
                'role': 'assistant',
                'content': 'Je vous ai composé une création avec Oud Royal Boisé et Agrumes Menthe Frais.',
                'metadata': {
                    '_lia_request_prompt': 'Je veux un parfum boisé et frais en 50 ml.',
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_50.id,
                        'quantite_demandee_ml': 50,
                        'essences_pre_faites': [
                            {'id': self.essence_oud.id, 'quantite_ml': 13.5},
                            {'id': self.essence_frais.id, 'quantite_ml': 9},
                        ],
                    },
                },
            },
        ]
        result = recommander_local(
            'Pourquoi tu as choisi ces essences ?',
            history=history,
        )

        self.assertIn('boisé et frais', result['message'].lower())
        self.assertIn('Oud Royal Boisé', result['message'])
        self.assertIn('Agrumes Menthe Frais', result['message'])
        self.assertNotIn('répondre à ta demande pour ta demande', result['message'].lower())
        self.assertEqual(result['flacon_id'], 0)

    def test_why_did_you_suggest_that_answers_from_saved_formula(self):
        history = [
            {'role': 'user', 'content': 'Je veux un parfum boisé et frais en 50 ml.'},
            {
                'role': 'assistant',
                'content': 'Je vous ai composé une création avec Oud Royal Boisé et Agrumes Menthe Frais.',
                'metadata': {
                    '_lia_request_prompt': 'Je veux un parfum boisé et frais en 50 ml.',
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_50.id,
                        'quantite_demandee_ml': 50,
                        'essences_pre_faites': [
                            {'id': self.essence_oud.id, 'quantite_ml': 13.5},
                            {'id': self.essence_frais.id, 'quantite_ml': 9},
                        ],
                    },
                },
            },
        ]
        for prompt in (
            'Pourquoi tu ma proposer ca ??',
            'non jaime bien uais quese que ta motiver a me proposer ca ??',
            'Quelles sont les raisons de ta dernière recommandation ?',
            'What made you choose this formula?',
        ):
            with self.subTest(prompt=prompt):
                result = recommander_local(prompt, history=history)

                self.assertIn('Oud Royal Boisé', result['message'])
                self.assertIn('Agrumes Menthe Frais', result['message'])
                self.assertIn('boisé et frais', result['message'].lower())
                self.assertNotIn('tu cherchais un parfum sur mesure', result['message'].lower())
                self.assertEqual(result['flacon_id'], 0)

    def test_compatibility_question_about_previous_formula_does_not_make_new_proposal(self):
        history = [
            {'role': 'user', 'content': 'Je veux un parfum boisé et frais.'},
            {
                'role': 'assistant',
                'content': 'Je vous ai composé une création avec Oud Royal Boisé et Agrumes Menthe Frais.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_50.id,
                        'quantite_demandee_ml': 50,
                        'essences_pre_faites': [
                            {'id': self.essence_oud.id, 'quantite_ml': 13.5},
                            {'id': self.essence_frais.id, 'quantite_ml': 9},
                        ],
                    },
                },
            },
        ]
        result = recommander_local(
            'Est-ce que les deux essences que tu as mélangées vont bien ensemble ?',
            history=history,
        )

        self.assertIn('Oud Royal Boisé', result['message'])
        self.assertIn('Agrumes Menthe Frais', result['message'])
        self.assertEqual(result['flacon_id'], 0)
        self.assertEqual(result['essences_pre_faites'], [])

    def test_intensity_concern_evaluates_saved_formula_instead_of_replacing_it(self):
        history = [
            {
                'role': 'assistant',
                'content': 'Je vous ai composé une création avec Oud Royal Boisé et Agrumes Menthe Frais.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'flacon_id': self.flacon_50.id,
                        'quantite_demandee_ml': 50,
                        'essences_pre_faites': [
                            {'id': self.essence_oud.id, 'quantite_ml': 13.5},
                            {'id': self.essence_frais.id, 'quantite_ml': 9},
                        ],
                    },
                },
            },
        ]
        result = recommander_local(
            'Je ne suis pas convaincu, ça risque de sentir trop fort ?',
            history=history,
        )

        self.assertIn('intensité', result['message'].lower())
        self.assertIn('ne vais donc pas te garantir', result['message'].lower())
        self.assertEqual(result['flacon_id'], 0)

    def test_first_ready_made_perfume_review_uses_the_previous_recommendation(self):
        history = [
            {
                'role': 'assistant',
                'content': f'Voici nos parfums prêts à l’emploi : {self.parfum_sauvage.nom}, {self.parfum_rose.nom}.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [
                            self.parfum_sauvage.id,
                            self.parfum_rose.id,
                        ],
                        'snapshot': {
                            'parfums_existants': [
                                {'id': self.parfum_sauvage.id, 'nom': self.parfum_sauvage.nom},
                                {'id': self.parfum_rose.id, 'nom': self.parfum_rose.nom},
                            ],
                        },
                    },
                },
            },
        ]
        result = recommander_local(
            'Quel est ton avis sur le premier parfum ? Est-ce qu’il tient longtemps ?',
            history=history,
        )

        self.assertIn(self.parfum_sauvage.nom, result['message'])
        self.assertNotIn(self.parfum_rose.nom, result['message'])
        self.assertIn('ne précise pas sa tenue réelle', result['message'])
        self.assertEqual(result['parfums_existants_recommandes'], [])

        followup = recommander_local(
            'Je trouve que tu le présentes comme boisé, mais il est plutôt frais, non ?',
            history=history + [{'role': 'assistant', 'content': result['message']}],
        )
        self.assertIn(self.parfum_sauvage.nom, followup['message'])
        self.assertNotIn(self.parfum_rose.nom, followup['message'])

    def test_perfume_profile_correction_checks_previous_catalogue_item(self):
        history = [
            {
                'role': 'assistant',
                'content': f'Voici le parfum {self.parfum_sauvage.nom}.',
                'metadata': {
                    '_lia_saved_proposal': {
                        'parfums_existants_recommandes': [self.parfum_sauvage.id],
                        'snapshot': {
                            'parfums_existants': [
                                {'id': self.parfum_sauvage.id, 'nom': self.parfum_sauvage.nom},
                            ],
                        },
                    },
                },
            },
        ]
        result = recommander_local(
            'Je trouve que tu le présentes comme boisé, mais il est plutôt frais, non ?',
            history=history,
        )

        self.assertIn(self.parfum_sauvage.nom, result['message'])
        self.assertIn('notes boisées et fraîches', result['message'].lower())
        self.assertEqual(result['flacon_id'], 0)

    def test_unavailable_requested_bottle_size_is_explained(self):
        Flacon.objects.filter(id__in=[self.flacon_30.id, self.flacon_50.id, self.flacon_100.id]).update(actif=False)
        Flacon.objects.create(
            nom='Flacon Prestige 75ml',
            reference_sku='FL-LOCAL-75',
            contenance_ml=75,
            prix_unitaire=Decimal('6000.00'),
            stock_quantite=10,
            actif=True,
        )

        result = recommander_local('Je veux un parfum boisé sur mesure en 50 ml')

        self.assertEqual(result['quantite_demandee_ml'], 50)
        self.assertEqual(result['flacon_id'], Flacon.objects.get(reference_sku='FL-LOCAL-75').id)
        self.assertIn('format demandé de 50 ml', result['message'].lower())
        self.assertIn('75 ml', result['message'])

    def test_composition_question_explains_single_essence_instead_of_reviewing_product(self):
        history = [
            {'role': 'user', 'content': 'propose moi un truc'},
            {
                'role': 'assistant',
                'content': 'Je vous ai composé une création sur-mesure en flacon de 50 ml avec Oud Royal Boisé.',
                'metadata': {
                    'flacon_id': self.flacon_50.id,
                    'quantite_demandee_ml': 50,
                    'essences_pre_faites': [
                        {'id': self.essence_oud.id, 'quantite_ml': 22.5},
                    ],
                    'ingredients_sur_mesure': [],
                    'parfums_existants_recommandes': [],
                },
            },
        ]
        questions = (
            'pourquoi une seule essence ??',
            "non je demande pourquoi tu ne ma fourni que une seule essence dans la composition que tu as faite ??",
        )
        for prompt in questions:
            with self.subTest(prompt=prompt):
                result = recommander_local(prompt, history=history, client_info={'prenom': 'Greg'})
                self.assertIn('22,5', result['message'])
                self.assertIn('27,5', result['message'])
                self.assertIn('45 %', result['message'])
                self.assertIn('plusieurs essences', result['message'].lower())
                self.assertNotIn('mon avis sur l’essence', result['message'].lower())
                self.assertEqual(result['flacon_id'], 0)
                self.assertEqual(result['essences_pre_faites'], [])

        without_history = recommander_local('pourquoi une seule essence ?')
        self.assertIn('pas le détail', without_history['message'].lower())
        self.assertIn('plusieurs essences', without_history['message'].lower())

    def test_comparaison_deux_essences_et_deux_parfums(self):
        res_ess = recommander_local(
            "Quelle est la différence entre l'essence Vanille Bourbon Douce et l'essence Oud Royal Boisé ?"
        )
        valid, err = validate_ia_response_schema(res_ess)
        self.assertTrue(valid, msg=err)
        self.assertEqual(res_ess['flacon_id'], 0)
        self.assertEqual(res_ess['essences_pre_faites'], [])
        self.assertIn('Vanille Bourbon Douce', res_ess['message'])
        self.assertIn('Oud Royal Boisé', res_ess['message'])
        self.assertIn('FCFA/ml', res_ess['message'])

        res_parfum = recommander_local("Compare Élixir Sauvage Intense et Rose Douceur")
        self.assertEqual(res_parfum['flacon_id'], 0)
        self.assertEqual(res_parfum['parfums_existants_recommandes'], [])
        self.assertIn('Élixir Sauvage Intense', res_parfum['message'])
        self.assertIn('Rose Douceur', res_parfum['message'])

        res_vague = recommander_local("Peux-tu comparer deux essences pour moi ?")
        self.assertEqual(res_vague['flacon_id'], 0)
        self.assertIn('noms', res_vague['message'].lower())

    def test_avis_produit_essence_et_parfum(self):
        res_ess = recommander_local("Quel est ton avis sur l'essence Oud Royal Boisé ?")
        valid, err = validate_ia_response_schema(res_ess)
        self.assertTrue(valid, msg=err)
        self.assertEqual(res_ess['flacon_id'], 0)
        self.assertEqual(res_ess['essences_pre_faites'], [])
        self.assertIn('Oud Royal Boisé', res_ess['message'])
        self.assertIn('300 FCFA/ml', res_ess['message'])

        res_parfum = recommander_local("Que penses-tu du parfum Élixir Sauvage Intense ?")
        self.assertEqual(res_parfum['flacon_id'], 0)
        self.assertEqual(res_parfum['parfums_existants_recommandes'], [])
        self.assertIn('Élixir Sauvage Intense', res_parfum['message'])
        self.assertIn('Sauvage Dior', res_parfum['message'])

    def test_budget_trop_petit_conserve_comportement_historique(self):
        # Budget de 2000 FCFA : inférieur même au flacon 30 ml (2500 + 13.5*150 = 4525) et aucun parfum prêt <= 2000
        res = recommander_local("Je veux un parfum à la vanille avec un budget de 2000 FCFA")
        valid, err = validate_ia_response_schema(res)
        self.assertTrue(valid, msg=err)
        self.assertEqual(res['flacon_id'], 0)
        self.assertEqual(res['essences_pre_faites'], [])
        self.assertEqual(res['parfums_existants_recommandes'], [])
        self.assertIn('2000 FCFA', res['message'])
        self.assertIn('30 ml', res['message'])

    @override_settings(GROQ_API_KEY='', HUGGINGFACE_API_KEY='', OLLAMA_URL='')
    @patch.dict('os.environ', {
        'LLM_PROVIDER': 'gemini',
        'GEMINI_API_KEY': 'fake-key',
        'GROQ_API_KEY': '',
        'HUGGINGFACE_API_KEY': '',
        'HF_API_KEY': '',
        'OLLAMA_URL': '',
    })
    @patch('google.genai.Client')
    def test_automatic_fallback_to_local_on_gemini_quota_error(self, mock_genai):
        mock_genai.return_value.models.generate_content.side_effect = Exception("429 RESOURCE_EXHAUSTED quota exceeded")
        res = demander_recommandation_ia("Je veux un parfum à la vanille 50ml")
        self.assertNotIn('error', res)
        self.assertEqual(res['flacon_id'], self.flacon_50.id)
        self.assertEqual(res['essences_pre_faites'][0]['id'], self.essence_vanille.id)


class LiaLocalAPITests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username='client_lia',
            email='client_lia@example.com',
            password='password123',
            first_name='Marie',
            telephone='+22507000001',
        )
        self.flacon = Flacon.objects.create(
            nom='Flacon API 50ml',
            reference_sku='FL-API-LOC',
            contenance_ml=50,
            prix_unitaire=Decimal('3000.00'),
            stock_quantite=10,
            actif=True,
        )
        self.essence = Essence.objects.create(
            nom='Jasmin Étoilé',
            marque='Grasse',
            code_reference='ESS-JAS-API',
            categorie='premium',
            notes_coeur='Jasmin Sambac, Rose',
            description_ia='Essence florale douce',
            prix_par_ml=Decimal('100.00'),
            actif=True,
        )
        LotEssence.objects.create(essence=self.essence, stock_ml=Decimal('100.00'), actif=True)

    def test_api_answers_cheapest_from_an_archived_selection_without_recommending_again(self):
        from laboratoire.models import IAConversation, IAConversationMessage

        cheaper = Parfum.objects.create(
            nom='Parfum API Économique',
            reference_sku='PAR-API-CHEAP',
            contenance_ml=50,
            prix_unitaire=Decimal('8000.00'),
            stock_quantite=5,
            actif=True,
        )
        costlier = Parfum.objects.create(
            nom='Parfum API Premium',
            reference_sku='PAR-API-EXPENSIVE',
            contenance_ml=50,
            prix_unitaire=Decimal('15000.00'),
            stock_quantite=5,
            actif=True,
        )
        session = self.client.session
        session['lia_conversation_key'] = 'lia-cheapest-recall-api'
        session.save()
        conversation = IAConversation.objects.create(
            session_key='lia-cheapest-recall-api',
        )
        IAConversationMessage.objects.create(
            conversation=conversation,
            role='assistant',
            content='Voici la création sur mesure.',
            metadata={
                '_lia_request_prompt': 'Je veux un parfum avec un budget de 20 000 FCFA.',
                '_lia_saved_proposal': {
                    'flacon_id': self.flacon.id,
                    'budget_max_fcfa': 20000,
                    'essences_pre_faites': [{'id': self.essence.id, 'quantite_ml': 22.5}],
                },
            },
        )
        IAConversationMessage.objects.create(
            conversation=conversation,
            role='assistant',
            content='Voici les deux parfums proposés.',
            metadata={
                '_lia_saved_proposal': {
                    'budget_max_fcfa': 20000,
                    'parfums_existants_recommandes': [cheaper.id, costlier.id],
                    'snapshot': {
                        'parfums_existants': [
                            {'id': cheaper.id, 'nom': cheaper.nom, 'prix_actuel': '8000.00'},
                            {'id': costlier.id, 'nom': costlier.nom, 'prix_actuel': '15000.00'},
                        ],
                    },
                },
            },
        )

        with (
            patch(
                'laboratoire.views.demander_recommandation_ia',
                side_effect=lambda prompt, **kwargs: recommander_local(prompt, **kwargs),
            ),
            patch('laboratoire.views.generer_resume_conversation', return_value='Résumé'),
            patch('threading.Thread.start', return_value=None),
        ):
            budget_response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': "Tu te rappelles quel budget je t'avais donné ?"},
                format='json',
            )
            essence_response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': 'Quelle essence tu avais choisie pour moi ?'},
                format='json',
            )
            cheapest_response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': 'Parmi ceux-là, lequel était le moins cher ?'},
                format='json',
            )

        self.assertEqual(budget_response.status_code, status.HTTP_200_OK)
        self.assertIn('20 000 FCFA', budget_response.data['message'])
        self.assertEqual(essence_response.status_code, status.HTTP_200_OK)
        self.assertIn('Jasmin Étoilé', essence_response.data['message'])
        self.assertEqual(cheapest_response.status_code, status.HTTP_200_OK)
        self.assertIn('Parfum API Économique', cheapest_response.data['message'])
        self.assertIn('8 000 FCFA', cheapest_response.data['message'])
        self.assertEqual(cheapest_response.data['parfums_existants'], [])

    def test_api_recalls_custom_formula_for_rationale_and_composition_followups(self):
        from laboratoire.models import IAConversation, IAConversationMessage

        session = self.client.session
        session['lia_conversation_key'] = 'lia-formula-recall-api'
        session.save()
        conversation = IAConversation.objects.create(
            session_key='lia-formula-recall-api',
        )
        IAConversationMessage.objects.create(
            conversation=conversation,
            role='user',
            content='Je veux un parfum boisé et frais en 50 ml.',
        )
        IAConversationMessage.objects.create(
            conversation=conversation,
            role='assistant',
            content='Voici la création sur mesure.',
            metadata={
                '_lia_request_prompt': 'Je veux un parfum boisé et frais en 50 ml.',
                '_lia_saved_proposal': {
                    'flacon_id': self.flacon.id,
                    'quantite_demandee_ml': 50,
                    'essences_pre_faites': [
                        {'id': self.essence.id, 'nom': self.essence.nom, 'quantite_ml': 13.5},
                    ],
                },
            },
        )

        with (
            patch(
                'laboratoire.views.demander_recommandation_ia',
                side_effect=lambda prompt, **kwargs: recommander_local(prompt, **kwargs),
            ),
            patch('laboratoire.views.generer_resume_conversation', return_value='Résumé'),
            patch('threading.Thread.start', return_value=None),
        ):
            rationale_response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': 'Pourquoi tu ma proposer ca ??'},
                format='json',
            )
            composition_response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': 'De quoi était composer le dernier parfums tu ma composer ??'},
                format='json',
            )

        self.assertEqual(rationale_response.status_code, status.HTTP_200_OK)
        self.assertIn(self.essence.nom, rationale_response.data['message'])
        self.assertNotIn('tu cherchais un parfum sur mesure', rationale_response.data['message'].lower())
        self.assertEqual(composition_response.status_code, status.HTTP_200_OK)
        self.assertIn(self.essence.nom, composition_response.data['message'])
        self.assertIn('50 ml', composition_response.data['message'])
        self.assertEqual(composition_response.data['essences_pre_faites'], [])

    def test_api_sends_summary_and_recent_turns_and_refreshes_conversation(self):
        from laboratoire.models import IAConversation, IAConversationMessage, IAConversationSummary

        client = self.user.client
        older_conversation = IAConversation.objects.create(
            client=client,
            session_key='lia-old-conversation',
        )
        current_conversation = IAConversation.objects.create(
            client=client,
            session_key='lia-current-conversation',
        )
        old_timestamp = timezone.now() - timedelta(days=1)
        IAConversation.objects.filter(pk=older_conversation.pk).update(updated_at=old_timestamp)
        IAConversation.objects.filter(pk=current_conversation.pk).update(updated_at=old_timestamp + timedelta(minutes=1))
        IAConversationMessage.objects.create(
            conversation=older_conversation,
            role='user',
            content='ANCIEN SUJET À NE PAS UTILISER',
        )
        IAConversationMessage.objects.create(
            conversation=current_conversation,
            role='user',
            content='Je cherche un parfum boisé',
        )
        IAConversationMessage.objects.create(
            conversation=current_conversation,
            role='assistant',
            content='Quel est votre budget maximal ?',
        )
        IAConversationMessage.objects.create(
            conversation=current_conversation,
            role='assistant',
            content='Je vous avais proposé Oud Royal.',
            metadata={
                'budget_max_fcfa': 200000,
                'essences_pre_faites': [{'id': 42, 'nom': 'Oud Royal', 'quantite_ml': 20}],
            },
        )
        IAConversationSummary.objects.create(
            conversation=current_conversation,
            summary_text='Le client préfère les parfums boisés.',
        )

        self.client.force_authenticate(user=self.user)
        with (
            patch('laboratoire.views.demander_recommandation_ia') as mock_ia,
            patch('laboratoire.views.generer_resume_conversation', return_value='Résumé mis à jour'),
            patch('threading.Thread.start', return_value=None),
        ):
            mock_ia.return_value = {'message': 'Quel budget souhaitez-vous ?', 'parfums_existants_recommandes': []}
            response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': '200000'},
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        history = mock_ia.call_args.kwargs['history']
        self.assertEqual([message['content'] for message in history], [
            'Je cherche un parfum boisé',
            'Quel est votre budget maximal ?',
            'Je vous avais proposé Oud Royal.',
        ])
        self.assertEqual(mock_ia.call_args.kwargs['resume'], 'Le client préfère les parfums boisés.')
        self.assertTrue(
            current_conversation.messages.filter(role='user', content='200000').exists()
        )
        current_conversation.refresh_from_db()
        self.assertGreater(current_conversation.updated_at, old_timestamp)
        self.assertFalse(older_conversation.messages.filter(content='200000').exists())

    def test_api_keeps_and_loads_saved_proposals_after_history_cleanup(self):
        from laboratoire.models import IAConversation, IAConversationMessage

        conversation = IAConversation.objects.create(
            client=self.user.client,
            session_key='lia-proposal-archive',
        )
        saved_proposal = IAConversationMessage.objects.create(
            conversation=conversation,
            role='assistant',
            content='Je vous ai proposé Oud Royal en flacon de 50 ml.',
            metadata={
                '_lia_request_prompt': 'Je cherche un parfum boisé.',
                'flacon_id': self.flacon.id,
                'quantite_demandee_ml': 50,
                'essences_pre_faites': [{'id': self.essence.id, 'quantite_ml': 22.5}],
            },
        )
        IAConversationMessage.objects.bulk_create([
            IAConversationMessage(
                conversation=conversation,
                role='user',
                content=f'Échange ordinaire numéro {index}',
            )
            for index in range(35)
        ])
        self.client.force_authenticate(user=self.user)
        with (
            patch('laboratoire.views.demander_recommandation_ia') as mock_ia,
            patch('laboratoire.views.generer_resume_conversation', return_value='Résumé'),
            patch('threading.Thread.start', return_value=None),
        ):
            mock_ia.return_value = {'message': 'Je retrouve votre proposition.', 'parfums_existants_recommandes': []}
            response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': "Je n'aime pas ce que tu m'as proposé"},
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(IAConversationMessage.objects.filter(pk=saved_proposal.pk).exists())
        saved_proposal.refresh_from_db()
        self.assertIn('_lia_saved_proposal', saved_proposal.metadata)
        proposals_passed = mock_ia.call_args.kwargs['saved_proposals']
        self.assertEqual(len(proposals_passed), 1)
        self.assertEqual(
            proposals_passed[0]['metadata']['_lia_saved_proposal']['essences_pre_faites'][0]['id'],
            self.essence.id,
        )

    def test_api_persists_full_rendered_custom_proposal(self):
        from laboratoire.models import IAConversation, IAConversationMessage

        IAConversation.objects.create(
            client=self.user.client,
            session_key='lia-save-rendered-proposal',
        )
        self.client.force_authenticate(user=self.user)
        with (
            patch('laboratoire.views.demander_recommandation_ia') as mock_ia,
            patch('laboratoire.views.generer_resume_conversation', return_value='Résumé'),
            patch('threading.Thread.start', return_value=None),
        ):
            mock_ia.return_value = {
                'message': 'Voici votre création sur mesure.',
                'quantite_demandee_ml': 50,
                'budget_max_fcfa': 0,
                'flacon_id': self.flacon.id,
                'essences_pre_faites': [{'id': self.essence.id, 'quantite_ml': 22.5}],
                'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [],
                'accessoires': [],
                'diffuseurs': [],
            }
            response = self.client.post(
                '/api/v1/lab/ia-recommandation/',
                {'prompt': 'Je veux un parfum floral au jasmin.'},
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        assistant_message = IAConversationMessage.objects.get(
            role='assistant',
            content='Voici votre création sur mesure.',
        )
        proposal = assistant_message.metadata['_lia_saved_proposal']
        self.assertEqual(proposal['flacon_id'], self.flacon.id)
        self.assertEqual(proposal['essences_pre_faites'][0]['id'], self.essence.id)
        self.assertEqual(proposal['snapshot']['flacon']['contenance_ml'], 50)
        self.assertEqual(proposal['snapshot']['essences_pre_faites'][0]['nom'], self.essence.nom)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_api_ia_recommandation_local_end_to_end(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': 'Bonjour, je veux un parfum floral au jasmin'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('Marie', resp.data['message'])
        self.assertEqual(resp.data['flacon']['id'], self.flacon.id)
        self.assertEqual(len(resp.data['essences_pre_faites']), 1)
        self.assertEqual(resp.data['essences_pre_faites'][0]['id'], self.essence.id)
        self.assertAlmostEqual(resp.data['essences_pre_faites'][0]['quantite_ml'], 22.5, places=2)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_api_uses_numeric_reply_to_budget_question(self):
        self.client.force_authenticate(user=self.user)
        first_response = self.client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': 'prix maximum'},
            format='json',
        )
        self.assertEqual(first_response.status_code, status.HTTP_200_OK)
        self.assertIn('budget maximal', first_response.data['message'].lower())

        budget_response = self.client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': '200000'},
            format='json',
        )
        self.assertEqual(budget_response.status_code, status.HTTP_200_OK)
        self.assertNotIn('budget maximal', budget_response.data['message'].lower())
        self.assertIsNotNone(budget_response.data['flacon'])
        self.assertEqual(budget_response.data['essences_pre_faites'][0]['id'], self.essence.id)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_anonymous_api_keeps_budget_context_with_session_cookie(self):
        first_response = self.client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': 'prix maximum'},
            format='json',
        )
        self.assertEqual(first_response.status_code, status.HTTP_200_OK)
        self.assertIn('sessionid', first_response.cookies)
        self.assertIn('budget maximal', first_response.data['message'].lower())

        budget_response = self.client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': '200000'},
            format='json',
        )
        self.assertEqual(budget_response.status_code, status.HTTP_200_OK)
        self.assertNotIn('budget maximal', budget_response.data['message'].lower())
        self.assertIsNotNone(budget_response.data['flacon'])
        self.assertEqual(budget_response.data['essences_pre_faites'][0]['id'], self.essence.id)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_anonymous_api_without_session_cookie_does_not_invent_context(self):
        from rest_framework.test import APIClient

        first_client = APIClient()
        first_response = first_client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': 'prix maximum'},
            format='json',
        )
        self.assertEqual(first_response.status_code, status.HTTP_200_OK)

        second_client = APIClient()
        budget_response = second_client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': '200000'},
            format='json',
        )
        self.assertEqual(budget_response.status_code, status.HTTP_200_OK)
        self.assertIn('budget maximal', budget_response.data['message'].lower())
        self.assertIsNone(budget_response.data['flacon'])
        self.assertEqual(budget_response.data['essences_pre_faites'], [])

    def test_management_command_train_lia(self):
        call_command('train_lia', evaluate=True)

    def test_vider_discussion_et_isolation_utilisateur(self):
        from laboratoire.models import IAConversation, IAConversationMessage, IAConversationSummary

        User = get_user_model()
        other_user = User.objects.create_user(
            username='client_lia_2',
            email='client_lia_2@example.com',
            password='password123',
            first_name='Paul',
            telephone='+22507000002',
        )

        conv1 = IAConversation.objects.create(client=self.user.client, session_key='sess-u1')
        IAConversationMessage.objects.create(conversation=conv1, role='user', content='Salut Numba')
        IAConversationMessage.objects.create(conversation=conv1, role='assistant', content='Bonjour Marie')
        IAConversationSummary.objects.create(conversation=conv1, summary_text='Client cherche parfum')

        conv2 = IAConversation.objects.create(client=other_user.client, session_key='sess-u2')
        IAConversationMessage.objects.create(conversation=conv2, role='user', content='Message Paul')

        # Anonyme -> 401 sur les deux endpoints
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.delete('/api/v1/lab/ia-conversations/').status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.delete('/api/v1/lab/ia-conversations/resume/').status_code, status.HTTP_401_UNAUTHORIZED)

        # User 1 vide uniquement SA discussion via DELETE /ia-conversations/
        self.client.force_authenticate(user=self.user)
        resp_del = self.client.delete('/api/v1/lab/ia-conversations/')
        self.assertEqual(resp_del.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_del.data['messages_supprimes'], 2)
        self.assertEqual(IAConversationMessage.objects.filter(conversation__client=self.user.client).count(), 0)
        self.assertEqual(IAConversationSummary.objects.filter(conversation__client=self.user.client).count(), 0)
        # La discussion de other_user est intacte
        self.assertEqual(IAConversationMessage.objects.filter(conversation__client=other_user.client).count(), 1)

        # User 2 vide sa discussion via DELETE /ia-conversations/resume/ même sans summary existant (pas de 404)
        self.client.force_authenticate(user=other_user)
        resp_res = self.client.delete('/api/v1/lab/ia-conversations/resume/')
        self.assertEqual(resp_res.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_res.data['messages_supprimes'], 1)
        self.assertEqual(IAConversationMessage.objects.filter(conversation__client=other_user.client).count(), 0)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_persistance_budget_et_confirmation_parfum_sur_mesure(self):
        from laboratoire.lia_local_model import recommander_local
        from laboratoire.models import IAConversation, IAConversationMessage, IAConversationSummary

        # 1. Budget insuffisant (2000 FCFA) -> doit rester en français et ne pas recommander de parfum cher
        res1 = recommander_local("je veux un bon parfums avec un budget de 2000")
        self.assertEqual(res1['budget_max_fcfa'], 2000)
        self.assertEqual(res1['flacon_id'], 0)
        self.assertEqual(res1['parfums_existants_recommandes'], [])
        self.assertIn('2000', res1['message'])

        # 2. Confirmation courte ("vas y voir") après proposition sur-mesure + persistance du budget
        history_prop = [
            {'role': 'user', 'content': 'je veux un bon parfums avec un budget de 2000'},
            {
                'role': 'assistant',
                'content': "Aucun parfum prêt à l'emploi en stock ne correspond exactement à ce budget pour le moment, souhaitez-vous que je vous compose une création sur-mesure ?",
            },
        ]
        res2 = recommander_local("vas y voir", history=history_prop, resume="Demande: budget 2000")
        self.assertEqual(res2['parfums_existants_recommandes'], [])
        self.assertEqual(res2['budget_max_fcfa'], 2000)
        self.assertEqual(res2['flacon_id'], 0)

        # 3. Formulation naturelle ("mas tu ma proposer de me faire un parfum person...")
        res3 = recommander_local(
            "mas tu ma proposer de me faire un parfum person et jai valider norh jai pas un grand budget stp",
            history=history_prop,
            resume="Demande: budget 2000",
        )
        self.assertEqual(res3['parfums_existants_recommandes'], [])
        self.assertEqual(res3['budget_max_fcfa'], 2000)
        self.assertEqual(res3['flacon_id'], 0)

        # 4. Suite explicite ("un parfum sur mesure") en API même avec un résumé existant en DB -> budget toujours conservé !
        conv = IAConversation.objects.create(client=self.user.client, session_key='sess-budget-persist')
        IAConversationMessage.objects.create(conversation=conv, role='user', content='je veux un bon parfums avec un budget de 2000')
        IAConversationMessage.objects.create(conversation=conv, role='assistant', content="Votre budget de 2000 FCFA est trop petit.")
        IAConversationSummary.objects.create(conversation=conv, summary_text='Demandes récentes : budget max 2000 FCFA')

        self.client.force_authenticate(user=self.user)
        resp4 = self.client.post(
            '/api/v1/lab/ia-recommandation/',
            {'prompt': 'un parfum sur mesure'},
            format='json',
        )
        self.assertEqual(resp4.status_code, status.HTTP_200_OK)
        self.assertIsNone(resp4.data['flacon'])
        self.assertEqual(resp4.data['essences_pre_faites'], [])
        self.assertEqual(resp4.data['parfums_existants'], [])
        self.assertIn('2000', resp4.data['message'])

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_salutation_courte_yo_apres_demande_parfum(self):
        from laboratoire.lia_local_model import recommander_local

        history_parfum = [
            {'role': 'user', 'content': 'je veux un parfum sur mesure'},
            {'role': 'assistant', 'content': 'Voici une création sur-mesure en 50 ml.'},
        ]
        for msg in ('yo', 'ca va bien ?', 'ok cool', 'merci beaucoup'):
            res = recommander_local(msg, history=history_parfum, resume='Client a demandé un parfum sur mesure')
            self.assertEqual(res['flacon_id'], 0, f"Message '{msg}' ne doit pas créer un flacon")
            self.assertEqual(res['essences_pre_faites'], [])
            self.assertEqual(res['parfums_existants_recommandes'], [])

    def test_separation_sujets_apres_salutation_et_admin_discussions(self):
        from django.contrib import admin
        from laboratoire.lia_local_model import recommander_local
        from laboratoire.models import IAConversation, IAConversationMessage, IAConversationSummary

        # Vérifie que les 3 tables de discussion sont bien enregistrées dans Django Admin
        self.assertIn(IAConversation, admin.site._registry)
        self.assertIn(IAConversationMessage, admin.site._registry)
        self.assertIn(IAConversationSummary, admin.site._registry)

        # Un 'yo' entre deux demandes coupe la propagation d'un vieux budget/sujet
        history_split = [
            {'role': 'user', 'content': 'je veux un parfum avec budget 2000'},
            {'role': 'assistant', 'content': 'Votre budget est trop petit.'},
            {'role': 'user', 'content': 'yo'},
            {'role': 'assistant', 'content': 'Bonjour !'},
        ]
        res_new = recommander_local('je veux un parfum boisé', history=history_split)
        self.assertEqual(res_new['budget_max_fcfa'], 0)
        self.assertGreater(res_new['flacon_id'], 0)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'local'})
    def test_rappel_proposition_jusqu_a_3_dernieres_reponses_max(self):
        from laboratoire.lia_local_model import recommander_local
        from catalogue.models import Flacon

        flacon_small = Flacon.objects.create(
            nom='Flacon 30ml Test',
            reference_sku='FL-30-REC',
            contenance_ml=30,
            prix_unitaire=Decimal('1500.00'),
            stock_quantite=5,
            actif=True,
        )

        # Proposition exacte sauvegardée il y a 2 réponses assistant (avant "yo")
        history_2_back = [
            {'role': 'user', 'content': 'fais moi un parfum sur mesure 30ml jasmin'},
            {
                'role': 'assistant',
                'content': 'Voici une création sur-mesure en 30 ml.',
                'metadata': {
                    'flacon_id': flacon_small.id,
                    'quantite_demandee_ml': 30,
                    'budget_max_fcfa': 0,
                    'essences_pre_faites': [{'id': self.essence.id, 'quantite_ml': 13.5}],
                },
            },
            {'role': 'user', 'content': 'yo'},
            {'role': 'assistant', 'content': 'Bonjour Marie !'},
        ]
        res_recall = recommander_local('fait alors le parfum que mavait proposer', history=history_2_back)
        self.assertEqual(res_recall['flacon_id'], flacon_small.id)
        self.assertEqual(res_recall['essences_pre_faites'][0]['id'], self.essence.id)
        self.assertAlmostEqual(res_recall['essences_pre_faites'][0]['quantite_ml'], 13.5, places=2)

        # Au-delà des 3 dernières réponses assistant (4e réponse en arrière), on ne remonte plus cette ancienne proposition
        history_4_back = [
            {'role': 'user', 'content': 'fais moi un parfum 30ml'},
            {
                'role': 'assistant',
                'content': 'Ancienne proposition 30 ml.',
                'metadata': {
                    'flacon_id': flacon_small.id,
                    'quantite_demandee_ml': 30,
                    'essences_pre_faites': [{'id': self.essence.id, 'quantite_ml': 13.5}],
                },
            },
            {'role': 'user', 'content': 'yo'},
            {'role': 'assistant', 'content': 'Bonjour !'},
            {'role': 'user', 'content': 'ca va ?'},
            {'role': 'assistant', 'content': 'Très bien merci !'},
            {'role': 'user', 'content': 'merci'},
            {'role': 'assistant', 'content': 'Avec plaisir !'},
        ]
        res_too_old = recommander_local('fait alors le parfum que mavait proposer', history=history_4_back)
        # Ne doit pas rappeler le flacon 30ml d'il y a 4 réponses : compose avec le flacon par défaut (50ml)
        self.assertEqual(res_too_old['flacon_id'], self.flacon.id)

        # Formulation collée 'dejafait' -> parfum_existant
        from laboratoire.lia_local_model import normalize_text, _apply_intent_guardrails, extraire_contraintes
        self.assertEqual(normalize_text('et pour un parfum dejafait'), 'et pour un parfum deja fait')
        self.assertEqual(
            _apply_intent_guardrails('et pour un parfum dejafait', 'parfum_sur_mesure', 0.5, extraire_contraintes('et pour un parfum dejafait')),
            'parfum_existant',
        )

    def test_model_training_never_reads_client_conversations(self):
        from laboratoire.lia_local_model import build_model_payload
        from laboratoire.models import IAConversationMessage

        with patch(
            'laboratoire.models.IAConversationMessage.objects.order_by',
            side_effect=AssertionError('Client conversations must not be queried for training'),
        ) as query_conversations:
            built = build_model_payload()

        query_conversations.assert_not_called()
        self.assertEqual(built['training_stats']['conversation_samples_added'], 0)

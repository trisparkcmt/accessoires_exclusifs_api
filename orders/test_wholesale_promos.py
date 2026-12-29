from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from rest_framework.test import APITestCase

from catalogue.models import (
    CategorieParfum,
    Essence,
    FormatGrosEssence,
    PalierPrixGros,
    Parfum,
    ProduitFiniEssence,
    VenteGrosConfig,
)
from orders.models import (
    CodePromoVenteGros,
    Panier,
    PanierLigneFormatGrosEssence,
    PanierLigneParfum,
    PanierLigneProduitFiniEssence,
)


class CodePromoVenteGrosTests(APITestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_superuser(
            username='admin-code-gros',
            email='admin-code-gros@example.com',
            password='test-password',
            telephone='+2250700000011',
        )
        self.client_user = user_model.objects.create_user(
            username='client-code-gros',
            email='client-code-gros@example.com',
            password='test-password',
            telephone='+2250700000012',
        )
        self.other_user = user_model.objects.create_user(
            username='autre-client-code-gros',
            email='autre-client-code-gros@example.com',
            password='test-password',
            telephone='+2250700000013',
        )
        self.category = CategorieParfum.objects.create(
            nom='Gros oriental',
            slug='gros-oriental',
        )
        self.parfum = Parfum.objects.create(
            nom='Parfum pour gros',
            slug='parfum-pour-gros',
            reference_sku='SKU-PROMO-GROS',
            contenance_ml=50,
            prix_unitaire=Decimal('10000.00'),
            stock_quantite=100,
            categorie=self.category,
            actif=True,
        )
        self.essence = Essence.objects.create(
            marque='Maison',
            nom='Essence gros',
            code_reference='ESS-PROMO-GROS',
            prix_par_ml=Decimal('10.00'),
            actif=True,
        )
        self.format_gros = FormatGrosEssence.objects.create(
            essence=self.essence,
            nom='10 litres',
            volume_ml=10000,
            prix_unitaire=Decimal('80000.00'),
            actif=True,
        )
        config = VenteGrosConfig.get_solo()
        config.vente_gros_parfums_active = True
        config.vente_gros_huiles_active = True
        config.vente_gros_essences_active = True
        config.minimum_parfums = 1
        config.categories_parfum_eligibles.set([self.category])
        config.save()
        self.panier = Panier.objects.create(client=self.client_user.client)
        self.parfum_line = PanierLigneParfum.objects.create(
            panier=self.panier,
            parfum=self.parfum,
            quantite=12,
            vente_gros=True,
            prix_unitaire_snapshot=Decimal('10000.00'),
            sous_total=Decimal('120000.00'),
        )
        self.admin_url = reverse('admin-codes-promo-gros-list')
        self.apply_url = reverse('panier-appliquer-promo')
        self.checkout_url = reverse('commande-passer')

    def creer_code(self, **overrides):
        payload = {
            'panier_id': self.panier.id,
            'mode_remise': 'globale',
            'montant_global': '5000.00',
            'min_parfums': 10,
            'max_parfums': 15,
        }
        payload.update(overrides)
        self.client.force_authenticate(self.admin)
        return self.client.post(self.admin_url, payload, format='json')

    def test_admin_cree_code_global_a_usage_unique_pour_panier_gros(self):
        response = self.creer_code()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['code'].startswith('GROS-'))
        self.assertEqual(response.data['client_id'], self.client_user.client.id)
        self.assertEqual(response.data['familles_autorisees'], ['parfums'])

        self.client.force_authenticate(self.client_user)
        apply_response = self.client.post(
            self.apply_url,
            {'code_promo': response.data['code'], 'panier_id': self.panier.id},
            format='json',
        )

        self.assertEqual(apply_response.status_code, 200, apply_response.data)
        self.assertEqual(apply_response.data['remise_montant'], '5000.00')
        self.assertEqual(apply_response.data['total'], '115000.00')

    def test_code_promo_utilise_prix_catalogue_sans_palier_gros(self):
        PalierPrixGros.objects.create(
            content_type=ContentType.objects.get_for_model(Parfum),
            object_id=self.parfum.id,
            quantite_min=10,
            prix_unitaire=Decimal('8000.00'),
        )
        essence_huile = Essence.objects.create(
            marque='Maison',
            nom='Huile code promo',
            code_reference='ESS-PROMO-HUILE',
            prix_par_ml=Decimal('10.00'),
            actif=True,
        )
        huile = ProduitFiniEssence.objects.create(
            essence=essence_huile,
            taille_ml=30,
            prix=Decimal('5000.00'),
            actif=True,
        )
        PalierPrixGros.objects.create(
            content_type=ContentType.objects.get_for_model(ProduitFiniEssence),
            object_id=huile.id,
            quantite_min=2,
            prix_unitaire=Decimal('4000.00'),
        )
        PanierLigneProduitFiniEssence.objects.create(
            panier=self.panier,
            produit_fini_essence=huile,
            quantite=2,
            vente_gros=True,
            prix_unitaire_snapshot=Decimal('4000.00'),
            sous_total=Decimal('8000.00'),
        )
        config = VenteGrosConfig.get_solo()
        config.minimum_huiles = 2
        config.save()
        promo_response = self.creer_code(
            code='GROS-PRIX-CATALOGUE',
            montant_global='5000.00',
            min_huiles=2,
            max_huiles=2,
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)

        self.client.force_authenticate(self.client_user)
        apply_response = self.client.post(
            self.apply_url,
            {'code_promo': promo_response.data['code'], 'panier_id': self.panier.id},
            format='json',
        )

        self.assertEqual(apply_response.status_code, 200, apply_response.data)
        self.assertEqual(
            apply_response.data['lignes_parfums'][0]['prix_unitaire_snapshot'],
            '10000.00',
        )
        self.assertEqual(
            apply_response.data['lignes_produit_fini_essence'][0]['prix_unitaire_snapshot'],
            '5000.00',
        )
        self.assertEqual(apply_response.data['sous_total'], '130000.00')
        self.assertEqual(apply_response.data['total'], '125000.00')
        self.assertEqual(
            apply_response.data['mode_tarification_vente_gros'],
            'code_promo_prix_reference',
        )
        self.assertIn('paliers de gros ne sont pas cumulés', apply_response.data['message_tarification_vente_gros'])

        checkout_response = self.client.post(
            self.checkout_url,
            {
                'panier_id': self.panier.id,
                'livraison_nom_complet': 'Client Test',
                'livraison_telephone': self.client_user.telephone,
            },
            format='json',
        )

        self.assertEqual(checkout_response.status_code, 201, checkout_response.data)
        self.assertEqual(
            checkout_response.data['lignes_parfums'][0]['prix_unitaire_snapshot'],
            '10000.00',
        )
        self.assertEqual(
            checkout_response.data['lignes_produit_fini_essence'][0]['prix_unitaire_snapshot'],
            '5000.00',
        )

    def test_retrait_code_promo_retablit_les_paliers_gros(self):
        PalierPrixGros.objects.create(
            content_type=ContentType.objects.get_for_model(Parfum),
            object_id=self.parfum.id,
            quantite_min=10,
            prix_unitaire=Decimal('8000.00'),
        )
        promo_response = self.creer_code(
            code='GROS-RETOUR-PALIER',
            montant_global='1000.00',
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)
        self.client.force_authenticate(self.client_user)
        self.client.post(
            self.apply_url,
            {'code_promo': promo_response.data['code'], 'panier_id': self.panier.id},
            format='json',
        )

        remove_response = self.client.post(
            reverse('panier-retirer-promo'),
            {'panier_id': self.panier.id},
            format='json',
        )

        self.assertEqual(remove_response.status_code, 200, remove_response.data)
        self.assertEqual(
            remove_response.data['lignes_parfums'][0]['prix_unitaire_snapshot'],
            '8000.00',
        )
        self.assertEqual(remove_response.data['total'], '96000.00')
        self.assertIsNone(remove_response.data['mode_tarification_vente_gros'])

    def test_code_est_refuse_si_une_famille_sort_de_sa_plage(self):
        promo_response = self.creer_code(code='GROS-PLAGE-001')
        self.assertEqual(promo_response.status_code, 201, promo_response.data)

        self.parfum_line.quantite = 9
        self.parfum_line.save()
        self.panier.code_promo_applique = promo_response.data['code']
        self.panier.save(update_fields=['code_promo_applique'])
        self.panier.recalculer_total()
        self.panier.refresh_from_db()

        self.assertEqual(self.panier.code_promo_applique, '')
        self.assertEqual(self.panier.remise_montant, Decimal('0.00'))

    def test_code_refuse_un_panier_non_gros_ou_client_different(self):
        promo_response = self.creer_code(code='GROS-CLIENT-001')
        self.assertEqual(promo_response.status_code, 201, promo_response.data)

        self.client.force_authenticate(self.other_user)
        response = self.client.post(
            self.apply_url,
            {'code_promo': promo_response.data['code']},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('code_promo', response.data)

    def test_remise_par_famille_et_volume_essence_en_litres(self):
        PalierPrixGros.objects.create(
            content_type=ContentType.objects.get_for_model(FormatGrosEssence),
            object_id=self.format_gros.id,
            quantite_min=2,
            prix_unitaire=Decimal('70000.00'),
        )
        PanierLigneFormatGrosEssence.objects.create(
            panier=self.panier,
            format_gros=self.format_gros,
            quantite=3,
            prix_unitaire_snapshot=Decimal('80000.00'),
            sous_total=Decimal('240000.00'),
        )
        response = self.creer_code(
            code='GROS-FAMILLES-001',
            mode_remise='familles',
            montant_global='0',
            montant_parfums='2000.00',
            montant_essences='10000.00',
            min_essences_litres='20.000',
            max_essences_litres='40.000',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            set(response.data['familles_autorisees']),
            {'parfums', 'essences'},
        )

        self.client.force_authenticate(self.client_user)
        apply_response = self.client.post(
            self.apply_url,
            {'code_promo': response.data['code'], 'panier_id': self.panier.id},
            format='json',
        )

        self.assertEqual(apply_response.status_code, 200, apply_response.data)
        self.assertEqual(apply_response.data['remise_montant'], '12000.00')
        self.assertEqual(
            apply_response.data['lignes_formats_gros_essence'][0]['prix_unitaire_snapshot'],
            '80000.00',
        )

    def test_code_ne_peut_pas_etre_reutilise_apres_commande(self):
        promo_response = self.creer_code(
            code='GROS-UNE-FOIS-001',
            montant_global='1000.00',
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)
        self.client.force_authenticate(self.client_user)
        self.client.post(
            self.apply_url,
            {'code_promo': promo_response.data['code'], 'panier_id': self.panier.id},
            format='json',
        )
        checkout_response = self.client.post(
            self.checkout_url,
            {
                'panier_id': self.panier.id,
                'livraison_nom_complet': 'Client Test',
                'livraison_telephone': self.client_user.telephone,
            },
            format='json',
        )

        self.assertEqual(checkout_response.status_code, 201, checkout_response.data)
        promo = CodePromoVenteGros.objects.get(pk=promo_response.data['id'])
        self.assertEqual(promo.commande_utilisatrice_id, checkout_response.data['id'])
        self.assertEqual(checkout_response.data['remise_code_promo'], '1000.00')

    def test_admin_cree_code_sans_panier_ni_client_pour_achat_invite(self):
        self.client.force_authenticate(self.admin)
        promo_response = self.client.post(
            self.admin_url,
            {
                'code': 'GROS-INVITE-001',
                'mode_remise': 'globale',
                'montant_global': '4000.00',
                'min_parfums': 10,
                'max_parfums': 15,
            },
            format='json',
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)
        self.assertIsNone(promo_response.data['client_id'])
        self.assertEqual(promo_response.data['familles_autorisees'], ['parfums'])

        panier_invite = Panier.objects.create(statut='actif')
        PanierLigneParfum.objects.create(
            panier=panier_invite,
            parfum=self.parfum,
            quantite=12,
            vente_gros=True,
            prix_unitaire_snapshot=Decimal('10000.00'),
            sous_total=Decimal('120000.00'),
        )

        self.client.force_authenticate(user=None)
        apply_response = self.client.post(
            self.apply_url,
            {'code_promo': 'GROS-INVITE-001', 'panier_id': panier_invite.id},
            format='json',
        )
        self.assertEqual(apply_response.status_code, 200, apply_response.data)
        self.assertEqual(apply_response.data['remise_montant'], '4000.00')
        self.assertEqual(apply_response.data['total'], '116000.00')

        checkout_response = self.client.post(
            self.checkout_url,
            {
                'panier_id': panier_invite.id,
                'livraison_nom_complet': 'Client Invité',
                'livraison_telephone': '+2250700000099',
            },
            format='json',
        )
        self.assertEqual(checkout_response.status_code, 201, checkout_response.data)
        self.assertIsNone(checkout_response.data['client'])
        self.assertEqual(checkout_response.data['remise_code_promo'], '4000.00')

        # Un deuxième panier invité ne doit plus pouvoir réutiliser le code à usage unique
        panier_invite_2 = Panier.objects.create(statut='actif')
        PanierLigneParfum.objects.create(
            panier=panier_invite_2,
            parfum=self.parfum,
            quantite=12,
            vente_gros=True,
            prix_unitaire_snapshot=Decimal('10000.00'),
            sous_total=Decimal('120000.00'),
        )
        reuse_response = self.client.post(
            self.apply_url,
            {'code_promo': 'GROS-INVITE-001', 'panier_id': panier_invite_2.id},
            format='json',
        )
        self.assertEqual(reuse_response.status_code, 400)

    def test_code_sans_client_reste_utilisable_par_client_connecte(self):
        self.client.force_authenticate(self.admin)
        promo_response = self.client.post(
            self.admin_url,
            {
                'code': 'GROS-LIBRE-AUTH',
                'mode_remise': 'globale',
                'montant_global': '3000.00',
                'familles_autorisees': ['parfums'],
                'min_parfums': 10,
                'max_parfums': 15,
            },
            format='json',
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)

        self.client.force_authenticate(self.client_user)
        apply_response = self.client.post(
            self.apply_url,
            {'code_promo': 'GROS-LIBRE-AUTH', 'panier_id': self.panier.id},
            format='json',
        )
        self.assertEqual(apply_response.status_code, 200, apply_response.data)

        checkout_response = self.client.post(
            self.checkout_url,
            {
                'panier_id': self.panier.id,
                'livraison_nom_complet': 'Client Connecté',
                'livraison_telephone': self.client_user.telephone,
            },
            format='json',
        )
        self.assertEqual(checkout_response.status_code, 201, checkout_response.data)
        self.assertEqual(checkout_response.data['remise_code_promo'], '3000.00')

    def test_admin_cree_code_avec_client_id_sans_panier_id(self):
        self.client.force_authenticate(self.admin)
        promo_response = self.client.post(
            self.admin_url,
            {
                'code': 'GROS-NOMINATIF-001',
                'client_id': self.client_user.client.id,
                'mode_remise': 'globale',
                'montant_global': '2500.00',
                'min_parfums': 10,
                'max_parfums': 15,
            },
            format='json',
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)
        self.assertEqual(promo_response.data['client_id'], self.client_user.client.id)

        # Un utilisateur non connecté ne peut pas utiliser un code nominatif
        panier_invite = Panier.objects.create(statut='actif')
        PanierLigneParfum.objects.create(
            panier=panier_invite,
            parfum=self.parfum,
            quantite=12,
            vente_gros=True,
            prix_unitaire_snapshot=Decimal('10000.00'),
            sous_total=Decimal('120000.00'),
        )
        self.client.force_authenticate(user=None)
        guest_response = self.client.post(
            self.apply_url,
            {'code_promo': 'GROS-NOMINATIF-001', 'panier_id': panier_invite.id},
            format='json',
        )
        self.assertEqual(guest_response.status_code, 400)

        # Le client ciblé peut l'utiliser
        self.client.force_authenticate(self.client_user)
        ok_response = self.client.post(
            self.apply_url,
            {'code_promo': 'GROS-NOMINATIF-001', 'panier_id': self.panier.id},
            format='json',
        )
        self.assertEqual(ok_response.status_code, 200, ok_response.data)

    def test_admin_cree_code_avec_panier_anonyme_sans_client(self):
        panier_invite = Panier.objects.create(statut='actif')
        PanierLigneParfum.objects.create(
            panier=panier_invite,
            parfum=self.parfum,
            quantite=12,
            vente_gros=True,
            prix_unitaire_snapshot=Decimal('10000.00'),
            sous_total=Decimal('120000.00'),
        )
        self.client.force_authenticate(self.admin)
        promo_response = self.client.post(
            self.admin_url,
            {
                'code': 'GROS-PANIER-ANON',
                'panier_id': panier_invite.id,
                'mode_remise': 'globale',
                'montant_global': '2000.00',
                'min_parfums': 10,
                'max_parfums': 15,
            },
            format='json',
        )
        self.assertEqual(promo_response.status_code, 201, promo_response.data)
        self.assertIsNone(promo_response.data['client_id'])
        self.assertEqual(promo_response.data['familles_autorisees'], ['parfums'])

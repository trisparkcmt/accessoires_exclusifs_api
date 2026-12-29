from django.db import models, transaction
from django.core.validators import MinValueValidator
from django.utils import timezone
from decimal import Decimal
from django.core.exceptions import ValidationError
import random
import string



# ============================================================
# PANIER
# ============================================================
class Panier(models.Model):
    STATUT_CHOICES = [
        ('actif', 'Actif'),
        
        ('converti', 'Converti'),
    ]
    

    client = models.ForeignKey('utilisateur.Client', on_delete=models.CASCADE, null=True, blank=True, related_name='paniers')
    code_promo_applique = models.CharField(max_length=50, blank=True)
    prestataire = models.ForeignKey('utilisateur.Prestataire', on_delete=models.SET_NULL, null=True, blank=True, related_name='paniers')
    remise_montant = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    remise_pourcentage = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    frais_livraison = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='actif')
    date_creation = models.DateTimeField(auto_now_add=True)
    date_modification = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'panier'
        verbose_name = 'Panier'
        verbose_name_plural = 'Paniers'
    
    def __str__(self):
        if self.client:
            return f"Panier de {self.client.user.email}"
        return f"Panier #{self.id}"

    def _recalculer_prix_lignes_vente_gros(self, utiliser_prix_reference=False):
        from catalogue.models import prix_unitaire_avec_palier_gros

        for ligne in self.lignes_parfums.filter(vente_gros=True).select_related('parfum'):
            if not ligne.parfum_id:
                continue
            prix = (
                ligne.parfum.prix_actuel
                if utiliser_prix_reference
                else prix_unitaire_avec_palier_gros(
                    ligne.parfum, ligne.quantite, ligne.parfum.prix_actuel
                )[0]
            )
            if ligne.prix_unitaire_snapshot != prix:
                ligne.prix_unitaire_snapshot = prix
                ligne.save(update_fields=['prix_unitaire_snapshot', 'sous_total'])

        for ligne in self.lignes_produit_fini_essence.filter(
            vente_gros=True
        ).select_related('produit_fini_essence'):
            if not ligne.produit_fini_essence_id:
                continue
            produit = ligne.produit_fini_essence
            prix = (
                produit.prix_actuel
                if utiliser_prix_reference
                else prix_unitaire_avec_palier_gros(
                    produit, ligne.quantite, produit.prix_actuel
                )[0]
            )
            if ligne.prix_unitaire_snapshot != prix:
                ligne.prix_unitaire_snapshot = prix
                ligne.save(update_fields=['prix_unitaire_snapshot', 'sous_total'])

        for ligne in self.lignes_formats_gros_essence.select_related('format_gros'):
            if not ligne.format_gros_id:
                continue
            format_gros = ligne.format_gros
            prix = (
                format_gros.prix_unitaire
                if utiliser_prix_reference
                else prix_unitaire_avec_palier_gros(
                    format_gros, ligne.quantite, format_gros.prix_unitaire
                )[0]
            )
            if ligne.prix_unitaire_snapshot != prix:
                ligne.prix_unitaire_snapshot = prix
                ligne.save(update_fields=['prix_unitaire_snapshot', 'sous_total'])

    def recalculer_total(self):
        promo_gros = None
        if self.code_promo_applique:
            promo_gros = CodePromoVenteGros.objects.filter(
                code__iexact=self.code_promo_applique,
                est_actif=True,
            ).first()
        promo_gros_valide = bool(
            promo_gros and promo_gros.est_valide_pour_panier(self)
        )
        self._recalculer_prix_lignes_vente_gros(
            utiliser_prix_reference=promo_gros_valide
        )

        total_parfums = sum(ligne.sous_total for ligne in self.lignes_parfums.all())
        total_persos = sum(ligne.sous_total for ligne in self.lignes_parfums_perso.all())
        total_accessoires = sum(ligne.sous_total for ligne in self.lignes_accessoires.all())
        total_produit_fini_essence = sum(ligne.sous_total for ligne in self.lignes_produit_fini_essence.all())
        total_essence_personnalisee = sum(ligne.sous_total for ligne in self.lignes_essence_personnalisee.all())
        total_diffuseurs = sum(ligne.sous_total for ligne in self.lignes_diffuseurs.all())
        total_formats_gros = sum(ligne.sous_total for ligne in self.lignes_formats_gros_essence.all())
        
        self.sous_total = total_parfums + total_persos + total_accessoires + total_produit_fini_essence + total_essence_personnalisee + total_diffuseurs + total_formats_gros
        base_remisable = (
            sum(line.sous_total for line in self.lignes_parfums.filter(vente_gros=False))
            + sum(line.sous_total for line in self.lignes_produit_fini_essence.filter(vente_gros=False))
            + total_persos + total_accessoires + total_essence_personnalisee + total_diffuseurs
        )
        
        # Recalculate discount: verify promo code validity and reapply discount
        self.remise_montant = Decimal('0')
        self.remise_pourcentage = Decimal('0')
        
        if self.code_promo_applique:
            if promo_gros:
                if promo_gros_valide:
                    self.prestataire = None
                    self.remise_pourcentage = Decimal('0')
                    self.remise_montant = promo_gros.calculer_remise_panier(self)
                else:
                    self.code_promo_applique = ''
                    self.prestataire = None
            else:
                self._recalculer_remise_promo_classique(base_remisable)
        elif self.prestataire:
            if self.prestataire.statut == 'actif':
                self.remise_pourcentage = self.prestataire.reduction_client_pourcentage
                self.remise_montant = base_remisable * (self.remise_pourcentage / 100)
            else:
                self.prestataire = None

        self.total = self.sous_total - self.remise_montant + self.frais_livraison
        self.save(update_fields=['sous_total', 'remise_montant', 'remise_pourcentage', 'code_promo_applique', 'prestataire', 'total'])
        return self.total

    def _recalculer_remise_promo_classique(self, base_remisable):
        if self.code_promo_applique:
            # 1. Chercher si c'est un code promo admin actif
            promo_admin = CodePromoAdmin.objects.filter(
                code__iexact=self.code_promo_applique, 
                est_actif=True
            ).first()
            
            # 2. Chercher si c'est un code prestataire actif
            from utilisateur.models import Prestataire
            prestataire = Prestataire.objects.filter(
                code_promo__iexact=self.code_promo_applique,
                statut='actif'
            ).first()
            
            # Vérifier l'usage unique pour le code admin
            usage_unique_ok = True
            if promo_admin and self.client:
                usage_unique_ok = not Commande.objects.filter(
                    client=self.client, 
                    code_promo_utilise__iexact=self.code_promo_applique
                ).exclude(statut='annulée').exists()
            
            if promo_admin and self.client and usage_unique_ok and promo_admin.clients_autorises.filter(pk=self.client.pk).exists():
                self.prestataire = None
                self.remise_pourcentage = promo_admin.reduction_pourcentage
                self.remise_montant = base_remisable * (self.remise_pourcentage / 100)
            elif prestataire:
                self.prestataire = prestataire
                self.remise_pourcentage = prestataire.reduction_client_pourcentage
                self.remise_montant = base_remisable * (self.remise_pourcentage / 100)
            else:
                # Code promo invalide, expiré, déjà utilisé ou non autorisé
                self.code_promo_applique = ""
                self.prestataire = None
class PanierLigneParfum(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_parfums')
    parfum = models.ForeignKey('catalogue.Parfum', on_delete=models.CASCADE)
    
    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    vente_gros = models.BooleanField(default=False)
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    
    class Meta:
        db_table = 'panier_ligne_parfum'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_unitaire_snapshot * self.quantite
        super().save(*args, **kwargs)



class PanierLigneProduitFiniEssence(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_produit_fini_essence')
    produit_fini_essence = models.ForeignKey('catalogue.ProduitFiniEssence', on_delete=models.CASCADE)

    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    vente_gros = models.BooleanField(default=False)
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    
    class Meta:
        db_table = 'panier_ligne_produit_fini_essence'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_unitaire_snapshot * self.quantite
        super().save(*args, **kwargs)


class PanierLigneFormatGrosEssence(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_formats_gros_essence')
    format_gros = models.ForeignKey('catalogue.FormatGrosEssence', on_delete=models.PROTECT, related_name='lignes_panier')
    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    prix_unitaire_snapshot = models.DecimalField(max_digits=12, decimal_places=2)
    sous_total = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        db_table = 'panier_ligne_format_gros_essence'
        constraints = [models.UniqueConstraint(fields=['panier', 'format_gros'], name='uniq_panier_format_gros_essence')]

    def save(self, *args, **kwargs):
        self.sous_total = self.prix_unitaire_snapshot * self.quantite
        super().save(*args, **kwargs)


class PanierLigneParfumPerso(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_parfums_perso')
    parfum_personnalise = models.ForeignKey('laboratoire.ParfumPersonnalise', on_delete=models.CASCADE)
    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    prix_calcule = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    couleur = models.CharField(max_length=50, blank=True, null=True, help_text="Couleur choisie pour le parfum/flacon")
    nom_sur_flacon = models.CharField(max_length=150, blank=True, null=True, help_text="Nom/Texte gravé sur le flacon")
    note_client = models.TextField(blank=True)
    
    class Meta:
        db_table = 'panier_ligne_parfum_perso'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_calcule * self.quantite
        super().save(*args, **kwargs)



class PanierLigneEssencePersonnalisee(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_essence_personnalisee')
    essence_personnalisee = models.ForeignKey('laboratoire.EssencePersonnalisee', on_delete=models.CASCADE)
    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    prix_calcule = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    
    class Meta:
        db_table = 'panier_ligne_essence_personnalisee'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_calcule * self.quantite
        super().save(*args, **kwargs)


class PanierLigneAccessoire(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_accessoires')
    accessoire = models.ForeignKey('catalogue.Accessoire', on_delete=models.CASCADE)
    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    
    class Meta:
        db_table = 'panier_ligne_accessoire'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_unitaire_snapshot * self.quantite
        super().save(*args, **kwargs)


# ============================================================
# COMMANDE
# ==============================    ==============================
class Commande(models.Model):
    STATUT_CHOICES = [
        ('en_attente', 'En attente'),
        ('validé', 'validé'),
        ('livrée', 'Livrée'),
        ('annulée', 'Annulée'),
    ]
    STATUT_LIVRAISON_CHOICES = [
        ('en_attente_affectation', 'En attente affectation'),
        ('assignée', 'Assignée'),
        
        ('livrée', 'Livrée'),
        ('échouée', 'Échouée'),
    ]
    STATUT_PAIEMENT_CHOICES = [
        ('en_attente', 'En attente'),
        ('payé', 'Payé'),
        ('échoué', 'Échoué'),
        
    ]
    COMMISSION_STATUT_CHOICES = [
        ('non_versée', 'Non versée'),
        ('versée', 'Versée'),
        ('annulée', 'Annulée'),
    ]

    
    numero_commande = models.CharField(max_length=50, unique=True)
    client = models.ForeignKey('utilisateur.Client', on_delete=models.SET_NULL, null=True, blank=True, related_name='commandes')
    prestataire = models.ForeignKey('utilisateur.Prestataire', on_delete=models.SET_NULL, null=True, blank=True, related_name='commandes')
    panier = models.ForeignKey('orders.Panier', on_delete=models.SET_NULL, null=True, blank=True, related_name='commande_associee')
    livreur = models.ForeignKey('utilisateur.Livreur', on_delete=models.SET_NULL, null=True, blank=True, related_name='commandes')
    vendeur = models.ForeignKey('utilisateur.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='commandes_pos_vendues', verbose_name='Vendeur / Caissière (POS)')
    statut = models.CharField(max_length=30, choices=STATUT_CHOICES, default='en_attente')
    statut_livraison = models.CharField(max_length=30, choices=STATUT_LIVRAISON_CHOICES, null=True, blank=True)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    remise_code_promo = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    code_promo_utilise = models.CharField(max_length=50, blank=True)
    frais_livraison = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    total_ttc = models.DecimalField(max_digits=10, decimal_places=2)
    commission_montant = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    commission_statut = models.CharField(max_length=20, choices=COMMISSION_STATUT_CHOICES, default='non_versée')
    
    livraison_nom_complet = models.CharField(max_length=200, blank=True, default='')
    livraison_quartier = models.CharField(max_length=200, blank=True)
    livraison_ville = models.CharField(max_length=100, blank=True)
    livraison_telephone = models.CharField(max_length=20, blank=True, default='')
    
   
    statut_paiement = models.CharField(max_length=20, choices=STATUT_PAIEMENT_CHOICES, default='en_attente')

    date_livraison_estimee = models.DateField(null=True, blank=True)
    date_livraison_reelle = models.DateTimeField(null=True, blank=True)
    
    note_client = models.TextField(blank=True)
    note_interne = models.TextField(blank=True)
    motif_echec_livraison = models.TextField(blank=True, null=True)
    
    date_creation = models.DateTimeField(auto_now_add=True)
    date_modification = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'commande'
        verbose_name = 'Commande'
        verbose_name_plural = 'Commandes'
    
    def __str__(self):
        email = self.client.user.email if self.client else "Invité"
        return f"{self.numero_commande} - {email} - {self.statut}"

    def clean(self):
        super().clean()
        if self.pk:
            try:
                original = Commande.objects.get(pk=self.pk)
            except Commande.DoesNotExist:
                return

            # 1. Commande annulée -> Figée
            if original.statut == 'annulée':
                if (
                    self.statut != 'annulée' or
                    self.statut_livraison != original.statut_livraison or
                    self.statut_paiement != original.statut_paiement or
                    self.commission_statut != original.commission_statut
                ):
                    raise ValidationError("Cette commande est annulée. Aucune modification de statut n'est possible sur une commande annulée.")

            # 2. Impossible de retourner au statut 'en_attente'
            if original.statut != 'en_attente' and self.statut == 'en_attente':
                raise ValidationError("Dès qu'une commande quitte le statut 'en attente', elle ne peut plus y revenir.")

            # 3. Modification de livraison/paiement/commission exige que statut soit 'validé' ou 'livrée'
            secondaires_modifies = (
                self.statut_livraison != original.statut_livraison or
                self.statut_paiement != original.statut_paiement or
                self.commission_statut != original.commission_statut
            )
            if secondaires_modifies and self.statut not in ('validé', 'livrée'):
                if original.statut == 'en_attente':
                    raise ValidationError("Veuillez d'abord mettre la commande au statut 'validé' avant toute autre opération.")
                else:
                    raise ValidationError("Les statuts de livraison, paiement et commission ne peuvent être modifiés que lorsque la commande est au statut 'validé'.")

            # 4. Annulation d'une commande payée interdite
            if original.statut_paiement == 'payé' and self.statut == 'annulée':
                raise ValidationError("Une commande déjà payée ne peut pas être annulée.")

    def recalculer_commande(self):
        total_parfums = sum(ligne.sous_total for ligne in self.lignes_parfums.all())
        total_persos = sum(ligne.sous_total for ligne in self.lignes_parfums_perso.all())
        total_accessoires = sum(ligne.sous_total for ligne in self.lignes_accessoires.all())
        total_produits_finis = sum(ligne.sous_total for ligne in self.lignes_produit_fini_essence.all())
        total_essences_perso = sum(ligne.sous_total for ligne in self.lignes_essence_personnalisee.all())
        total_diffuseurs = sum(ligne.sous_total for ligne in self.lignes_diffuseurs.all())
        total_formats_gros = sum(ligne.sous_total for ligne in self.lignes_formats_gros_essence.all())
        
        self.sous_total = total_parfums + total_persos + total_accessoires + total_produits_finis + total_essences_perso + total_diffuseurs + total_formats_gros
        base_remisable = (
            sum(line.sous_total for line in self.lignes_parfums.filter(vente_gros=False))
            + sum(line.sous_total for line in self.lignes_produit_fini_essence.filter(vente_gros=False))
            + total_persos + total_accessoires + total_essences_perso + total_diffuseurs
        )

        
        if self.prestataire:
            self.remise_code_promo = base_remisable * (self.prestataire.reduction_client_pourcentage / 100)
            montant_apres_remise = self.sous_total - self.remise_code_promo
            self.commission_montant = montant_apres_remise * (self.prestataire.taux_commission / 100)
        elif self.code_promo_utilise:
            promo_gros = CodePromoVenteGros.objects.filter(
                code__iexact=self.code_promo_utilise
            ).first()
            if promo_gros:
                self.remise_code_promo = (
                    promo_gros.calculer_remise_commande(self)
                    if promo_gros.est_valide_pour_commande(self)
                    else Decimal('0')
                )
                self.commission_montant = Decimal('0')
                self.total_ttc = (
                    self.sous_total - self.remise_code_promo + self.frais_livraison
                )
                return

            # Chercher si c'est un code promo admin
            promo_admin = CodePromoAdmin.objects.filter(code__iexact=self.code_promo_utilise, est_actif=True).first()
            
            # Vérifier l'usage unique pour le code admin (en excluant cette commande elle-même)
            usage_unique_ok = True
            if promo_admin and self.client:
                usage_unique_ok = not Commande.objects.filter(
                    client=self.client, 
                    code_promo_utilise__iexact=self.code_promo_utilise
                ).exclude(pk=self.pk).exclude(statut='annulée').exists()
                
            if promo_admin and self.client and usage_unique_ok and promo_admin.clients_autorises.filter(pk=self.client.pk).exists():
                self.remise_code_promo = base_remisable * (promo_admin.reduction_pourcentage / 100)
            else:
                self.remise_code_promo = Decimal('0')
            self.commission_montant = Decimal('0')
        else:
            self.remise_code_promo = Decimal('0')
            self.commission_montant = Decimal('0')
            
        self.total_ttc = self.sous_total - self.remise_code_promo + self.frais_livraison

    def liberer_stocks(self):
        # Pour les matières premières (ingrédients et essences), la règle métier stipule qu'une fois
        # mélangés, ils ne peuvent plus être séparés. On n'effectue donc aucun retour en stock pour eux.
        # Seuls les produits finis standards (Parfums, Accessoires, Produits Finis Essences) sont réintégrés.
        from django.db.models import F
        from catalogue.models import Parfum as ParfumModel, Accessoire as AccessoireModel

        # 1. Parfums standard — mise à jour atomique via F() pour éviter les race conditions
        for ligne in self.lignes_parfums.all():
            if ligne.mouvement_stock_genere:
                if ligne.parfum:
                    ParfumModel.objects.filter(pk=ligne.parfum_id).update(
                        stock_quantite=F('stock_quantite') + ligne.quantite
                    )
                ligne.mouvement_stock_genere = False
                ligne.save(update_fields=['mouvement_stock_genere'])

        # 2. Accessoires standard — mise à jour atomique via F()
        for ligne in self.lignes_accessoires.all():
            if ligne.mouvement_stock_genere:
                if ligne.accessoire:
                    AccessoireModel.objects.filter(pk=ligne.accessoire_id).update(
                        stock_quantite=F('stock_quantite') + ligne.quantite
                    )
                ligne.mouvement_stock_genere = False
                ligne.save(update_fields=['mouvement_stock_genere'])

        # 3. Produits finis essence standard
        for ligne in self.lignes_produit_fini_essence.all():
            if ligne.mouvement_stock_genere:
                if ligne.produit_fini_essence:
                    prod = ligne.produit_fini_essence
                    quantite_ml = Decimal(str(ligne.quantite)) * Decimal(str(prod.taille_ml))
                    prod.essence.restituer_lots(quantite_ml)
                    # Supprimer les consommations associées
                    ligne.lot_consommations.all().delete()
                ligne.mouvement_stock_genere = False
                ligne.save(update_fields=['mouvement_stock_genere'])

        # 4. Diffuseurs standard — mise à jour atomique via F()
        for ligne in self.lignes_diffuseurs.all():
            if ligne.mouvement_stock_genere:
                if ligne.diffuseur:
                    from catalogue.models import DiffuseurParfum
                    DiffuseurParfum.objects.filter(pk=ligne.diffuseur_id).update(
                        stock_quantite=F('stock_quantite') + ligne.quantite
                    )
                ligne.mouvement_stock_genere = False
                ligne.save(update_fields=['mouvement_stock_genere'])

        for ligne in self.lignes_formats_gros_essence.all():
            if ligne.mouvement_stock_genere and ligne.format_gros:
                ligne.format_gros.essence.restituer_lots(
                    Decimal(str(ligne.quantite)) * Decimal(str(ligne.volume_ml_snapshot))
                )
                ligne.mouvement_stock_genere = False
                ligne.save(update_fields=['mouvement_stock_genere'])

    def appliquer_stocks(self):
        from django.db.models import F
        from catalogue.models import Parfum as ParfumModel, Accessoire as AccessoireModel

        if self.statut == 'annulée':
            return

        # 1. Produits personnalisés : décrémentation lors du passage à "validé"
        if self.statut == 'validé':
            # Parfums personnalisés — select_for_update sur flacon et ingrédients pour éviter oversell
            for ligne in self.lignes_parfums_perso.all():
                if not ligne.proportions_mises_a_jour:
                    cost_total = Decimal('0')
                    # Flacon — verrouillage pour mise à jour atomique
                    if ligne.parfum_personnalise.flacon:
                        from catalogue.models import Flacon
                        flacon = Flacon.objects.select_for_update().get(pk=ligne.parfum_personnalise.flacon_id)
                        Flacon.objects.filter(pk=flacon.pk).update(
                            stock_quantite=F('stock_quantite') - ligne.quantite
                        )
                        cost_total += Decimal(str(ligne.quantite)) * (flacon.prix_achat or Decimal('0'))
                    # Essences (les lots sont déjà protégés par select_for_update dans prelever_lots)
                    p_perso = ligne.parfum_personnalise
                    total_prix_p_perso = p_perso.prix_total if p_perso.prix_total else Decimal('1')
                    for l_perf in p_perso.lignes.all():
                        if l_perf.essence:
                            lot = l_perf.essence
                            quantite_prelevee_ml = Decimal(str(ligne.quantite)) * l_perf.quantite_ml
                            from catalogue.models import LotEssence
                            LotEssence.objects.filter(pk=lot.pk).update(
                                stock_ml=F('stock_ml') - quantite_prelevee_ml
                            )
                            # Calcul de la part de vente et création de la consommation
                            ratio_vente = l_perf.prix_ligne / total_prix_p_perso
                            vente_attribuee = ratio_vente * ligne.sous_total
                            from catalogue.models import LotEssenceConsommation
                            LotEssenceConsommation.objects.create(
                                lot_essence=lot,
                                ligne_parfum_perso=ligne,
                                quantite_ml=quantite_prelevee_ml,
                                prix_vente_attribue=vente_attribuee
                            )
                            lot.refresh_from_db(fields=['prix_achat_par_ml'])
                            cost_total += quantite_prelevee_ml * (lot.prix_achat_par_ml or Decimal('0'))
                        elif l_perf.essence_personnalisee:
                            essence_perso = l_perf.essence_personnalisee
                            for l_ess in essence_perso.lignes.all():
                                from catalogue.models import Ingredient
                                ing_pk = l_ess.ingredient_id
                                quantite_prelevee_ml = Decimal(str(ligne.quantite)) * l_perf.quantite_ml * l_ess.quantite_ml
                                # Mise à jour atomique via F() pour éviter les race conditions sur les ingrédients
                                Ingredient.objects.filter(pk=ing_pk).update(
                                    stock_ml=F('stock_ml') - quantite_prelevee_ml
                                )
                                ing = l_ess.ingredient
                                cost_total += quantite_prelevee_ml * (ing.prix_achat_par_ml or Decimal('0'))

                    ligne.prix_achat_total_snapshot = cost_total
                    ligne.proportions_mises_a_jour = True
                    ligne.save(update_fields=['proportions_mises_a_jour', 'prix_achat_total_snapshot'])

            # Essences personnalisées — F() sur ingrédients
            for ligne in self.lignes_essence_personnalisee.all():
                if not ligne.proportions_mises_a_jour:
                    cost_total = Decimal('0')
                    essence_perso = ligne.essence_personnalise
                    if essence_perso:
                        for l_ess in essence_perso.lignes.all():
                            from catalogue.models import Ingredient
                            ing_pk = l_ess.ingredient_id
                            quantite_prelevee_ml = Decimal(str(ligne.quantite)) * l_ess.quantite_ml
                            Ingredient.objects.filter(pk=ing_pk).update(
                                stock_ml=F('stock_ml') - quantite_prelevee_ml
                            )
                            ing = l_ess.ingredient
                            cost_total += quantite_prelevee_ml * (ing.prix_achat_par_ml or Decimal('0'))

                    ligne.prix_achat_total_snapshot = cost_total
                    ligne.proportions_mises_a_jour = True
                    ligne.save(update_fields=['proportions_mises_a_jour', 'prix_achat_total_snapshot'])

        # 2. Produits standards : décrémentation lors du paiement — F() atomique pour éviter oversell
        if self.statut_paiement == 'payé':
            # Parfums standard
            for ligne in self.lignes_parfums.all():
                if not ligne.mouvement_stock_genere:
                    if ligne.parfum:
                        parfum = ParfumModel.objects.select_for_update().get(pk=ligne.parfum_id)
                        ParfumModel.objects.filter(pk=parfum.pk).update(
                            stock_quantite=F('stock_quantite') - ligne.quantite
                        )
                        ligne.prix_achat_total_snapshot = Decimal(str(ligne.quantite)) * (parfum.prix_achat or Decimal('0'))
                    ligne.mouvement_stock_genere = True
                    ligne.save(update_fields=['mouvement_stock_genere', 'prix_achat_total_snapshot'])

            # Accessoires standard
            for ligne in self.lignes_accessoires.all():
                if not ligne.mouvement_stock_genere:
                    if ligne.accessoire:
                        accessoire = AccessoireModel.objects.select_for_update().get(pk=ligne.accessoire_id)
                        AccessoireModel.objects.filter(pk=accessoire.pk).update(
                            stock_quantite=F('stock_quantite') - ligne.quantite
                        )
                        ligne.prix_achat_total_snapshot = Decimal(str(ligne.quantite)) * (accessoire.prix_achat or Decimal('0'))
                    ligne.mouvement_stock_genere = True
                    ligne.save(update_fields=['mouvement_stock_genere', 'prix_achat_total_snapshot'])

            # Produits finis essence standard (lots déjà protégés par select_for_update dans prelever_lots)
            for ligne in self.lignes_produit_fini_essence.all():
                if not ligne.mouvement_stock_genere:
                    if ligne.produit_fini_essence:
                        prod = ligne.produit_fini_essence
                        quantite_ml = Decimal(str(ligne.quantite)) * Decimal(str(prod.taille_ml))
                        prelevements = prod.essence.prelever_lots(quantite_ml)

                        cost_total = Decimal('0')
                        for lot, prelevement_ml in prelevements:
                            vente_attribuee = (prelevement_ml / quantite_ml) * ligne.sous_total
                            from catalogue.models import LotEssenceConsommation
                            LotEssenceConsommation.objects.create(
                                lot_essence=lot,
                                ligne_produit_fini_essence=ligne,
                                quantite_ml=prelevement_ml,
                                prix_vente_attribue=vente_attribuee
                            )
                            cost_total += prelevement_ml * (lot.prix_achat_par_ml or Decimal('0'))

                        ligne.prix_achat_total_snapshot = cost_total
                    ligne.mouvement_stock_genere = True
                    ligne.save(update_fields=['mouvement_stock_genere', 'prix_achat_total_snapshot'])

            # Diffuseurs standard
            for ligne in self.lignes_diffuseurs.all():
                if not ligne.mouvement_stock_genere:
                    if ligne.diffuseur:
                        from catalogue.models import DiffuseurParfum
                        diffuseur = DiffuseurParfum.objects.select_for_update().get(pk=ligne.diffuseur_id)
                        DiffuseurParfum.objects.filter(pk=diffuseur.pk).update(
                            stock_quantite=F('stock_quantite') - ligne.quantite
                        )
                        ligne.prix_achat_total_snapshot = Decimal(str(ligne.quantite)) * (diffuseur.prix_achat or Decimal('0'))
                    ligne.mouvement_stock_genere = True
                    ligne.save(update_fields=['mouvement_stock_genere', 'prix_achat_total_snapshot'])

            for ligne in self.lignes_formats_gros_essence.all():
                if not ligne.mouvement_stock_genere and ligne.format_gros:
                    quantite_ml = Decimal(str(ligne.quantite)) * Decimal(str(ligne.volume_ml_snapshot))
                    prelevements = ligne.format_gros.essence.prelever_lots(quantite_ml)
                    ligne.prix_achat_total_snapshot = sum(
                        qte_ml * (lot.prix_achat_par_ml or Decimal('0')) for lot, qte_ml in prelevements
                    )
                    ligne.mouvement_stock_genere = True
                    ligne.save(update_fields=['mouvement_stock_genere', 'prix_achat_total_snapshot'])

    def traiter_commissions(self, original):
        from utilisateur.models import CommissionLog, Notification, Prestataire

        # Données de l'ancien état
        prev_commission_montant = original.commission_montant if original else Decimal('0')

        is_paid = self.statut_paiement == 'payé' and self.statut != 'annulée'

        if is_paid:
            if self.prestataire:
                if self.commission_statut == 'non_versée':
                    # select_for_update pour éviter les race conditions sur le solde_commission
                    with transaction.atomic():
                        prest = Prestataire.objects.select_for_update().get(pk=self.prestataire_id)
                        prest.solde_commission += self.commission_montant
                        prest.save(update_fields=['solde_commission'])

                    CommissionLog.objects.create(
                        prestataire=self.prestataire,
                        type_operation='vente',
                        montant=self.commission_montant,
                        reference_commande=self.numero_commande,
                        description=f"Commission sur vente pour la commande {self.numero_commande}"
                    )

                    self.commission_statut = 'versée'
                    Commande.objects.filter(pk=self.pk).update(commission_statut='versée')

                    # Notification prestataire
                    code_msg = (
                        f" grâce à votre code promo {self.code_promo_utilise}"
                        if self.code_promo_utilise
                        else ""
                    )
                    Notification.objects.create(
                        recipient=self.prestataire.user,
                        type='commission',
                        title="Commission reçue !",
                        message=(
                            f"Vous avez reçu {self.commission_montant} FCFA de commission"
                            f"{code_msg} pour la commande {self.numero_commande}."
                        ),
                        url=f'/api/v1/orders/commandes/{self.numero_commande}/',
                        metadata={
                            'commande_id': self.pk,
                            'numero_commande': self.numero_commande,
                            'commission_montant': str(self.commission_montant),
                            'code_promo': self.code_promo_utilise or '',
                        },
                    )
                elif self.commission_statut == 'versée' and self.commission_montant != prev_commission_montant:
                    # Ajustement si modification de la commande
                    diff = self.commission_montant - prev_commission_montant
                    with transaction.atomic():
                        prest = Prestataire.objects.select_for_update().get(pk=self.prestataire_id)
                        prest.solde_commission += diff
                        prest.save(update_fields=['solde_commission'])

                    CommissionLog.objects.create(
                        prestataire=self.prestataire,
                        type_operation='bonus',
                        montant=diff,
                        reference_commande=self.numero_commande,
                        description=f"Ajustement de commission pour la commande {self.numero_commande}"
                    )
            else:
                # Si le prestataire a été retiré après versement
                if self.commission_statut == 'versée' and original and original.prestataire:
                    with transaction.atomic():
                        prest_orig = Prestataire.objects.select_for_update().get(pk=original.prestataire_id)
                        prest_orig.solde_commission -= prev_commission_montant
                        prest_orig.save(update_fields=['solde_commission'])

                    CommissionLog.objects.create(
                        prestataire=original.prestataire,
                        type_operation='bonus',
                        montant=-prev_commission_montant,
                        reference_commande=self.numero_commande,
                        description=f"Annulation de commission suite au retrait du code promo de la commande {self.numero_commande}"
                    )
                    self.commission_statut = 'annulée'
                    Commande.objects.filter(pk=self.pk).update(commission_statut='annulée')

                    # Notification prestataire pour annulation/retrait
                    Notification.objects.create(
                        recipient=original.prestataire.user,
                        type='commission',
                        title="Commission retirée",
                        message=f"La commission de {prev_commission_montant} FCFA pour la commande {self.numero_commande} a été retirée suite à la modification du code promo."
                    )
        else:
            # Commande non payée ou annulée
            if self.commission_statut == 'versée':
                prestataire_obj = self.prestataire or (original.prestataire if original else None)
                if prestataire_obj:
                    with transaction.atomic():
                        prest_obj = Prestataire.objects.select_for_update().get(pk=prestataire_obj.pk)
                        prest_obj.solde_commission -= prev_commission_montant
                        prest_obj.save(update_fields=['solde_commission'])

                    CommissionLog.objects.create(
                        prestataire=prestataire_obj,
                        type_operation='bonus',
                        montant=-prev_commission_montant,
                        reference_commande=self.numero_commande,
                        description=f"Annulation de commission suite à l'annulation de la commande {self.numero_commande}"
                    )

                    # Notification prestataire pour annulation
                    Notification.objects.create(
                        recipient=prestataire_obj.user,
                        type='commission',
                        title="Commission annulée",
                        message=f"La commission de {prev_commission_montant} FCFA pour la commande {self.numero_commande} a été retirée suite à l'annulation de la commande."
                    )
                self.commission_statut = 'annulée'
                Commande.objects.filter(pk=self.pk).update(commission_statut='annulée')
            elif self.statut == 'annulée' and self.commission_statut == 'non_versée':
                self.commission_statut = 'annulée'
                Commande.objects.filter(pk=self.pk).update(commission_statut='annulée')

    def traiter_livreur_notification(self, original):
        from utilisateur.models import Notification

        old_livreur = original.livreur if original else None
        old_statut = original.statut if original else None

        if self.livreur and self.livreur != old_livreur:
            Notification.objects.create(
                recipient=self.livreur.user,
                type='livreur_commande_assignee',
                title="Nouvelle commande assignée",
                message=(
                    f"La commande {self.numero_commande} vous a été assignée.\n\n"
                    f"Client : {self.livraison_nom_complet}\n"
                    f"Adresse : {self.livraison_quartier}, {self.livraison_ville}\n"
                    f"Téléphone : {self.livraison_telephone}\n"
                    f"Total : {self.total_ttc} FCFA"
                ),
                url=f'/api/v1/orders/commandes/{self.numero_commande}/',
                metadata={
                    'commande_id': self.pk,
                    'numero_commande': self.numero_commande,
                    'livreur_id': self.livreur.pk,
                    'montant': str(self.total_ttc),
                },
            )

            from orders.models import AffectationLivraison
            AffectationLivraison.objects.get_or_create(
                commande=self,
                livreur=self.livreur,
                defaults={'statut': 'assignée'},
            )

            if not self.statut_livraison or self.statut_livraison == 'en_attente_affectation':
                self.statut_livraison = 'assignée'
                Commande.objects.filter(pk=self.pk).update(statut_livraison='assignée')

        livreur_annulation = self.livreur or old_livreur
        if (
            self.statut == 'annulée'
            and old_statut != 'annulée'
            and livreur_annulation
        ):
            Notification.objects.create(
                recipient=livreur_annulation.user,
                type='livreur_commande_annulee',
                title="Commande annulée",
                message=(
                    f"La commande {self.numero_commande} qui vous était assignée a été annulée.\n\n"
                    f"Client : {self.livraison_nom_complet}"
                ),
                url=f'/api/v1/orders/commandes/{self.numero_commande}/',
                metadata={
                    'commande_id': self.pk,
                    'numero_commande': self.numero_commande,
                    'livreur_id': livreur_annulation.pk,
                },
            )

    def traiter_notification_parfum_perso(self, original):
        """Notifie le laboratoire quand une commande avec parfum personnalisé est validée."""
        from django.contrib.auth import get_user_model
        from utilisateur.models import Notification

        old_statut = original.statut if original else None
        if self.statut != 'validé' or old_statut == 'validé':
            return

        has_parfum_perso = (
            self.lignes_parfums_perso.exists()
            or self.lignes_essence_personnalisee.exists()
        )
        if not has_parfum_perso:
            return

        User = get_user_model()
        admin_users = User.objects.filter(is_staff=True, is_active=True)
        client_email = self.client.user.email if self.client else 'Invité'

        for admin in admin_users:
            Notification.objects.create(
                recipient=admin,
                type='commande_parfum_perso',
                title="Commande parfum personnalisé à traiter",
                message=(
                    f"La commande {self.numero_commande} contient un parfum personnalisé "
                    f"et vient d'être validée.\n\n"
                    f"Client : {client_email}\n"
                    f"Montant : {self.total_ttc} FCFA\n"
                    f"À traiter par le laboratoire."
                ),
                url=f'/api/v1/orders/commandes/{self.numero_commande}/',
                metadata={
                    'commande_id': self.pk,
                    'numero_commande': self.numero_commande,
                    'client_email': client_email,
                },
            )

    def traiter_ventes_boutiques(self, original):
        from utilisateur.models import Notification, Boutique
        from collections import defaultdict

        is_paid = self.statut_paiement == 'payé' and self.statut != 'annulée'
        is_cancelled = self.statut == 'annulée'

        if is_paid:
            ventes_par_boutique = defaultdict(Decimal)

            for ligne in self.lignes_parfums.all():
                if ligne.parfum and ligne.parfum.boutique_id:
                    ventes_par_boutique[ligne.parfum.boutique_id] += ligne.sous_total

            for ligne in self.lignes_accessoires.all():
                if ligne.accessoire and ligne.accessoire.boutique_id:
                    ventes_par_boutique[ligne.accessoire.boutique_id] += ligne.sous_total

            for boutique_id, montant_brut in ventes_par_boutique.items():
                # select_for_update pour éviter les race conditions sur le solde de la boutique
                with transaction.atomic():
                    boutique = Boutique.objects.select_for_update().get(pk=boutique_id)
                    taux = boutique.taux_commission or Decimal('0')
                    commission_admin = (montant_brut * (taux / Decimal('100'))).quantize(Decimal('0.01'))
                    net_boutique = montant_brut - commission_admin

                    vente, created = VenteBoutique.objects.get_or_create(
                        commande=self,
                        boutique=boutique,
                        defaults={
                            'montant_brut': montant_brut,
                            'taux_commission_applique': taux,
                            'montant_commission_admin': commission_admin,
                            'montant_net_boutique': net_boutique,
                            'statut': 'valide',
                        }
                    )

                    if created:
                        boutique.solde_disponible += net_boutique
                        boutique.save(update_fields=['solde_disponible'])

                        Notification.objects.create(
                            recipient=boutique.user,
                            type='vente_boutique',
                            title="Nouvelle vente enregistrée !",
                            message=(
                                f"Vos produits ont fait l'objet d'une commande ({self.numero_commande}). "
                                f"Gain net crédité : {net_boutique} FCFA."
                            ),
                            url=f'/api/v1/orders/commandes/{self.numero_commande}/',
                            metadata={
                                'commande_id': self.pk,
                                'numero_commande': self.numero_commande,
                                'montant_net': str(net_boutique),
                            }
                        )
                    elif vente.statut == 'en_attente':
                        vente.montant_brut = montant_brut
                        vente.taux_commission_applique = taux
                        vente.montant_commission_admin = commission_admin
                        vente.montant_net_boutique = net_boutique
                        vente.statut = 'valide'
                        vente.save()

                        boutique.solde_disponible += net_boutique
                        boutique.save(update_fields=['solde_disponible'])

        elif is_cancelled:
            ventes_a_annuler = self.ventes_boutiques.filter(statut='valide')
            for vente in ventes_a_annuler:
                # select_for_update pour éviter les race conditions lors du débit du solde
                with transaction.atomic():
                    boutique = Boutique.objects.select_for_update().get(pk=vente.boutique_id)
                    montant_debite = min(vente.montant_net_boutique, boutique.solde_disponible)
                    boutique.solde_disponible = max(Decimal('0'), boutique.solde_disponible - vente.montant_net_boutique)
                    boutique.save(update_fields=['solde_disponible'])

                    from utilisateur.models import Notification
                    Notification.objects.create(
                        recipient=boutique.user,
                        type='commande_annulee_boutique',
                        title="Commande annulée — gain débité 🛑",
                        message=(
                            f"La commande **{self.numero_commande}** a été annulée. "
                            f"Le gain de **{vente.montant_net_boutique} FCFA** précédemment crédité "
                            f"a été retiré de votre solde disponible."
                        ),
                        url=f"/me/boutique/portefeuille/",
                        metadata={
                            'commande_id': self.pk,
                            'numero_commande': self.numero_commande,
                            'montant_debite': str(vente.montant_net_boutique),
                            'nouveau_solde': str(boutique.solde_disponible),
                        }
                    )

                vente.statut = 'annule'
                vente.save(update_fields=['statut'])

    def save(self, *args, **kwargs):
        if not self.numero_commande:
            for _ in range(10):
                code = f"CMD-{''.join(random.choices(string.ascii_uppercase + string.digits, k=6))}"
                if not Commande.objects.filter(numero_commande=code).exists():
                    self.numero_commande = code
                    break
        
        original = None
        if self.pk:
            try:
                original = Commande.objects.get(pk=self.pk)
            except Commande.DoesNotExist:
                pass

        if original and original.statut == 'annulée' and self.statut != 'annulée':
            raise ValidationError(
                "Cette commande est annulée et ne peut pas être revalidée."
            )
        if (
            original
            and original.statut_paiement == 'payé'
            and self.statut == 'annulée'
        ):
            raise ValidationError("Une commande déjà payée ne peut pas être annulée.")
                
        # Passage automatique à livrée si la commande est payée
        if self.statut_paiement == 'payé' and self.statut != 'annulée':
            self.statut_livraison = 'livrée'
            self.statut = 'livrée'
            from django.utils import timezone
            if not self.date_livraison_reelle:
                self.date_livraison_reelle = timezone.now()
        
        # 1. Recalculer le total
        # Remarque : recalculer_commande s'appuie sur les relations inverses. Si la commande est nouvelle,
        # elle n'a pas encore de lignes associées en base, le calcul donnera 0. C'est normal, le recalcul
        # sera relancé après l'ajout des lignes par le view/serializer.
        if self.pk:
            self.recalculer_commande()
            
        super().save(*args, **kwargs)
        
        # 2. Gestion des stocks
        with transaction.atomic():
            self.liberer_stocks()
            self.appliquer_stocks()
            
        # 3. Commissions et Notifications
        self.traiter_commissions(original)
        self.traiter_ventes_boutiques(original)
        self.traiter_livreur_notification(original)
        self.traiter_notification_parfum_perso(original)

        # 4. Génération / régénération de la facture PDF
        # Déclenché uniquement quand statut_paiement devient ou reste "payé"
        if self.statut_paiement == 'payé':
            vient_detre_paye = (
                original is None or original.statut_paiement != 'payé'
            )
            commande_modifiee_apres_paiement = (
                original is not None
                and original.statut_paiement == 'payé'
                and self.total_ttc != original.total_ttc
            )
            if vient_detre_paye or commande_modifiee_apres_paiement:
                from django.conf import settings
                if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
                    try:
                        from orders.services import generer_facture
                        generer_facture(self)
                    except Exception as e:
                        import logging
                        logger = logging.getLogger(__name__)
                        logger.error(f"[FACTURE] Erreur génération facture pour {self.numero_commande}: {e}")
                else:
                    try:
                        from orders.tasks import generer_facture_async
                        commande_id = self.id
                        transaction.on_commit(lambda cid=commande_id: generer_facture_async.delay(cid))
                    except Exception:
                        try:
                            from orders.services import generer_facture
                            generer_facture(self)
                        except Exception as e:
                            import logging
                            logger = logging.getLogger(__name__)
                            logger.error(f"[FACTURE] Erreur génération facture pour {self.numero_commande}: {e}")



class CommandeLigneParfum(models.Model):
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_parfums')
    parfum = models.ForeignKey('catalogue.Parfum', on_delete=models.SET_NULL, null=True, related_name='commandes_lignes')
    nom_snapshot = models.CharField(max_length=200)
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    vente_gros = models.BooleanField(default=False)
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    remise_ligne = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    prix_achat_total_snapshot = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Coût d'achat total réel pour cette ligne (historisé)")
    mouvement_stock_genere = models.BooleanField(default=False)
    
    class Meta:
        db_table = 'commande_ligne_parfum'
    
    def save(self, *args, **kwargs):
        self.sous_total = (self.prix_unitaire_snapshot - self.remise_ligne) * self.quantite
        super().save(*args, **kwargs)


class CommandeProduitFiniEssence(models.Model):
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_produit_fini_essence')
    produit_fini_essence = models.ForeignKey('catalogue.ProduitFiniEssence', on_delete=models.SET_NULL, null=True, related_name='commandes_lignes')
    nom_snapshot = models.CharField(max_length=200)
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    vente_gros = models.BooleanField(default=False)
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    remise_ligne = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    prix_achat_total_snapshot = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Coût d'achat total réel pour cette ligne (historisé)")
    mouvement_stock_genere = models.BooleanField(default=False)
    
    class Meta:
        db_table = 'commande_produit_fini_essence'
    
    def save(self, *args, **kwargs):
        self.sous_total = (self.prix_unitaire_snapshot - self.remise_ligne) * self.quantite
        super().save(*args, **kwargs)


class CommandeLigneFormatGrosEssence(models.Model):
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_formats_gros_essence')
    format_gros = models.ForeignKey('catalogue.FormatGrosEssence', on_delete=models.PROTECT, related_name='lignes_commande')
    nom_snapshot = models.CharField(max_length=200)
    volume_ml_snapshot = models.PositiveIntegerField()
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    prix_unitaire_snapshot = models.DecimalField(max_digits=12, decimal_places=2)
    prix_achat_total_snapshot = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=12, decimal_places=2)
    mouvement_stock_genere = models.BooleanField(default=False)

    class Meta:
        db_table = 'commande_ligne_format_gros_essence'

    def save(self, *args, **kwargs):
        self.sous_total = self.prix_unitaire_snapshot * self.quantite
        super().save(*args, **kwargs)


class CommandeLigneParfumPerso(models.Model):
    STATUT_LABO_CHOICES = [
        ('en_attente', 'En attente'),
        ('validée', 'Validée'),
 
        ('livrée', 'Livrée'),
    ]
    
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_parfums_perso')
    parfum_personnalise = models.ForeignKey('laboratoire.ParfumPersonnalise', on_delete=models.SET_NULL, null=True, related_name='commandes_lignes')
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    prix_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    couleur = models.CharField(max_length=50, blank=True, null=True, help_text="Couleur choisie pour le parfum/flacon")
    nom_sur_flacon = models.CharField(max_length=150, blank=True, null=True, help_text="Nom/Texte gravé sur le flacon")
    prix_achat_total_snapshot = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Coût d'achat total réel pour cette ligne (historisé)")
    statut_laboratoire = models.CharField(max_length=30, choices=STATUT_LABO_CHOICES, default='en_attente')
    proportions_mises_a_jour = models.BooleanField(default=False, help_text="True quand stock essence et flacon décrémentés")
    note_laboratoire = models.TextField(blank=True)
    
    class Meta:
        db_table = 'commande_ligne_parfum_perso'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_snapshot * self.quantite
        super().save(*args, **kwargs)






#  ajouttt--------------------------------------------
class CommandeLigneEssencePersonnalisee(models.Model):
    STATUT_LABO_CHOICES = [
        ('en_attente', 'En attente'),
        ('validée', 'Validée'),
 
        ('livrée', 'Livrée'),
    ]
    
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_essence_personnalisee')
    essence_personnalise = models.ForeignKey('laboratoire.EssencePersonnalisee', on_delete=models.SET_NULL, null=True, related_name='commandes_lignes')
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    prix_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    prix_achat_total_snapshot = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Coût d'achat total réel pour cette ligne (historisé)")
    statut_laboratoire = models.CharField(max_length=30, choices=STATUT_LABO_CHOICES, default='en_attente')
    proportions_mises_a_jour = models.BooleanField(default=False, help_text="True quand stock essence et flacon décrémentés")
    note_laboratoire = models.TextField(blank=True)
    
    class Meta:
        db_table = 'commande_ligne_essence_personnalisee'
    
    def save(self, *args, **kwargs):
        self.sous_total = self.prix_snapshot * self.quantite
        super().save(*args, **kwargs)


class CommandeLigneAccessoire(models.Model):
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_accessoires')
    accessoire = models.ForeignKey('catalogue.Accessoire', on_delete=models.SET_NULL, null=True, related_name='commandes_lignes')
    nom_snapshot = models.CharField(max_length=200)
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    remise_ligne = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    prix_achat_total_snapshot = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Coût d'achat total réel pour cette ligne (historisé)")
    mouvement_stock_genere = models.BooleanField(default=False)
    
    class Meta:
        db_table = 'commande_ligne_accessoire'
    
    def save(self, *args, **kwargs):
        self.sous_total = (self.prix_unitaire_snapshot - self.remise_ligne) * self.quantite
        super().save(*args, **kwargs)


class AffectationLivraison(models.Model):
    STATUT_CHOICES = [
        ('assignée', 'Assignée'),
       
        ('livrée', 'Livrée'),
        ('échouée', 'Échouée'),
     
    ]
    
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='affectations')
    livreur = models.ForeignKey('utilisateur.Livreur', on_delete=models.CASCADE, related_name='affectations')
    affecte_par = models.ForeignKey('utilisateur.User', on_delete=models.SET_NULL, null=True, related_name='affectations_faites')
    statut = models.CharField(max_length=30, choices=STATUT_CHOICES, default='assignée')
    date_affectation = models.DateTimeField(auto_now_add=True)
    date_livraison_reelle = models.DateTimeField(null=True, blank=True)

  
    frais_livraison = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    motif_echec = models.TextField(blank=True)
    
    note_admin = models.TextField(blank=True)
    note_livreur = models.TextField(blank=True)
    date_modification = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'affectation_livraison'
        verbose_name = 'Affectation de livraison'
        verbose_name_plural = 'Affectations de livraisons'
    
    def __str__(self):
        return f"Livraison #{self.commande.numero_commande} - {self.livreur.nom} ({self.statut})"


# ============================================================
# FACTURE
# ============================================================
class Facture(models.Model):
    """
    Facture PDF générée automatiquement dès qu'une commande est payée.
    Le numéro de suivi suit le format FAC-YYYY-NNNN (ex: FAC-2026-0042).
    """
    commande = models.OneToOneField(
        'orders.Commande',
        on_delete=models.CASCADE,
        related_name='facture',
        verbose_name='Commande'
    )
    numero_facture = models.CharField(
        max_length=30,
        unique=True,
        verbose_name='Numéro de facture'
    )
    fichier_pdf = models.FileField(
        upload_to='factures/%Y/%m/',
        verbose_name='Fichier PDF'
    )
    date_emission = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Date d'émission"
    )
    envoye_par_email = models.BooleanField(
        default=False,
        verbose_name='Email envoyé'
    )
    email_envoye_a = models.EmailField(
        blank=True,
        verbose_name='Email destinataire'
    )
    date_modification = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'facture'
        verbose_name = 'Facture'
        verbose_name_plural = 'Factures'
        ordering = ['-date_emission']

    def __str__(self):
        return f"{self.numero_facture} — {self.commande.numero_commande}"

    @classmethod
    def generer_numero(cls):
        """Génère le prochain numéro FAC-YYYY-NNNN auto-incrémenté par année."""
        from django.db.models import Max
        from django.utils import timezone

        annee = timezone.now().year
        prefix = f'FAC-{annee}-'
        dernier_numero = cls.objects.filter(numero_facture__startswith=prefix).aggregate(
            max_numero=Max('numero_facture')
        )['max_numero']

        if not dernier_numero:
            return f'{prefix}0001'

        try:
            dernier_suffix = int(dernier_numero.split('-')[-1])
        except (IndexError, ValueError):
            dernier_suffix = cls.objects.filter(numero_facture__startswith=prefix).count()

        return f'{prefix}{str(dernier_suffix + 1).zfill(4)}'


class CodePromoAdmin(models.Model):
    code = models.CharField(max_length=50, unique=True)
    reduction_pourcentage = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    est_actif = models.BooleanField(default=True)
    clients_autorises = models.ManyToManyField('utilisateur.Client', related_name='codes_promo_admin', blank=True)
    date_creation = models.DateTimeField(auto_now_add=True)
    date_modification = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'code_promo_admin'
        verbose_name = 'Code Promo Admin'
        verbose_name_plural = 'Codes Promo Admin'

    def __str__(self):
        return f"{self.code} (-{self.reduction_pourcentage}%)"


class CodePromoVenteGros(models.Model):
    MODE_REMISE_CHOICES = (
        ('globale', 'Remise globale'),
        ('familles', 'Remise par famille'),
    )
    code = models.CharField(max_length=50, unique=True)
    client = models.ForeignKey(
        'utilisateur.Client',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='codes_promo_vente_gros',
    )
    panier_source = models.ForeignKey(
        Panier,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='codes_promo_vente_gros',
    )
    mode_remise = models.CharField(max_length=12, choices=MODE_REMISE_CHOICES)
    montant_global = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    montant_parfums = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    montant_huiles = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    montant_essences = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    familles_autorisees = models.JSONField(default=list)
    min_parfums = models.PositiveIntegerField(null=True, blank=True)
    max_parfums = models.PositiveIntegerField(null=True, blank=True)
    min_huiles = models.PositiveIntegerField(null=True, blank=True)
    max_huiles = models.PositiveIntegerField(null=True, blank=True)
    min_essences_litres = models.DecimalField(
        max_digits=10, decimal_places=3, null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    max_essences_litres = models.DecimalField(
        max_digits=10, decimal_places=3, null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    est_actif = models.BooleanField(default=True)
    commande_utilisatrice = models.ForeignKey(
        'orders.Commande',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='codes_promo_vente_gros_utilises',
    )
    date_creation = models.DateTimeField(auto_now_add=True)
    date_modification = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'code_promo_vente_gros'
        verbose_name = 'Code promo vente en gros'
        verbose_name_plural = 'Codes promo vente en gros'

    def __str__(self):
        return f'{self.code} ({self.client or "Tous clients / Invité"})'

    def clean(self):
        super().clean()
        errors = {}
        for famille, minimum, maximum, max_field in (
            ('parfums', self.min_parfums, self.max_parfums, 'max_parfums'),
            ('huiles', self.min_huiles, self.max_huiles, 'max_huiles'),
            (
                'essences',
                self.min_essences_litres,
                self.max_essences_litres,
                'max_essences_litres',
            ),
        ):
            if famille in self.familles_autorisees:
                if minimum is None or maximum is None or minimum > maximum:
                    errors[max_field] = 'Définissez une plage valide pour cette famille.'
        if self.mode_remise == 'globale' and self.montant_global <= 0:
            errors['montant_global'] = 'La remise globale doit être supérieure à zéro.'
        if self.mode_remise == 'familles' and not any((
            self.montant_parfums,
            self.montant_huiles,
            self.montant_essences,
        )):
            errors['mode_remise'] = 'Configurez une remise pour au moins une famille.'
        if errors:
            raise ValidationError(errors)

    def bornes_famille(self, famille):
        return {
            'parfums': (self.min_parfums, self.max_parfums),
            'huiles': (self.min_huiles, self.max_huiles),
            'essences': (self.min_essences_litres, self.max_essences_litres),
        }[famille]

    def est_valide_pour_resume(self, client, quantites, commande_id=None):
        if not self.est_actif:
            return False
        if self.client_id is not None and (client is None or client.pk != self.client_id):
            return False
        if self.commande_utilisatrice_id not in (None, commande_id):
            return False
        familles_presentes = {
            famille for famille, quantite in quantites.items() if quantite > 0
        }
        familles_autorisees = set(self.familles_autorisees)
        if not familles_presentes or not familles_presentes.issubset(familles_autorisees):
            return False
        for famille in familles_autorisees:
            minimum, maximum = self.bornes_famille(famille)
            quantite = quantites.get(famille, 0)
            if minimum is None or maximum is None or not minimum <= quantite <= maximum:
                return False
        return True

    def est_valide_pour_panier(self, panier):
        resume = resume_panier_vente_gros(panier)
        if not resume['exclusivement_gros'] or not _toutes_lignes_gros_eligibles(panier):
            return False
        if not self.est_valide_pour_resume(panier.client, resume['quantites']):
            return False
        qs = Commande.objects.filter(
            code_promo_utilise__iexact=self.code,
        ).exclude(statut='annulée')
        if self.client_id is not None:
            qs = qs.filter(client_id=self.client_id)
        return not qs.exists()

    def calculer_remise(self, sous_totaux):
        if self.mode_remise == 'globale':
            return min(self.montant_global, sum(sous_totaux.values()))
        return sum(
            min(montant, sous_totaux[famille])
            for famille, montant in (
                ('parfums', self.montant_parfums),
                ('huiles', self.montant_huiles),
                ('essences', self.montant_essences),
            )
        )

    def calculer_remise_panier(self, panier):
        return self.calculer_remise(resume_panier_vente_gros(panier)['sous_totaux'])

    def est_valide_pour_commande(self, commande):
        resume = resume_commande_vente_gros(commande)
        if not resume['exclusivement_gros'] or not _toutes_lignes_gros_eligibles(commande):
            return False
        if not self.est_actif:
            return False
        if self.client_id is not None and commande.client_id != self.client_id:
            return False
        if self.commande_utilisatrice_id not in (None, commande.pk):
            return False
        if not self.est_valide_pour_resume(
            commande.client,
            resume['quantites'],
            commande_id=commande.pk,
        ):
            return False
        qs = Commande.objects.filter(
            code_promo_utilise__iexact=self.code,
        ).exclude(pk=commande.pk).exclude(statut='annulée')
        if self.client_id is not None:
            qs = qs.filter(client_id=self.client_id)
        return not qs.exists()

    def calculer_remise_commande(self, commande):
        return self.calculer_remise(resume_commande_vente_gros(commande)['sous_totaux'])


def _resume_lignes_vente_gros(lignes_parfums, lignes_huiles, lignes_essences, lignes_simples):
    parfums = [ligne for ligne in lignes_parfums if ligne.vente_gros]
    huiles = [ligne for ligne in lignes_huiles if ligne.vente_gros]
    essence_lines = list(lignes_essences)
    quantites = {
        'parfums': sum(ligne.quantite for ligne in parfums),
        'huiles': sum(ligne.quantite for ligne in huiles),
        'essences': sum(
            Decimal(str(ligne.quantite * ligne.format_gros.volume_ml)) / Decimal('1000')
            for ligne in essence_lines
        ),
    }
    sous_totaux = {
        'parfums': sum((ligne.sous_total for ligne in parfums), Decimal('0')),
        'huiles': sum((ligne.sous_total for ligne in huiles), Decimal('0')),
        'essences': sum((ligne.sous_total for ligne in essence_lines), Decimal('0')),
    }
    exclusivement_gros = bool(any(quantites.values())) and not any(lignes_simples) and all(
        ligne.vente_gros for ligne in lignes_parfums
    ) and all(ligne.vente_gros for ligne in lignes_huiles)
    return {
        'exclusivement_gros': exclusivement_gros,
        'quantites': quantites,
        'sous_totaux': sous_totaux,
    }


def resume_panier_vente_gros(panier):
    return _resume_lignes_vente_gros(
        list(panier.lignes_parfums.all()),
        list(panier.lignes_produit_fini_essence.all()),
        list(panier.lignes_formats_gros_essence.select_related('format_gros')),
        list(panier.lignes_accessoires.all())
        + list(panier.lignes_parfums_perso.all())
        + list(panier.lignes_essence_personnalisee.all())
        + list(panier.lignes_diffuseurs.all()),
    )


def resume_commande_vente_gros(commande):
    return _resume_lignes_vente_gros(
        list(commande.lignes_parfums.all()),
        list(commande.lignes_produit_fini_essence.all()),
        list(commande.lignes_formats_gros_essence.select_related('format_gros')),
        list(commande.lignes_accessoires.all())
        + list(commande.lignes_parfums_perso.all())
        + list(commande.lignes_essence_personnalisee.all())
        + list(commande.lignes_diffuseurs.all()),
    )


def _toutes_lignes_gros_eligibles(obj):
    from catalogue.vente_gros import erreur_eligibilite_vente_gros
    from catalogue.models import VenteGrosConfig

    config = VenteGrosConfig.get_solo()
    product_lines = (
        (
            'parfum',
            obj.lignes_parfums.filter(vente_gros=True).select_related(
                'parfum__categorie'
            ),
            'parfum',
        ),
        (
            'huile',
            obj.lignes_produit_fini_essence.filter(vente_gros=True).select_related(
                'produit_fini_essence__essence'
            ),
            'produit_fini_essence',
        ),
        (
            'format_essence',
            obj.lignes_formats_gros_essence.select_related(
                'format_gros__essence'
            ),
            'format_gros',
        ),
    )
    for kind, lines, product_attr in product_lines:
        if any(
            erreur_eligibilite_vente_gros(
                kind, getattr(line, product_attr), config=config
            )
            for line in lines
        ):
            return False
    return True


# ============================================================
# PANIER & COMMANDE DIFFUSEURS
# ============================================================
class PanierLigneDiffuseurParfum(models.Model):
    panier = models.ForeignKey('orders.Panier', on_delete=models.CASCADE, related_name='lignes_diffuseurs')
    diffuseur = models.ForeignKey('catalogue.DiffuseurParfum', on_delete=models.CASCADE, related_name='paniers_lignes')
    quantite = models.IntegerField(default=1, validators=[MinValueValidator(1)])
    prix_calcule = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    date_ajout = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'panier_ligne_diffuseur_parfum'
        unique_together = [['panier', 'diffuseur']]

    def save(self, *args, **kwargs):
        self.prix_calcule = self.diffuseur.prix_actuel
        self.sous_total = self.prix_calcule * self.quantite
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.quantite}x {self.diffuseur.nom}"


class CommandeLigneDiffuseurParfum(models.Model):
    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='lignes_diffuseurs')
    diffuseur = models.ForeignKey('catalogue.DiffuseurParfum', on_delete=models.SET_NULL, null=True, related_name='commandes_lignes')
    nom_snapshot = models.CharField(max_length=200)
    quantite = models.IntegerField(validators=[MinValueValidator(1)])
    prix_unitaire_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    remise_ligne = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sous_total = models.DecimalField(max_digits=10, decimal_places=2)
    prix_achat_total_snapshot = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Coût d'achat total réel pour cette ligne (historisé)"
    )
    mouvement_stock_genere = models.BooleanField(default=False)

    class Meta:
        db_table = 'commande_ligne_diffuseur_parfum'

    def save(self, *args, **kwargs):
        self.sous_total = (self.prix_unitaire_snapshot - self.remise_ligne) * self.quantite
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.quantite}x {self.nom_snapshot}"


# ============================================================
# VENTES ET VERSEMENTS BOUTIQUES PARTENAIRES
# ============================================================
class VenteBoutique(models.Model):
    STATUT_CHOICES = [
        ('en_attente', 'En attente'),
        ('valide', 'Validé'),
        ('paye', 'Versement effectué'),
        ('annule', 'Annulé'),
    ]

    commande = models.ForeignKey('orders.Commande', on_delete=models.CASCADE, related_name='ventes_boutiques')
    boutique = models.ForeignKey('utilisateur.Boutique', on_delete=models.CASCADE, related_name='ventes')
    montant_brut = models.DecimalField(max_digits=12, decimal_places=2, help_text="Total des ventes de cette boutique dans cette commande")
    taux_commission_applique = models.DecimalField(max_digits=5, decimal_places=2, help_text="Taux de commission Admin en %")
    montant_commission_admin = models.DecimalField(max_digits=12, decimal_places=2, help_text="Part conservée par l'Admin")
    montant_net_boutique = models.DecimalField(max_digits=12, decimal_places=2, help_text="Part nette à reverser à la boutique")
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='en_attente')
    date_creation = models.DateTimeField(auto_now_add=True)
    date_reglement = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'vente_boutique'
        verbose_name = 'Vente Boutique'
        verbose_name_plural = 'Ventes Boutiques'
        ordering = ['-date_creation']

    def __str__(self):
        return f"Vente #{self.commande.numero_commande} — {self.boutique.nom} ({self.montant_net_boutique} FCFA)"


class VersementBoutique(models.Model):
    STATUT_CHOICES = [
        ('en_cours', 'En cours'),
        ('succes', 'Succès'),
        ('echec', 'Échec'),
    ]

    boutique = models.ForeignKey('utilisateur.Boutique', on_delete=models.CASCADE, related_name='versements')
    montant = models.DecimalField(max_digits=12, decimal_places=2)
    reference_transaction = models.CharField(max_length=100, unique=True)
    campay_processing_number = models.CharField(max_length=100, blank=True, null=True, db_index=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='succes')
    motif_echec = models.TextField(blank=True, null=True)
    mode_paiement = models.CharField(max_length=50, default='OM')
    telephone_destination = models.CharField(max_length=20, blank=True)
    note_admin = models.TextField(blank=True)
    effectue_par = models.ForeignKey('utilisateur.User', on_delete=models.SET_NULL, null=True, related_name='versements_boutiques_effectues')
    date_versement = models.DateTimeField(auto_now_add=True)
    date_finalisation = models.DateTimeField(blank=True, null=True)

    class Meta:
        db_table = 'versement_boutique'
        verbose_name = 'Versement Boutique'
        verbose_name_plural = 'Versements Boutiques'
        ordering = ['-date_versement']

    def __str__(self):
        return f"Versement {self.reference_transaction} — {self.boutique.nom} ({self.montant} FCFA) [{self.statut}]"


# ============================================================
# RAPPORT JOURNALIER DE CAISSE (POS)
# ============================================================
class RapportJournalierCaisse(models.Model):
    """
    Rapport d'activité journalier généré par une caissière / serveuse en fin de shift ou journée.
    Combine les données automatiques (ventes POS, sorties, mouvements de stock, dépenses)
    et les saisies manuelles (horaires, reste en caisse, actions com, remarques).
    """
    caissiere = models.ForeignKey(
        'utilisateur.User',
        on_delete=models.CASCADE,
        related_name='rapports_caisse',
        verbose_name='Caissière / Vendeuse'
    )
    date = models.DateField(default=timezone.now, verbose_name='Date du rapport')
    heure_arrivee = models.CharField(max_length=50, blank=True, default='', verbose_name="Heure d'arrivée")
    heure_depart = models.CharField(max_length=50, blank=True, default='', verbose_name="Heure de départ")

    recette_totale = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Recette du jour")
    total_depenses = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Total des dépenses / retraits")
    reste_en_caisse = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Reste en caisse")

    sorties_articles = models.JSONField(default=list, blank=True, verbose_name="Sorties parfums / accessoires")
    entrees_stock = models.JSONField(default=list, blank=True, verbose_name="Entrées parfums / accessoires")
    depenses = models.JSONField(default=list, blank=True, verbose_name="Dépenses / Retraits de caisse")

    autres_donnees_manuelles = models.JSONField(default=dict, blank=True, verbose_name="Autres données manuelles")
    actions_communication = models.TextField(blank=True, default='', verbose_name="Actions de communication digitale")
    observations = models.TextField(blank=True, default='', verbose_name="Observations / Remarques")

    texte_formate = models.TextField(blank=True, default='', verbose_name="Texte formaté WhatsApp")
    fichier_pdf = models.FileField(upload_to='rapports_caisse/%Y/%m/', null=True, blank=True, verbose_name="Fichier PDF")

    date_creation = models.DateTimeField(auto_now_add=True)
    date_modification = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'rapport_journalier_caisse'
        verbose_name = 'Rapport Journalier de Caisse'
        verbose_name_plural = 'Rapports Journaliers de Caisse'
        ordering = ['-date', '-date_creation']

    def __str__(self):
        caissiere_nom = self.caissiere.get_full_name() or self.caissiere.email or self.caissiere.username
        return f"Rapport {self.date} — {caissiere_nom} ({self.recette_totale} FCFA)"

from rest_framework import serializers
from django.core.validators import MinValueValidator
from django.db import transaction
from decimal import Decimal
from orders.models import (
    Panier,
    PanierLigneParfum,
    PanierLigneAccessoire,
    PanierLigneParfumPerso,
    PanierLigneProduitFiniEssence,
    PanierLigneEssencePersonnalisee,
    PanierLigneDiffuseurParfum,
    PanierLigneFormatGrosEssence,
    Commande,
    CommandeLigneParfum,
    CommandeLigneAccessoire,
    CommandeProduitFiniEssence,
    CommandeLigneParfumPerso,
    CommandeLigneEssencePersonnalisee,
    CommandeLigneDiffuseurParfum,
    CommandeLigneFormatGrosEssence,
    Facture,
    CodePromoAdmin,
    CodePromoVenteGros,
    resume_panier_vente_gros,
)
from catalogue.models import Parfum, Accessoire, ProduitFiniEssence, FormatGrosEssence, VenteGrosConfig, prix_unitaire_avec_palier_gros
from catalogue.vente_gros import erreur_eligibilite_vente_gros
from laboratoire.models import ParfumPersonnalise, EssencePersonnalisee, ParfumPersonnaliseLigne

# ============================================================
# READ SERIALIZERS (Affichage du panier)
# ============================================================

class LigneParfumReadSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='parfum.nom', read_only=True)
    contenance_ml = serializers.IntegerField(source='parfum.contenance_ml', read_only=True)
    image = serializers.SerializerMethodField()
    inspire_de = serializers.SerializerMethodField()
    
    class Meta:
        model = PanierLigneParfum
        fields = ['id', 'parfum', 'nom', 'inspire_de', 'image', 'contenance_ml', 'quantite', 'vente_gros', 'prix_unitaire_snapshot', 'sous_total']

    def get_image(self, obj):
        request = self.context.get('request')
        if obj.parfum.image_principale:
            return request.build_absolute_uri(obj.parfum.image_principale.url) if request else obj.parfum.image_principale.url
        return None

    def get_inspire_de(self, obj):
        return obj.parfum.inspire_de if obj.parfum else ""


class LigneAccessoireReadSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='accessoire.nom', read_only=True)
    image = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()
    
    class Meta:
        model = PanierLigneAccessoire
        fields = ['id', 'accessoire', 'nom', 'image', 'video', 'quantite', 'prix_unitaire_snapshot', 'sous_total']

    def get_image(self, obj):
        request = self.context.get('request')
        if obj.accessoire.image_principale:
            return request.build_absolute_uri(obj.accessoire.image_principale.url) if request else obj.accessoire.image_principale.url
        return None

    def get_video(self, obj):
        from catalogue.serializers import get_image_url
        return get_image_url(self.context.get('request'), obj.accessoire.video) if obj.accessoire else None


class LigneProduitFiniEssenceReadSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='produit_fini_essence.essence.nom', read_only=True)
    marque = serializers.CharField(source='produit_fini_essence.essence.marque', read_only=True)
    taille_ml = serializers.IntegerField(source='produit_fini_essence.taille_ml', read_only=True)
    image = serializers.SerializerMethodField()

    class Meta:
        model = PanierLigneProduitFiniEssence
        fields = ['id', 'produit_fini_essence', 'nom', 'marque', 'image', 'taille_ml', 'quantite', 'vente_gros', 'prix_unitaire_snapshot', 'sous_total']

    def get_image(self, obj):
        request = self.context.get('request')
        produit = obj.produit_fini_essence
        if not produit:
            return None

        image_field = getattr(produit, 'image_principale', None)
        if not image_field:
            essence = getattr(produit, 'essence', None)
            image_field = getattr(essence, 'image_principale', None) if essence else None

        if image_field:
            return request.build_absolute_uri(image_field.url) if request else image_field.url
        return None


class CompositionLigneDetailSerializer(serializers.ModelSerializer):
    """
    Détail d'une ligne de composition (essence + quantité + prix)
    utilisé pour afficher la composition complète dans le panier.
    """
    essence_nom = serializers.SerializerMethodField()
    essence_marque = serializers.SerializerMethodField()

    class Meta:
        model = ParfumPersonnaliseLigne
        fields = ['id', 'essence', 'essence_nom', 'essence_marque', 'quantite_ml', 'prix_par_ml_snapshot', 'prix_ligne']

    def get_essence_nom(self, obj):
        if obj.essence:
            return obj.essence.essence.nom
        if obj.essence_personnalisee:
            return obj.essence_personnalisee.nom
        return None

    def get_essence_marque(self, obj):
        if obj.essence:
            return obj.essence.essence.marque
        if obj.essence_personnalisee:
            return "Création sur mesure"
        return None


class ParfumPersoDetailSerializer(serializers.ModelSerializer):
    """
    Détail complet d'un parfum personnalisé pour l'affichage dans le panier.
    Expose le flacon, la contenance et chaque ligne d'essence.
    """
    flacon_nom = serializers.CharField(source='flacon.nom', read_only=True)
    flacon_contenance_ml = serializers.IntegerField(source='flacon.contenance_ml', read_only=True)
    lignes = CompositionLigneDetailSerializer(many=True, read_only=True)

    class Meta:
        model = ParfumPersonnalise
        fields = [
            'id', 'nom', 'couleur', 'nom_sur_flacon', 'description', 'enregistre',
            'flacon', 'flacon_nom', 'flacon_contenance_ml',
            'prix_essences', 'prix_flacon_snapshot', 'prix_total',
            'statut', 'lignes'
        ]


class LigneParfumPersoReadSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='parfum_personnalise.nom', read_only=True)
    composition = ParfumPersoDetailSerializer(source='parfum_personnalise', read_only=True)

    class Meta:
        model = PanierLigneParfumPerso
        fields = ['id', 'parfum_personnalise', 'nom', 'composition', 'couleur', 'nom_sur_flacon', 'quantite', 'prix_calcule', 'sous_total', 'note_client']


class LigneEssencePersonnaliseeReadSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='essence_personnalisee.nom', read_only=True)

    class Meta:
        model = PanierLigneEssencePersonnalisee
        fields = ['id', 'essence_personnalisee', 'nom', 'quantite', 'prix_calcule', 'sous_total']


class LigneDiffuseurReadSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='diffuseur.nom', read_only=True)
    image = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()

    class Meta:
        model = PanierLigneDiffuseurParfum
        fields = ['id', 'diffuseur', 'nom', 'image', 'video', 'quantite', 'prix_calcule', 'sous_total']

    def get_image(self, obj):
        request = self.context.get('request')
        if obj.diffuseur and obj.diffuseur.image_principale:
            return request.build_absolute_uri(obj.diffuseur.image_principale.url) if request else obj.diffuseur.image_principale.url
        return None

    def get_video(self, obj):
        from catalogue.serializers import get_image_url
        return get_image_url(self.context.get('request'), obj.diffuseur.video) if obj.diffuseur else None


class LigneFormatGrosEssenceReadSerializer(serializers.ModelSerializer):
    essence_nom = serializers.CharField(source='format_gros.essence.nom_complet', read_only=True)
    format_nom = serializers.CharField(source='format_gros.nom', read_only=True)
    volume_ml = serializers.IntegerField(source='format_gros.volume_ml', read_only=True)

    class Meta:
        model = PanierLigneFormatGrosEssence
        fields = ['id', 'format_gros', 'essence_nom', 'format_nom', 'volume_ml', 'quantite', 'prix_unitaire_snapshot', 'sous_total']


class PanierSerializer(serializers.ModelSerializer):
    lignes_parfums = LigneParfumReadSerializer(many=True, read_only=True)
    lignes_accessoires = LigneAccessoireReadSerializer(many=True, read_only=True)
    lignes_produit_fini_essence = LigneProduitFiniEssenceReadSerializer(many=True, read_only=True)
    lignes_parfums_perso = LigneParfumPersoReadSerializer(many=True, read_only=True)
    lignes_essence_personnalisee = LigneEssencePersonnaliseeReadSerializer(many=True, read_only=True)
    lignes_diffuseurs = LigneDiffuseurReadSerializer(many=True, read_only=True)
    lignes_formats_gros_essence = LigneFormatGrosEssenceReadSerializer(many=True, read_only=True)
    configuration_vente_gros = serializers.SerializerMethodField()
    mode_tarification_vente_gros = serializers.SerializerMethodField()
    message_tarification_vente_gros = serializers.SerializerMethodField()

    class Meta:
        model = Panier
        fields = [
            'id', 'client', 'code_promo_applique', 'remise_montant', 
            'remise_pourcentage', 'sous_total', 'frais_livraison', 'total', 
            'statut', 'lignes_parfums', 'lignes_accessoires', 
            'lignes_produit_fini_essence', 'lignes_parfums_perso', 
            'lignes_essence_personnalisee', 'date_creation', 'date_modification',
            'lignes_diffuseurs', 'lignes_formats_gros_essence',
            'configuration_vente_gros',
            'mode_tarification_vente_gros', 'message_tarification_vente_gros',
        ]

    def get_configuration_vente_gros(self, obj):
        config = VenteGrosConfig.get_solo()
        return {
            'autoriser_panier_mixte': config.autoriser_panier_mixte,
            'minimum_parfums': config.minimum_parfums,
            'minimum_huiles': config.minimum_huiles,
            'minimum_essences_ml': config.minimum_essences_ml,
        }

    def get_mode_tarification_vente_gros(self, obj):
        if not obj.code_promo_applique:
            return None
        promo = CodePromoVenteGros.objects.filter(
            code__iexact=obj.code_promo_applique,
            est_actif=True,
        ).first()
        if promo and promo.est_valide_pour_panier(obj):
            return 'code_promo_prix_reference'
        return None

    def get_message_tarification_vente_gros(self, obj):
        if self.get_mode_tarification_vente_gros(obj):
            return (
                'Code promo gros appliqué sur les prix de référence : les paliers '
                'de gros ne sont pas cumulés. Parfums et huiles utilisent leur prix '
                'catalogue; les essences en vrac utilisent le prix de leur format.'
            )
        return None


# ============================================================
# WRITE SERIALIZERS (Validation des entrées)
# ============================================================

class AjouterParfumSerializer(serializers.Serializer):
    parfum_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)
    vente_gros = serializers.BooleanField(required=False, default=False)

    def validate(self, data):
        try:
            parfum = Parfum.objects.get(id=data['parfum_id'])
        except Parfum.DoesNotExist:
            raise serializers.ValidationError({"parfum_id": "Parfum introuvable."})
        
        if not parfum.actif:
            raise serializers.ValidationError({"parfum_id": "Ce parfum n'est pas actif."})
        
        if parfum.stock_quantite < data['quantite']:
            raise serializers.ValidationError({"quantite": f"Stock insuffisant. Seulement {parfum.stock_quantite} disponibles."})
        
        data['parfum_obj'] = parfum
        return data


class AjouterAccessoireSerializer(serializers.Serializer):
    accessoire_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, data):
        try:
            accessoire = Accessoire.objects.get(id=data['accessoire_id'])
        except Accessoire.DoesNotExist:
            raise serializers.ValidationError({"accessoire_id": "Accessoire introuvable."})
        
        if not accessoire.actif:
            raise serializers.ValidationError({"accessoire_id": "Cet accessoire n'est pas actif."})
        
        if accessoire.stock_quantite < data['quantite']:
            raise serializers.ValidationError({"quantite": f"Stock insuffisant. Seulement {accessoire.stock_quantite} disponibles."})
        
        data['accessoire_obj'] = accessoire
        return data


class AjouterProduitFiniEssenceSerializer(serializers.Serializer):
    produit_fini_essence_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)
    vente_gros = serializers.BooleanField(required=False, default=False)

    def validate(self, data):
        try:
            produit = ProduitFiniEssence.objects.get(id=data['produit_fini_essence_id'])
        except ProduitFiniEssence.DoesNotExist:
            raise serializers.ValidationError({"produit_fini_essence_id": "Produit fini essence introuvable."})
        
        if not produit.actif:
            raise serializers.ValidationError({"produit_fini_essence_id": "Ce produit n'est pas actif."})
        
        quantite_ml = Decimal(str(data['quantite'])) * Decimal(str(produit.taille_ml))
        if produit.essence.stock_total_ml() < quantite_ml:
            raise serializers.ValidationError({"quantite": f"Stock d'essence insuffisant pour {produit.essence.nom}."})
        
        data['produit_fini_essence_obj'] = produit
        return data


class AjouterFormatGrosEssenceSerializer(serializers.Serializer):
    format_gros_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, data):
        try:
            format_gros = FormatGrosEssence.objects.select_related('essence').get(pk=data['format_gros_id'], actif=True, essence__actif=True)
        except FormatGrosEssence.DoesNotExist as exc:
            raise serializers.ValidationError({'format_gros_id': 'Format d’essence en gros introuvable ou inactif.'}) from exc
        volume_total = Decimal(str(data['quantite'])) * Decimal(str(format_gros.volume_ml))
        if format_gros.essence.stock_total_ml() < volume_total:
            raise serializers.ValidationError({'quantite': f"Stock insuffisant : {format_gros.essence.stock_total_ml()} ml disponibles."})
        data['format_gros_obj'] = format_gros
        return data


class AjouterEssencePersonnaliseeSerializer(serializers.Serializer):
    essence_personnalisee_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, data):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            raise serializers.ValidationError({"detail": "Vous devez être connecté pour ajouter une essence personnalisée."})
        
        client = getattr(request.user, 'client', None)
        if not client:
            raise serializers.ValidationError({"detail": "Profil client introuvable."})

        try:
            essence_perso = EssencePersonnalisee.objects.get(
                id=data['essence_personnalisee_id'],
                client=client
            )
        except EssencePersonnalisee.DoesNotExist:
            raise serializers.ValidationError({"essence_personnalisee_id": "Essence personnalisée introuvable ou ne vous appartient pas."})
        
        # Vérification et recalcul du prix
        essence_perso.recalculer_prix()
        total_prix = sum(ligne.prix_ligne for ligne in essence_perso.lignes.all())
        if total_prix <= 0:
            raise serializers.ValidationError({"essence_personnalisee_id": "Le prix de cette essence est invalide."})
        
        data['essence_perso_obj'] = essence_perso
        data['total_prix'] = total_prix
        return data



class AjouterParfumPersoLabSerializer(serializers.Serializer):
    """
    Permet d'ajouter au panier un parfum personnalisé déjà enregistré dans le labo du client.
    Le client doit être connecté et propriétaire du parfum.
    """
    parfum_personnalise_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)
    couleur = serializers.CharField(required=False, allow_blank=True, max_length=50, default='')
    nom_sur_flacon = serializers.CharField(required=False, allow_blank=True, max_length=150, default='')
    note_client = serializers.CharField(required=False, allow_blank=True, default='')

    def validate(self, data):
        request = self.context.get('request')

        # Authentification obligatoire : seul le propriétaire peut ajouter son parfum
        if not request or not request.user.is_authenticated:
            raise serializers.ValidationError(
                {"detail": "Vous devez être connecté pour ajouter un parfum personnalisé depuis le labo."}
            )

        client = getattr(request.user, 'client', None)
        if not client:
            raise serializers.ValidationError({"detail": "Profil client introuvable."})

        # Récupérer le parfum et vérifier l'appartenance
        try:
            parfum_perso = ParfumPersonnalise.objects.select_related('flacon').prefetch_related('lignes').get(
                id=data['parfum_personnalise_id'],
                client=client,
                enregistre=True   # Seuls les parfums enregistrés sont ajoutables depuis le labo
            )
        except ParfumPersonnalise.DoesNotExist:
            raise serializers.ValidationError({
                "parfum_personnalise_id": (
                    "Parfum personnalisé introuvable, ne vous appartient pas, "
                    "ou n'est pas enregistré dans votre labo."
                )
            })

        # S'assurer que le prix est calculé
        if parfum_perso.prix_total <= 0:
            parfum_perso.recalculer_prix()
            parfum_perso.refresh_from_db()

        data['parfum_perso_obj'] = parfum_perso
        return data


class AppliquerCodePromoSerializer(serializers.Serializer):
    code_promo = serializers.CharField(max_length=50)
    panier_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, data):
        code = data['code_promo'].strip()

        promo_gros = CodePromoVenteGros.objects.filter(
            code__iexact=code,
            est_actif=True,
        ).first()
        if promo_gros:
            request = self.context.get('request')
            user = request.user if request else None
            client = getattr(user, 'client', None) if (user and user.is_authenticated) else None
            if promo_gros.client_id is not None:
                if not user or not user.is_authenticated:
                    raise serializers.ValidationError({
                        'code_promo': 'Connectez-vous au compte auquel ce code a été attribué.'
                    })
                if not client or promo_gros.client_id != client.pk:
                    raise serializers.ValidationError({
                        'code_promo': 'Ce code promo est attribué à un autre client.'
                    })
            if promo_gros.commande_utilisatrice_id:
                raise serializers.ValidationError({
                    'code_promo': 'Ce code promo a déjà été utilisé.'
                })
            from orders.utils import get_or_create_panier

            panier = get_or_create_panier(request, data.get('panier_id'))
            if (
                (promo_gros.client_id is not None and panier.client_id != promo_gros.client_id)
                or not promo_gros.est_valide_pour_panier(panier)
            ):
                raise serializers.ValidationError({
                    'code_promo': (
                        'Ce code ne s’applique plus : les familles ou quantités du panier '
                        'ne respectent pas les limites définies.'
                    )
                })
            data['promo_vente_gros_obj'] = promo_gros
            data['panier_obj'] = panier
            return data
        
        # 1. Chercher si c'est un prestataire actif
        try:
            from utilisateur.models import Prestataire
            prestataire = Prestataire.objects.get(code_promo__iexact=code, statut='actif')
            data['prestataire_obj'] = prestataire
            return data
        except Prestataire.DoesNotExist:
            pass
            
        # 2. Chercher si c'est un code promo admin
        try:
            promo_admin = CodePromoAdmin.objects.get(code__iexact=code, est_actif=True)
        except CodePromoAdmin.DoesNotExist:
            raise serializers.ValidationError({"code_promo": "Code promotionnel invalide ou inactif."})
            
        # Pour un code promo admin, l'utilisateur doit être connecté et avoir un profil client
        request = self.context.get('request')
        user = request.user if request else None
        if not user or not user.is_authenticated:
            raise serializers.ValidationError({"code_promo": "Vous devez être connecté pour utiliser ce code promo."})
            
        try:
            client = user.client
        except AttributeError:
            raise serializers.ValidationError({"code_promo": "Profil client introuvable."})
            
        # Vérifier si le client est dans la liste autorisée
        if not promo_admin.clients_autorises.filter(pk=client.pk).exists():
            raise serializers.ValidationError({"code_promo": "Vous n'êtes pas autorisé à utiliser ce code promo."})

        # Vérifier l'usage unique avec select_for_update pour éviter la race condition
        # entre la vérification et la création de la commande (double soumission simultanée)
        from django.db import transaction
        with transaction.atomic():
            from utilisateur.models import Client as ClientModel
            ClientModel.objects.select_for_update().get(pk=client.pk)
            if Commande.objects.filter(client=client, code_promo_utilise__iexact=code).exclude(statut='annulée').exists():
                raise serializers.ValidationError({"code_promo": "Vous avez déjà utilisé ce code promo."})

        data['promo_admin_obj'] = promo_admin
        return data


  
class CodePromoVenteGrosSerializer(serializers.ModelSerializer):
    panier_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    client_id = serializers.IntegerField(required=False, allow_null=True)

    class Meta:
        model = CodePromoVenteGros
        fields = [
            'id',
            'code',
            'panier_id',
            'client_id',
            'mode_remise',
            'montant_global',
            'montant_parfums',
            'montant_huiles',
            'montant_essences',
            'familles_autorisees',
            'min_parfums',
            'max_parfums',
            'min_huiles',
            'max_huiles',
            'min_essences_litres',
            'max_essences_litres',
            'est_actif',
            'commande_utilisatrice',
            'date_creation',
            'date_modification',
        ]
        read_only_fields = [
            'id',
            'commande_utilisatrice',
            'date_creation',
            'date_modification',
        ]
        extra_kwargs = {
            'code': {'required': False, 'allow_blank': True},
            'est_actif': {'required': False, 'default': True},
            'familles_autorisees': {'required': False},
        }

    def validate_familles_autorisees(self, value):
        if value in (None, []):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError('familles_autorisees doit être une liste.')
        valid = {'parfums', 'huiles', 'essences'}
        cleaned = []
        for item in value:
            if item not in valid:
                raise serializers.ValidationError(f"Famille invalide : {item}.")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    def validate_code(self, value):
        code = value.strip().upper()
        if not code:
            return code
        from utilisateur.models import Prestataire

        if (
            CodePromoAdmin.objects.filter(code__iexact=code).exists()
            or CodePromoVenteGros.objects.filter(code__iexact=code).exists()
            or Prestataire.objects.filter(code_promo__iexact=code).exists()
        ):
            raise serializers.ValidationError('Ce code est déjà utilisé.')
        return code

    def validate(self, attrs):
        panier_id = attrs.pop('panier_id', None)
        client_id = attrs.pop('client_id', None)

        panier = None
        resume = None
        if panier_id is not None:
            try:
                panier = Panier.objects.select_related('client').get(
                    pk=panier_id,
                    statut='actif',
                )
            except Panier.DoesNotExist as exc:
                raise serializers.ValidationError({
                    'panier_id': 'Panier actif introuvable.'
                }) from exc

            resume = resume_panier_vente_gros(panier)
            if not resume['exclusivement_gros']:
                raise serializers.ValidationError({
                    'panier_id': 'Le code ne peut être émis que pour un panier composé uniquement d’articles en gros.'
                })

        from utilisateur.models import Client

        client = None
        if client_id is not None:
            try:
                client = Client.objects.get(pk=client_id)
            except Client.DoesNotExist as exc:
                raise serializers.ValidationError({
                    'client_id': 'Client introuvable.'
                }) from exc
            if panier is not None and panier.client_id and panier.client_id != client.pk:
                raise serializers.ValidationError({
                    'client_id': 'Ce client ne correspond pas au client du panier fourni.'
                })
        elif panier is not None and panier.client_id:
            client = panier.client

        range_fields = {
            'parfums': ('min_parfums', 'max_parfums'),
            'huiles': ('min_huiles', 'max_huiles'),
            'essences': ('min_essences_litres', 'max_essences_litres'),
        }
        familles_from_input = attrs.get('familles_autorisees')
        if panier is not None:
            familles = [
                name for name, quantity in resume['quantites'].items() if quantity > 0
            ]
        elif familles_from_input:
            familles = familles_from_input
        else:
            familles = [
                famille
                for famille, (min_field, max_field) in range_fields.items()
                if attrs.get(min_field) is not None or attrs.get(max_field) is not None
            ]

        if not familles:
            raise serializers.ValidationError({
                'familles_autorisees': (
                    'Précisez au moins une famille autorisée (parfums, huiles ou essences) '
                    'avec ses quantités minimale et maximale, ou fournissez un panier_id.'
                )
            })

        for famille in familles:
            min_field, max_field = range_fields[famille]
            minimum = attrs.get(min_field)
            maximum = attrs.get(max_field)
            if minimum is None or maximum is None:
                raise serializers.ValidationError({
                    min_field: f"Définissez une quantité minimale et maximale pour la famille {famille}."
                })
            if minimum > maximum:
                raise serializers.ValidationError({
                    max_field: 'La quantité maximale doit être supérieure ou égale à la quantité minimale.'
                })
            if resume is not None:
                quantity = resume['quantites'][famille]
                if not minimum <= quantity <= maximum:
                    raise serializers.ValidationError({
                        min_field: (
                            f"Le panier contient {quantity} pour {famille}; "
                            f"la plage configurée est {minimum} à {maximum}."
                        )
                    })

        mode = attrs.get('mode_remise')
        if mode == 'globale':
            if attrs.get('montant_global', Decimal('0')) <= 0:
                raise serializers.ValidationError({
                    'montant_global': 'Indiquez un montant de remise global supérieur à zéro.'
                })
        else:
            if not any(
                attrs.get(field, Decimal('0')) > 0
                for field in ('montant_parfums', 'montant_huiles', 'montant_essences')
            ):
                raise serializers.ValidationError({
                    'mode_remise': 'Indiquez un montant positif pour au moins une famille.'
                })

        attrs['panier_source'] = panier
        attrs['client'] = client
        attrs['familles_autorisees'] = familles
        return attrs

    def create(self, validated_data):
        if not validated_data.get('code'):
            import secrets

            from utilisateur.models import Prestataire

            while True:
                candidate = f"GROS-{secrets.token_hex(4).upper()}"
                if (
                    not CodePromoAdmin.objects.filter(code__iexact=candidate).exists()
                    and not CodePromoVenteGros.objects.filter(
                        code__iexact=candidate
                    ).exists()
                    and not Prestataire.objects.filter(
                        code_promo__iexact=candidate
                    ).exists()
                ):
                    validated_data['code'] = candidate
                    break
        return super().create(validated_data)


class UserToClientRelatedField(serializers.PrimaryKeyRelatedField):
    def __init__(self, **kwargs):
        from utilisateur.models import User
        kwargs['queryset'] = User.objects.all()
        super().__init__(**kwargs)

    def to_representation(self, value):
        return value.user_id


class CodePromoAdminSerializer(serializers.ModelSerializer):
    clients_autorises = UserToClientRelatedField(many=True, required=False)

    class Meta:
        model = CodePromoAdmin
        fields = ['id', 'code', 'reduction_pourcentage', 'est_actif', 'clients_autorises', 'date_creation', 'date_modification']

    def validate_code(self, value):
        if value:
            code = value.strip().upper()
            from utilisateur.models import Prestataire
            if Prestataire.objects.filter(code_promo__iexact=code).exists():
                raise serializers.ValidationError("Ce code promo est déjà utilisé par un prestataire.")
            return code
        return value

    def validate_clients_autorises(self, users):
        clients = []
        for user in users:
            try:
                client = user.client
                clients.append(client)
            except AttributeError:
                from utilisateur.models import Client
                client = Client.objects.create(user=user)
                clients.append(client)
        return clients

    def validate(self, attrs):
        reduction = attrs.get('reduction_pourcentage', getattr(self.instance, 'reduction_pourcentage', Decimal('0')))
        from utilisateur.models import Boutique
        from django.db.models import Min
        
        boutiques_actives = Boutique.objects.filter(statut='actif')
        if boutiques_actives.exists():
            min_taux = boutiques_actives.aggregate(m=Min('taux_commission'))['m'] or Decimal('0')
            if reduction > min_taux:
                raise serializers.ValidationError({
                    "reduction_pourcentage": (
                        f"🚨 SÉCURITÉ FINANCIÈRE : Ce taux de réduction ({reduction}%) "
                        f"est supérieur au taux de commission boutique le plus bas ({min_taux}%). "
                        f"Vous risquez de perdre de l'argent sur les ventes multi-boutiques !"
                    )
                })
        return attrs



class CommandeLigneParfumSerializer(serializers.ModelSerializer):
    inspire_de = serializers.SerializerMethodField()
    boutique_id = serializers.SerializerMethodField()
    boutique_nom = serializers.SerializerMethodField()
    boutique_details = serializers.SerializerMethodField()

    class Meta:
        model = CommandeLigneParfum
        fields = [
            'id', 'parfum', 'nom_snapshot', 'inspire_de', 'quantite', 'vente_gros', 'prix_unitaire_snapshot',
            'remise_ligne', 'sous_total', 'boutique_id', 'boutique_nom', 'boutique_details'
        ]

    def get_inspire_de(self, obj):
        return obj.parfum.inspire_de if obj.parfum else ""

    def get_boutique_id(self, obj):
        return obj.parfum.boutique_id if obj.parfum and obj.parfum.boutique_id else None

    def get_boutique_nom(self, obj):
        return obj.parfum.boutique.nom if obj.parfum and obj.parfum.boutique else None

    def get_boutique_details(self, obj):
        if obj.parfum and obj.parfum.boutique:
            b = obj.parfum.boutique
            return {
                'id': b.id,
                'nom': b.nom,
                'telephone': b.telephone,
                'ville': b.ville,
                'statut': b.statut
            }
        return None


class CommandeLigneAccessoireSerializer(serializers.ModelSerializer):
    boutique_id = serializers.SerializerMethodField()
    boutique_nom = serializers.SerializerMethodField()
    boutique_details = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()

    class Meta:
        model = CommandeLigneAccessoire
        fields = [
            'id', 'accessoire', 'nom_snapshot', 'video', 'quantite', 'prix_unitaire_snapshot',
            'remise_ligne', 'sous_total', 'boutique_id', 'boutique_nom', 'boutique_details'
        ]

    def get_video(self, obj):
        from catalogue.serializers import get_image_url
        return get_image_url(self.context.get('request'), obj.accessoire.video) if obj.accessoire else None

    def get_boutique_id(self, obj):
        return obj.accessoire.boutique_id if obj.accessoire and obj.accessoire.boutique_id else None

    def get_boutique_nom(self, obj):
        return obj.accessoire.boutique.nom if obj.accessoire and obj.accessoire.boutique else None

    def get_boutique_details(self, obj):
        if obj.accessoire and obj.accessoire.boutique:
            b = obj.accessoire.boutique
            return {
                'id': b.id,
                'nom': b.nom,
                'telephone': b.telephone,
                'ville': b.ville,
                'statut': b.statut
            }
        return None


class CommandeProduitFiniEssenceSerializer(serializers.ModelSerializer):
    essence_nom = serializers.SerializerMethodField()
    essence_marque = serializers.SerializerMethodField()
    taille_ml = serializers.SerializerMethodField()
    prix_actuel = serializers.SerializerMethodField()
    prix_par_ml = serializers.SerializerMethodField()
    categorie = serializers.SerializerMethodField()
    detail_produit = serializers.SerializerMethodField()

    class Meta:
        model = CommandeProduitFiniEssence
        fields = [
            'id', 'produit_fini_essence', 'nom_snapshot', 'essence_nom', 'essence_marque',
            'taille_ml', 'categorie', 'prix_actuel', 'prix_par_ml', 'quantite', 'vente_gros',
            'prix_unitaire_snapshot', 'remise_ligne', 'sous_total', 'detail_produit'
        ]

    def get_essence_nom(self, obj):
        return obj.produit_fini_essence.essence.nom if obj.produit_fini_essence and obj.produit_fini_essence.essence else None

    def get_essence_marque(self, obj):
        return obj.produit_fini_essence.essence.marque if obj.produit_fini_essence and obj.produit_fini_essence.essence else None

    def get_taille_ml(self, obj):
        return obj.produit_fini_essence.taille_ml if obj.produit_fini_essence else None

    def get_prix_actuel(self, obj):
        if obj.produit_fini_essence:
            return str(obj.produit_fini_essence.prix_actuel)
        return None

    def get_prix_par_ml(self, obj):
        if obj.produit_fini_essence:
            return str(obj.produit_fini_essence.prix_par_ml)
        return None

    def get_categorie(self, obj):
        if obj.produit_fini_essence and obj.produit_fini_essence.essence:
            return obj.produit_fini_essence.essence.categorie
        return None

    def get_detail_produit(self, obj):
        if not obj.produit_fini_essence:
            return None

        produit = obj.produit_fini_essence
        essence = produit.essence
        from catalogue.serializers import get_image_url
        return {
            'id': produit.id,
            'nom': produit.essence.nom if essence else None,
            'marque': essence.marque if essence else None,
            'image_principale': get_image_url(self.context.get('request'), essence.image_principale) if essence else None,
            'taille_ml': produit.taille_ml,
            'prix': str(produit.prix),
            'prix_promotionnel': str(produit.prix_promotionnel) if produit.prix_promotionnel is not None else None,
            'prix_actuel': str(produit.prix_actuel),
            'prix_par_ml': str(produit.prix_par_ml),
            'categorie': essence.categorie if essence else None,
            'code_reference': essence.code_reference if essence else None,
            'actif': produit.actif,
        }


class CommandeLigneFormatGrosEssenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = CommandeLigneFormatGrosEssence
        fields = ['id', 'format_gros', 'nom_snapshot', 'volume_ml_snapshot', 'quantite', 'prix_unitaire_snapshot', 'sous_total']


class CommandeLigneParfumPersoSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='parfum_personnalise.nom', read_only=True)
    composition = ParfumPersoDetailSerializer(source='parfum_personnalise', read_only=True)

    class Meta:
        model = CommandeLigneParfumPerso
        fields = [
            'id', 'parfum_personnalise', 'nom', 'composition', 'couleur', 'nom_sur_flacon',
            'quantite', 'prix_snapshot', 'sous_total',
            'statut_laboratoire', 'note_laboratoire'
        ]



class CommandeLigneEssencePersonnaliseeSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='essence_personnalise.nom', read_only=True)

    class Meta:
        model = CommandeLigneEssencePersonnalisee
        fields = ['id', 'essence_personnalise', 'nom', 'quantite', 'prix_snapshot', 'sous_total', 'statut_laboratoire', 'note_laboratoire']


class FactureCommandeSerializer(serializers.ModelSerializer):
    """Informations simplifiées de la commande et du client rattachés à la facture."""
    client_id = serializers.IntegerField(source='client.id', read_only=True, default=None)
    client_email = serializers.CharField(source='client.user.email', read_only=True, default=None)
    client_nom_complet = serializers.SerializerMethodField()
    client_telephone = serializers.CharField(source='client.user.telephone', read_only=True, default=None)
    detail_url = serializers.SerializerMethodField()

    class Meta:
        model = Commande
        fields = [
            'id', 'numero_commande', 'total_ttc', 'statut', 
            'statut_paiement', 'statut_livraison', 'date_creation',
            'client_id', 'client_email', 'client_nom_complet', 'client_telephone',
            'livraison_nom_complet', 'livraison_telephone',
            'detail_url'
        ]

    def get_client_nom_complet(self, obj):
        if obj.client and obj.client.user:
            return obj.client.user.get_full_name() or obj.client.user.email
        return obj.livraison_nom_complet or ''

    def get_detail_url(self, obj):
        request = self.context.get('request')
        path = f"/api/v1/orders/commandes/{obj.numero_commande}/"
        if request:
            return request.build_absolute_uri(path)
        return path


class FactureSerializer(serializers.ModelSerializer):
    montant_total = serializers.DecimalField(source='commande.total_ttc', max_digits=10, decimal_places=2, read_only=True, default=None)

    class Meta:
        model = Facture
        fields = ['id', 'numero_facture', 'date_emission', 'envoye_par_email', 'email_envoye_a', 'fichier_pdf', 'montant_total']


class AdminFactureSerializer(serializers.ModelSerializer):
    """Serializer complet pour l'administration des factures."""
    montant_total = serializers.DecimalField(source='commande.total_ttc', max_digits=10, decimal_places=2, read_only=True, default=None)
    commande = FactureCommandeSerializer(read_only=True)

    class Meta:
        model = Facture
        fields = [
            'id', 'numero_facture', 'date_emission', 'envoye_par_email',
            'email_envoye_a', 'fichier_pdf', 'montant_total', 'commande'
        ]



# ============================================================
# SERIALIZERS LIGNES COMMANDE DIFFUSEURS
# ============================================================
class CommandeLigneDiffuseurParfumSerializer(serializers.ModelSerializer):
    nom = serializers.CharField(source='nom_snapshot', read_only=True)
    image = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()

    class Meta:
        model = CommandeLigneDiffuseurParfum
        fields = ['id', 'diffuseur', 'nom', 'image', 'video', 'quantite', 'prix_unitaire_snapshot', 'sous_total']

    def get_image(self, obj):
        request = self.context.get('request')
        if obj.diffuseur and obj.diffuseur.image_principale:
            return request.build_absolute_uri(obj.diffuseur.image_principale.url) if request else obj.diffuseur.image_principale.url
        return None

    def get_video(self, obj):
        from catalogue.serializers import get_image_url
        return get_image_url(self.context.get('request'), obj.diffuseur.video) if obj.diffuseur else None


class CommandeSerializer(serializers.ModelSerializer):
    lignes_parfums = CommandeLigneParfumSerializer(many=True, read_only=True)
    lignes_accessoires = CommandeLigneAccessoireSerializer(many=True, read_only=True)
    lignes_produit_fini_essence = CommandeProduitFiniEssenceSerializer(many=True, read_only=True)
    lignes_parfums_perso = CommandeLigneParfumPersoSerializer(many=True, read_only=True)
    lignes_essence_personnalisee = CommandeLigneEssencePersonnaliseeSerializer(many=True, read_only=True)
    lignes_diffuseurs = CommandeLigneDiffuseurParfumSerializer(many=True, read_only=True)
    lignes_formats_gros_essence = CommandeLigneFormatGrosEssenceSerializer(many=True, read_only=True)
    facture = FactureSerializer(read_only=True)
    
    client_email = serializers.CharField(source='client.user.email', read_only=True)
    livreur_nom = serializers.SerializerMethodField()
    vendeur_nom = serializers.SerializerMethodField()
    prestataire_code = serializers.CharField(source='prestataire.code_promo', read_only=True)
    boutiques_fournisseurs = serializers.SerializerMethodField()
    
    class Meta:
        model = Commande
        fields = [
            'id', 'numero_commande', 'client', 'client_email', 'vendeur', 'vendeur_nom', 'prestataire', 'prestataire_code',
            'livreur', 'livreur_nom', 'statut', 'statut_livraison', 'statut_paiement',
            'sous_total', 'remise_code_promo', 'code_promo_utilise', 'frais_livraison',
            'total_ttc', 'commission_montant', 'commission_statut',
            'livraison_nom_complet', 'livraison_quartier', 'livraison_ville', 'livraison_telephone',
            'date_livraison_estimee', 'date_livraison_reelle', 'note_client', 'note_interne',
            'motif_echec_livraison', 'date_creation', 'date_modification',
            'boutiques_fournisseurs',
            'lignes_parfums', 'lignes_accessoires', 'lignes_produit_fini_essence',
            'lignes_parfums_perso', 'lignes_essence_personnalisee',
            'lignes_diffuseurs', 'lignes_formats_gros_essence', 'facture'
        ]

    def get_vendeur_nom(self, obj):
        if obj.vendeur:
            return obj.vendeur.get_full_name() or obj.vendeur.email or obj.vendeur.username
        return None

    def get_livreur_nom(self, obj):
        if obj.livreur:
            return f"{obj.livreur.nom} {obj.livreur.prenom}"
        return None

    def get_boutiques_fournisseurs(self, obj):
        """
        Retourne la liste des boutiques ayant fourni au moins un produit dans cette commande,
        avec les montants des ventes associés si déjà calculés.
        """
        boutiques_dict = {}

        # 1. Indexer les enregistrements VenteBoutique rattachés s'ils existent
        ventes_by_boutique = {}
        if hasattr(obj, 'ventes_boutiques'):
            for v in obj.ventes_boutiques.all():
                ventes_by_boutique[v.boutique_id] = v

        def add_boutique(b):
            if not b or b.id in boutiques_dict:
                return
            v = ventes_by_boutique.get(b.id)
            boutiques_dict[b.id] = {
                'id': b.id,
                'nom': b.nom,
                'telephone': b.telephone,
                'ville': b.ville,
                'statut': b.statut,
                'montant_brut': str(v.montant_brut) if v else None,
                'montant_commission_admin': str(v.montant_commission_admin) if v else None,
                'montant_net_boutique': str(v.montant_net_boutique) if v else None,
            }

        # 2. Inspecter les Parfums
        for ligne in obj.lignes_parfums.all():
            if ligne.parfum and ligne.parfum.boutique:
                add_boutique(ligne.parfum.boutique)

        # 3. Inspecter les Accessoires
        for ligne in obj.lignes_accessoires.all():
            if ligne.accessoire and ligne.accessoire.boutique:
                add_boutique(ligne.accessoire.boutique)

        return list(boutiques_dict.values())


class CompositionDirecteLigneSerializer(serializers.Serializer):
    lot_essence_id = serializers.IntegerField(required=True)
    quantite_ml = serializers.DecimalField(max_digits=8, decimal_places=3, min_value=Decimal('0.1'))


class CommanderCompositionDirecteSerializer(serializers.Serializer):
    panier_id = serializers.IntegerField(required=False, allow_null=True)
    quantite = serializers.IntegerField(required=False, default=1, min_value=1)
    nom = serializers.CharField(required=False, allow_blank=True, max_length=200, default='')
    couleur = serializers.CharField(required=False, allow_blank=True, max_length=50, default='')
    nom_sur_flacon = serializers.CharField(required=False, allow_blank=True, max_length=150, default='')
    note_client = serializers.CharField(required=False, allow_blank=True, default='')
    flacon_id = serializers.IntegerField(required=True)
    lignes = CompositionDirecteLigneSerializer(many=True, required=True)

    def validate(self, data):
        flacon_id = data.get('flacon_id')
        quantite = data.get('quantite')
        lignes_data = data.get('lignes')
        
        # 1. Valider Flacon
        from catalogue.models import Flacon
        try:
            flacon = Flacon.objects.get(id=flacon_id, actif=True)
        except Flacon.DoesNotExist:
            raise serializers.ValidationError({"flacon_id": "Le flacon sélectionné n'existe pas ou n'est pas actif."})
            
        if flacon.stock_quantite < quantite:
            raise serializers.ValidationError({"flacon_id": f"Stock de flacon insuffisant. Disponible : {flacon.stock_quantite}."})
            
        # 2. Valider les lots d'essences et les stocks
        from catalogue.models import LotEssence, Essence
        lot_ids = [ligne['lot_essence_id'] for ligne in lignes_data]
        lots = LotEssence.objects.filter(id__in=lot_ids, actif=True).select_related('essence')
        lots_dict = {lot.id: lot for lot in lots}
        
        # Résolution de secours pour les ID d'Essence transmises à la place des ID de LotEssence
        missing_ids = set(lot_ids) - set(lots_dict.keys())
        if missing_ids:
            essences = Essence.objects.filter(id__in=missing_ids)
            for essence in essences:
                active_lot = LotEssence.objects.filter(essence=essence, actif=True).select_related('essence').first()
                if active_lot:
                    lots_dict[essence.id] = active_lot
        
        errors = {}
        total_volume_essences = Decimal('0')
        validated_lignes = []
        
        for idx, ligne in enumerate(lignes_data):
            l_id = ligne['lot_essence_id']
            qty = Decimal(str(ligne['quantite_ml']))
            
            if l_id not in lots_dict:
                errors[f'lignes[{idx}].lot_essence_id'] = f"Ce lot ou essence #{l_id} n'existe pas ou n'a pas de lot actif en stock."
                continue
                
            lot = lots_dict[l_id]
            if lot.stock_ml < qty:
                errors[f'lignes[{idx}].quantite_ml'] = f"Stock d'essence insuffisant pour {lot.essence.nom}. Disponible : {lot.stock_ml}ml."
                continue
                
            total_volume_essences += qty
            validated_lignes.append((lot, qty))
            
        if errors:
            raise serializers.ValidationError(errors)
            
        # 3. Règle des 45%
        contenance_flacon = Decimal(str(flacon.contenance_ml))
        volume_max_autorise = contenance_flacon * Decimal('0.45')
        if total_volume_essences > volume_max_autorise:
            raise serializers.ValidationError({
                "lignes": f"Le volume total d'essences ({total_volume_essences} ml) dépasse la limite autorisée de 45% pour le flacon sélectionné ({volume_max_autorise} ml max)."
            })
            
        data['flacon_obj'] = flacon
        data['validated_lignes'] = validated_lignes
        return data

    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user if request else None
        
        flacon = validated_data['flacon_obj']
        nom = validated_data.get('nom') or f"Composition LIA"
        couleur = validated_data.get('couleur', '')
        nom_sur_flacon = validated_data.get('nom_sur_flacon', '')
        note_client = validated_data.get('note_client', '')
        
        client = None
        if user and user.is_authenticated:
            try:
                client = user.client
            except AttributeError:
                pass
                
        # Le parfum est enregistré au compte du client s'il est connecté,
        # sinon il reste anonyme (commande invitée depuis l'atelier).
        enregistre = client is not None

        with transaction.atomic():
            parfum_perso = ParfumPersonnalise.objects.create(
                client=client,
                flacon=flacon,
                nom=nom,
                couleur=couleur,
                nom_sur_flacon=nom_sur_flacon,
                description=note_client,
                prix_essences=Decimal('0'),
                prix_flacon_snapshot=flacon.prix_unitaire,
                prix_total=flacon.prix_unitaire,
                statut='validé',
                enregistre=enregistre
            )
            
            # Ajouter les lignes
            for lot, quantite_ml in validated_data['validated_lignes']:
                ParfumPersonnaliseLigne.objects.create(
                    parfum_personnalise=parfum_perso,
                    essence=lot,
                    quantite_ml=quantite_ml,
                    prix_par_ml_snapshot=lot.essence.prix_par_ml,
                    prix_ligne=lot.essence.prix_par_ml * quantite_ml
                )
            
            # Recalculer
            parfum_perso.recalculer_prix()
            
        validated_data['parfum_perso_obj'] = parfum_perso
        return parfum_perso


class PasserCommandeSerializer(serializers.Serializer):
    panier_id = serializers.IntegerField(required=False, allow_null=True)
    livraison_nom_complet = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    livraison_quartier = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    livraison_ville = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    livraison_telephone = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    note_client = serializers.CharField(required=False, allow_blank=True, default='')
    client_telephone = serializers.CharField(required=False, allow_blank=True, default='')

    def validate(self, data):
        request = self.context.get('request')
        panier_id = data.get('panier_id')
        
        # Récupérer le panier actif
        from orders.utils import get_or_create_panier
        panier = get_or_create_panier(request, panier_id)

        promo_gros = CodePromoVenteGros.objects.filter(
            code__iexact=panier.code_promo_applique
        ).first() if panier.code_promo_applique else None
        if promo_gros:
            if not promo_gros.est_valide_pour_panier(panier):
                raise serializers.ValidationError({
                    'code_promo_applique': (
                        'Le code de vente en gros n’est plus valide pour les quantités '
                        'actuelles de ce panier.'
                    )
                })
            panier.recalculer_total()
            if panier.code_promo_applique.casefold() != promo_gros.code.casefold():
                raise serializers.ValidationError({
                    'code_promo_applique': (
                        'Le code de vente en gros n’est plus valide pour les quantités '
                        'actuelles de ce panier.'
                    )
                })
            panier.remise_montant = promo_gros.calculer_remise_panier(panier)
            panier.remise_pourcentage = Decimal('0')
            panier.total = panier.sous_total - panier.remise_montant + panier.frais_livraison
            panier.save(update_fields=[
                'remise_montant',
                'remise_pourcentage',
                'total',
            ])
        
        # Vérifier si le panier est vide
        has_items = (
            panier.lignes_parfums.exists() or
            panier.lignes_accessoires.exists() or
            panier.lignes_produit_fini_essence.exists() or
            panier.lignes_parfums_perso.exists() or
            panier.lignes_essence_personnalisee.exists() or
            panier.lignes_diffuseurs.exists()
            or panier.lignes_formats_gros_essence.exists()
        )
        if not has_items:
            raise serializers.ValidationError({"detail": "Le panier est vide."})

        config = VenteGrosConfig.get_solo()
        gross_perfumes = sum(line.quantite for line in panier.lignes_parfums.filter(vente_gros=True))
        gross_oils = sum(line.quantite for line in panier.lignes_produit_fini_essence.filter(vente_gros=True))
        gross_essence_ml = sum(
            line.quantite * line.format_gros.volume_ml
            for line in panier.lignes_formats_gros_essence.select_related('format_gros')
        )
        has_wholesale = bool(gross_perfumes or gross_oils or gross_essence_ml)
        eligibility_errors = []
        wholesale_products = [
            *(
                ('parfum', line.parfum)
                for line in panier.lignes_parfums.filter(vente_gros=True).select_related(
                    'parfum__categorie'
                )
            ),
            *(
                ('huile', line.produit_fini_essence)
                for line in panier.lignes_produit_fini_essence.filter(
                    vente_gros=True
                ).select_related('produit_fini_essence__essence')
            ),
            *(
                ('format_essence', line.format_gros)
                for line in panier.lignes_formats_gros_essence.select_related(
                    'format_gros__essence'
                )
            ),
        ]
        for kind, product in wholesale_products:
            error = erreur_eligibilite_vente_gros(kind, product)
            if error:
                eligibility_errors.append(
                    f"{product} : {next(iter(error.values()))}"
                )
        if eligibility_errors:
            raise serializers.ValidationError({'vente_gros': eligibility_errors})

        has_simple = (
            panier.lignes_parfums.filter(vente_gros=False).exists()
            or panier.lignes_produit_fini_essence.filter(vente_gros=False).exists()
            or panier.lignes_accessoires.exists()
            or panier.lignes_parfums_perso.exists()
            or panier.lignes_essence_personnalisee.exists()
            or panier.lignes_diffuseurs.exists()
        )
        if has_wholesale and has_simple and not config.autoriser_panier_mixte:
            raise serializers.ValidationError({
                'panier': 'Le panier mixte (achats simples et gros) est désactivé. Séparez ces achats en deux commandes.'
            })
        minima = {}
        if gross_perfumes and config.minimum_parfums and gross_perfumes < config.minimum_parfums:
            minima['parfums'] = f"Minimum de gros : {config.minimum_parfums} parfums; panier actuel : {gross_perfumes}."
        if gross_oils and config.minimum_huiles and gross_oils < config.minimum_huiles:
            minima['huiles'] = f"Minimum de gros : {config.minimum_huiles} flacons au total, tous formats et toutes huiles confondus; panier actuel : {gross_oils}."
        if gross_essence_ml and config.minimum_essences_ml and gross_essence_ml < config.minimum_essences_ml:
            minima['essences'] = f"Minimum de gros : {config.minimum_essences_ml} ml d’essences au total; panier actuel : {gross_essence_ml} ml."
        if minima:
            raise serializers.ValidationError({'minimums_vente_gros': minima})
        
        user = request.user
        is_auth = user and user.is_authenticated
        
        # Auto-populate livraison_nom_complet from user if not provided
        if not data.get('livraison_nom_complet', '').strip():
            if is_auth:
                full_name = f"{user.first_name} {user.last_name}".strip()
                if full_name:
                    data['livraison_nom_complet'] = full_name
        
        # Auto-populate livraison_telephone from user if not provided
        if not data.get('livraison_telephone', '').strip():
            if is_auth:
                if getattr(user, 'telephone', None):
                    data['livraison_telephone'] = user.telephone
            
        data['panier_obj'] = panier
        return data

    def create(self, validated_data):
        request = self.context.get('request')
        panier = validated_data['panier_obj']
        
        user = request.user
        client = None
        
        if user and user.is_authenticated:
            try:
                client = user.client
            except AttributeError:
                raise serializers.ValidationError({"detail": "Profil client introuvable."})
        else:
            # Commande invité : pas d'association à un compte client sans authentification.
            # Ne pas chercher un client par numéro de téléphone — cela permettrait
            # à n'importe qui de rattacher une commande à un compte existant (usurpation).
            client = None
            
        with transaction.atomic():
            promo_gros = None
            if panier.code_promo_applique:
                promo_gros = CodePromoVenteGros.objects.select_for_update().filter(
                    code__iexact=panier.code_promo_applique
                ).first()
                if promo_gros and not promo_gros.est_valide_pour_panier(panier):
                    raise serializers.ValidationError({
                        'code_promo_applique': 'Ce code de vente en gros a déjà été utilisé ou n’est plus valide.'
                    })

            # Créer la commande
            commande = Commande.objects.create(
                client=client,
                prestataire=panier.prestataire,
                panier=panier,
                code_promo_utilise=panier.code_promo_applique,
                frais_livraison=panier.frais_livraison,
                sous_total=panier.sous_total,
                remise_code_promo=panier.remise_montant,
                total_ttc=panier.total,
                livraison_nom_complet=validated_data['livraison_nom_complet'],
                livraison_quartier=validated_data.get('livraison_quartier', ''),
                livraison_ville=validated_data.get('livraison_ville', ''),
                livraison_telephone=validated_data['livraison_telephone'],
                note_client=validated_data.get('note_client', ''),
                statut='en_attente',
                statut_livraison='en_attente_affectation',
                statut_paiement='en_attente',
                commission_statut='non_versée'
            )
            
            # Copier les lignes de parfum
            for ligne in panier.lignes_parfums.all():
                CommandeLigneParfum.objects.create(
                    commande=commande,
                    parfum=ligne.parfum,
                    nom_snapshot=ligne.parfum.nom,
                    quantite=ligne.quantite,
                    prix_unitaire_snapshot=ligne.prix_unitaire_snapshot,
                    vente_gros=ligne.vente_gros,
                    remise_ligne=Decimal('0'),
                    sous_total=ligne.sous_total
                )
                
            # Copier les lignes d'accessoires
            for ligne in panier.lignes_accessoires.all():
                CommandeLigneAccessoire.objects.create(
                    commande=commande,
                    accessoire=ligne.accessoire,
                    nom_snapshot=ligne.accessoire.nom,
                    quantite=ligne.quantite,
                    prix_unitaire_snapshot=ligne.prix_unitaire_snapshot,
                    remise_ligne=Decimal('0'),
                    sous_total=ligne.sous_total
                )
                
            # Copier les lignes de produits finis d'essences
            for ligne in panier.lignes_produit_fini_essence.all():
                CommandeProduitFiniEssence.objects.create(
                    commande=commande,
                    produit_fini_essence=ligne.produit_fini_essence,
                    nom_snapshot=ligne.produit_fini_essence.essence.nom,
                    quantite=ligne.quantite,
                    prix_unitaire_snapshot=ligne.prix_unitaire_snapshot,
                    vente_gros=ligne.vente_gros,
                    remise_ligne=Decimal('0'),
                    sous_total=ligne.sous_total
                )

            for ligne in panier.lignes_formats_gros_essence.select_related('format_gros__essence'):
                CommandeLigneFormatGrosEssence.objects.create(
                    commande=commande,
                    format_gros=ligne.format_gros,
                    nom_snapshot=f"{ligne.format_gros.essence.nom_complet} - {ligne.format_gros.nom}",
                    volume_ml_snapshot=ligne.format_gros.volume_ml,
                    quantite=ligne.quantite,
                    prix_unitaire_snapshot=ligne.prix_unitaire_snapshot,
                    sous_total=ligne.sous_total,
                )
                
            # Copier les lignes de parfums personnalisés
            for ligne in panier.lignes_parfums_perso.all():
                CommandeLigneParfumPerso.objects.create(
                    commande=commande,
                    parfum_personnalise=ligne.parfum_personnalise,
                    quantite=ligne.quantite,
                    prix_snapshot=ligne.prix_calcule,
                    sous_total=ligne.sous_total,
                    couleur=ligne.couleur or (ligne.parfum_personnalise.couleur if ligne.parfum_personnalise else ''),
                    nom_sur_flacon=ligne.nom_sur_flacon or (ligne.parfum_personnalise.nom_sur_flacon if ligne.parfum_personnalise else ''),
                    statut_laboratoire='en_attente'
                )
                
            # Copier les lignes d'essences personnalisées
            for ligne in panier.lignes_essence_personnalisee.all():
                CommandeLigneEssencePersonnalisee.objects.create(
                    commande=commande,
                    essence_personnalise=ligne.essence_personnalisee,
                    quantite=ligne.quantite,
                    prix_snapshot=ligne.prix_calcule,
                    sous_total=ligne.sous_total,
                    statut_laboratoire='en_attente'
                )
                
            # Copier les lignes de diffuseurs
            for ligne in panier.lignes_diffuseurs.all():
                CommandeLigneDiffuseurParfum.objects.create(
                    commande=commande,
                    diffuseur=ligne.diffuseur,
                    nom_snapshot=ligne.diffuseur.nom,
                    quantite=ligne.quantite,
                    prix_unitaire_snapshot=ligne.prix_calcule,
                    remise_ligne=Decimal('0'),
                    sous_total=ligne.sous_total
                )

            if promo_gros:
                promo_gros.commande_utilisatrice = commande
                promo_gros.save(update_fields=[
                    'commande_utilisatrice',
                    'date_modification',
                ])

            # Forcer le premier calcul exact
            commande.recalculer_commande()
            commande.save()
            
            # Convertir le panier
            panier.statut = 'converti'
            panier.save()

            return commande



class AjouterDiffuseurParfumSerializer(serializers.Serializer):
    diffuseur_id = serializers.IntegerField()
    quantite = serializers.IntegerField(min_value=1, default=1)
    panier_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, data):
        from catalogue.models import DiffuseurParfum
        try:
            diffuseur = DiffuseurParfum.objects.get(id=data['diffuseur_id'])
        except DiffuseurParfum.DoesNotExist:
            raise serializers.ValidationError({"diffuseur_id": "Diffuseur introuvable."})

        if not diffuseur.actif:
            raise serializers.ValidationError({"diffuseur_id": "Ce diffuseur n'est pas actif."})

        if diffuseur.stock_quantite < data['quantite']:
            raise serializers.ValidationError({"quantite": f"Stock insuffisant. Seulement {diffuseur.stock_quantite} disponibles."})

        data['diffuseur_obj'] = diffuseur
        return data


class PasserCommandeCompositionDirecteSerializer(serializers.Serializer):
    flacon_id = serializers.IntegerField(required=True)
    lignes = CompositionDirecteLigneSerializer(many=True, required=True)
    quantite = serializers.IntegerField(required=False, default=1, min_value=1)
    nom = serializers.CharField(required=False, allow_blank=True, max_length=200, default='')
    couleur = serializers.CharField(required=False, allow_blank=True, max_length=50, default='')
    nom_sur_flacon = serializers.CharField(required=False, allow_blank=True, max_length=150, default='')
    note_client = serializers.CharField(required=False, allow_blank=True, default='')
    livraison_nom_complet = serializers.CharField(required=False, allow_blank=True, default='')
    livraison_quartier = serializers.CharField(required=False, allow_blank=True, default='')
    livraison_ville = serializers.CharField(required=False, allow_blank=True, default='')
    livraison_telephone = serializers.CharField(required=False, allow_blank=True, default='')
    code_promo = serializers.CharField(required=False, allow_blank=True, default='')
    client_telephone = serializers.CharField(required=False, allow_blank=True, default='')
    enregistre = serializers.BooleanField(required=False, default=None, allow_null=True)

    def validate(self, data):
        flacon_id = data.get('flacon_id')
        quantite = data.get('quantite', 1)
        lignes_data = data.get('lignes')

        # 1. Valider Flacon
        from catalogue.models import Flacon
        try:
            flacon = Flacon.objects.get(id=flacon_id, actif=True)
        except Flacon.DoesNotExist:
            raise serializers.ValidationError({"flacon_id": "Le flacon sélectionné n'existe pas ou n'est pas actif."})

        if flacon.stock_quantite < quantite:
            raise serializers.ValidationError({"flacon_id": f"Stock de flacon insuffisant. Disponible : {flacon.stock_quantite}."})

        # 2. Valider les lots d'essences et les stocks
        from catalogue.models import LotEssence, Essence
        lot_ids = [ligne['lot_essence_id'] for ligne in lignes_data]
        lots = LotEssence.objects.filter(id__in=lot_ids, actif=True).select_related('essence')
        lots_dict = {lot.id: lot for lot in lots}

        # Résolution de secours pour les ID d'Essence transmises à la place des ID de LotEssence
        missing_ids = set(lot_ids) - set(lots_dict.keys())
        if missing_ids:
            essences = Essence.objects.filter(id__in=missing_ids)
            for essence in essences:
                active_lot = LotEssence.objects.filter(essence=essence, actif=True).select_related('essence').first()
                if active_lot:
                    lots_dict[essence.id] = active_lot

        errors = {}
        total_volume_essences = Decimal('0')
        validated_lignes = []

        for idx, ligne in enumerate(lignes_data):
            l_id = ligne['lot_essence_id']
            qty = Decimal(str(ligne['quantite_ml']))

            if l_id not in lots_dict:
                errors[f'lignes[{idx}].lot_essence_id'] = f"Ce lot ou essence #{l_id} n'existe pas ou n'a pas de lot actif en stock."
                continue

            lot = lots_dict[l_id]
            if lot.stock_ml < qty * Decimal(str(quantite)):
                errors[f'lignes[{idx}].quantite_ml'] = f"Stock d'essence insuffisant pour {lot.essence.nom}. Disponible : {lot.stock_ml}ml."
                continue

            total_volume_essences += qty
            validated_lignes.append((lot, qty))

        if errors:
            raise serializers.ValidationError(errors)

        # 3. Règle des 45%
        contenance_flacon = Decimal(str(flacon.contenance_ml))
        volume_max_autorise = contenance_flacon * Decimal('0.45')
        if total_volume_essences > volume_max_autorise:
            raise serializers.ValidationError({
                "lignes": f"Le volume total d'essences ({total_volume_essences} ml) dépasse la limite autorisée de 45% pour le flacon sélectionné ({volume_max_autorise} ml max)."
            })

        # 4. Valider le code promo si fourni
        code_promo = data.get('code_promo', '').strip()
        if code_promo:
            try:
                from utilisateur.models import Prestataire
                prestataire = Prestataire.objects.get(code_promo__iexact=code_promo, statut='actif')
                data['prestataire_obj'] = prestataire
            except Prestataire.DoesNotExist:
                try:
                    promo_admin = CodePromoAdmin.objects.get(code__iexact=code_promo, est_actif=True)
                    data['promo_admin_obj'] = promo_admin
                except CodePromoAdmin.DoesNotExist:
                    raise serializers.ValidationError({"code_promo": "Code promotionnel invalide ou inactif."})

        request = self.context.get('request')
        user = request.user if request else None
        is_auth = user and user.is_authenticated

        # Auto-remplissage des coordonnées depuis le profil si connecté
        if not data.get('livraison_nom_complet', '').strip():
            if is_auth:
                full_name = f"{user.first_name} {user.last_name}".strip()
                if full_name:
                    data['livraison_nom_complet'] = full_name

        if not data.get('livraison_telephone', '').strip():
            if is_auth and getattr(user, 'telephone', None):
                data['livraison_telephone'] = user.telephone

        data['flacon_obj'] = flacon
        data['validated_lignes'] = validated_lignes
        return data

    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user if request else None
        client = None

        if user and user.is_authenticated:
            try:
                client = user.client
            except AttributeError:
                pass
        else:
            # Commande invité : pas d'association à un compte client sans authentification.
            # Ne pas chercher un client par numéro de téléphone — cela permettrait
            # à n'importe qui de rattacher une commande à un compte existant (usurpation).
            client = None

        flacon = validated_data['flacon_obj']
        nom = validated_data.get('nom', '').strip() or "Création Sur Mesure Express"
        couleur = validated_data.get('couleur', '')
        nom_sur_flacon = validated_data.get('nom_sur_flacon', '')
        note_client = validated_data.get('note_client', '')
        quantite = validated_data.get('quantite', 1)

        # Résoudre la valeur de 'enregistre':
        # - Si explicitement fourni par l'appelant, on respecte ce choix
        # - Sinon, on enregistre automatiquement si l'utilisateur est connecté
        enregistre_input = validated_data.get('enregistre')  # None = non fourni
        if enregistre_input is None:
            enregistre = client is not None
        else:
            # Si l'utilisateur est anonyme, on ne peut pas enregistrer
            enregistre = bool(enregistre_input) and client is not None

        with transaction.atomic():
            # 1. Créer le parfum personnalisé
            parfum_perso = ParfumPersonnalise.objects.create(
                client=client,
                flacon=flacon,
                nom=nom,
                couleur=couleur,
                nom_sur_flacon=nom_sur_flacon,
                description=note_client,
                prix_essences=Decimal('0'),
                prix_flacon_snapshot=flacon.prix_unitaire,
                prix_total=flacon.prix_unitaire,
                statut='validé',
                enregistre=enregistre
            )

            for lot, quantite_ml in validated_data['validated_lignes']:
                ParfumPersonnaliseLigne.objects.create(
                    parfum_personnalise=parfum_perso,
                    essence=lot,
                    quantite_ml=quantite_ml,
                    prix_par_ml_snapshot=lot.essence.prix_par_ml,
                    prix_ligne=lot.essence.prix_par_ml * quantite_ml
                )

            parfum_perso.recalculer_prix()

            # 2. Créer un panier éphémère totalement isolé
            code_promo = validated_data.get('code_promo', '').strip()
            prestataire = validated_data.get('prestataire_obj')
            promo_admin = validated_data.get('promo_admin_obj')

            panier_ephemere = Panier.objects.create(
                client=client,
                code_promo_applique=code_promo,
                prestataire=prestataire,
                statut='converti'
            )

            if prestataire:
                panier_ephemere.remise_pourcentage = prestataire.reduction_client_pourcentage
            elif promo_admin:
                panier_ephemere.remise_pourcentage = promo_admin.reduction_pourcentage

            PanierLigneParfumPerso.objects.create(
                panier=panier_ephemere,
                parfum_personnalise=parfum_perso,
                prix_calcule=parfum_perso.prix_total,
                quantite=quantite,
                sous_total=parfum_perso.prix_total * quantite,
                couleur=couleur,
                nom_sur_flacon=nom_sur_flacon,
                note_client=note_client
            )
            panier_ephemere.recalculer_total()

            # 3. Créer la commande ferme rattachée à ce panier éphémère
            commande = Commande.objects.create(
                client=client,
                prestataire=panier_ephemere.prestataire,
                panier=panier_ephemere,
                code_promo_utilise=panier_ephemere.code_promo_applique,
                frais_livraison=panier_ephemere.frais_livraison,
                sous_total=panier_ephemere.sous_total,
                remise_code_promo=panier_ephemere.remise_montant,
                total_ttc=panier_ephemere.total,
                livraison_nom_complet=validated_data.get('livraison_nom_complet', ''),
                livraison_quartier=validated_data.get('livraison_quartier', ''),
                livraison_ville=validated_data.get('livraison_ville', ''),
                livraison_telephone=validated_data.get('livraison_telephone', ''),
                note_client=note_client,
                statut='en_attente',
                statut_livraison='en_attente_affectation',
                statut_paiement='en_attente',
                commission_statut='non_versée'
            )

            CommandeLigneParfumPerso.objects.create(
                commande=commande,
                parfum_personnalise=parfum_perso,
                quantite=quantite,
                prix_snapshot=parfum_perso.prix_total,
                sous_total=parfum_perso.prix_total * quantite,
                couleur=couleur,
                nom_sur_flacon=nom_sur_flacon,
                statut_laboratoire='en_attente'
            )

            commande.recalculer_commande()
            commande.save()

            return commande

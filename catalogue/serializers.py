# serializers.py
from decimal import Decimal
import json
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field
from drf_spectacular.types import OpenApiTypes
from django.db import transaction
from .utils import get_similar_products, validate_short_video

from .models import CategorieParfum, LotEssence, ProduitFiniEssence, FormatGrosEssence, PalierPrixGros, VenteGrosConfig, Tag, TagParfum, TagEssence, TagAccessoire, Parfum, Essence, Accessoire, Flacon, TypeAccessoire, TypeFlacon, Favori, Ingredient, NotificationCatalogue, MouvementStock, DiffuseurParfum, EntrepriseInfo
from django.contrib.contenttypes.models import ContentType


def _details_vente_gros(produit, type_produit):
    config = VenteGrosConfig.get_solo()
    minimums = {
        'parfum': (config.minimum_parfums, 'unites'),
        'huile': (config.minimum_huiles, 'unites'),
        'format_essence': (config.minimum_essences_ml, 'ml'),
    }
    minimum, unite_minimum = minimums[type_produit]
    content_type = ContentType.objects.get_for_model(produit)
    paliers = PalierPrixGros.objects.filter(
        content_type=content_type,
        object_id=produit.pk,
        actif=True,
    ).order_by('quantite_min')
    return {
        'minimum_commande_gros': minimum,
        'unite_minimum': unite_minimum,
        'paliers': [
            {
                'quantite_min': palier.quantite_min,
                'prix_unitaire': str(palier.prix_unitaire),
                'unite_quantite': (
                    'formats' if type_produit == 'format_essence' else 'unites'
                ),
            }
            for palier in paliers
        ],
    }


# catalogue/serializers.py (ajouter après les imports existants)

class ParfumSimilaireSerializer(serializers.ModelSerializer):
    prix_actuel = serializers.SerializerMethodField()
    image_principale = serializers.SerializerMethodField()

    class Meta:
        model = Parfum
        fields = ['id', 'nom', 'slug', 'inspire_de', 'prix_actuel', 'image_principale']

    def get_prix_actuel(self, obj):
        prix = obj.prix_promotionnel or obj.prix_unitaire
        return formater_prix(prix)

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.image_principale)


class AccessoireSimilaireSerializer(serializers.ModelSerializer):
    prix_actuel = serializers.SerializerMethodField()
    image_principale = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()

    class Meta:
        model = Accessoire
        fields = ['id', 'nom', 'slug', 'prix_actuel', 'image_principale', 'video']

    def get_prix_actuel(self, obj):
        prix = obj.prix_promotionnel or obj.prix_unitaire
        return formater_prix(prix)

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.image_principale)

    def get_video(self, obj):
        return get_image_url(self.context.get('request'), obj.video)
    

# ============================================================
# HELPER
# ============================================================
def formater_prix(valeur):
    """
    Formate un Decimal en str avec 2 décimales,
    cohérent avec le format DRF (DecimalField → '25000.00').
    """
    return str(valeur.quantize(Decimal('0.01')))

def get_image_url(request, image_field):
    """
    Retourne l'URL absolue d'un ImageField.
    Ex : https://d3fr3l8gi93hp1.cloudfront.net/parfums/royal-oud/image.jpg
    Retourne None si pas d'image.
    """
    if not image_field:
        return None
    raw_name = getattr(image_field, 'name', str(image_field))
    if raw_name and (raw_name.startswith('http://') or raw_name.startswith('https://')):
        return raw_name
    try:
        url = image_field.url
    except Exception:
        return None
    if url.startswith('http://') or url.startswith('https://'):
        return url
    if request:
        return request.build_absolute_uri(url)
    return url



# TAGS

class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model  = Tag
        fields = ['id', 'nom', 'slug']


class TagParfumSerializer(serializers.ModelSerializer):
    tag_nom = serializers.CharField(source='tag.nom', read_only=True)

    class Meta:
        model = TagParfum
        fields = ['id', 'tag', 'tag_nom', 'valeur']


class TagEssenceSerializer(serializers.ModelSerializer):
    tag_nom = serializers.CharField(source='tag.nom', read_only=True)

    class Meta:
        model = TagEssence
        fields = ['id', 'tag', 'tag_nom', 'valeur']


class TagAccessoireSerializer(serializers.ModelSerializer):
    tag_nom = serializers.CharField(source='tag.nom', read_only=True)

    class Meta:
        model = TagAccessoire
        fields = ['id', 'tag', 'tag_nom', 'valeur']


def _sauvegarder_tags(instance, tags_input, model_liaison, fk_field_name):
    if tags_input is None:
        return
    model_liaison.objects.filter(**{fk_field_name: instance}).delete()
    for item in tags_input:
        if isinstance(item, dict):
            tag_id = item.get('tag') or item.get('tag_id')
            if isinstance(tag_id, Tag):
                tag_id = tag_id.id
            valeur = str(item.get('valeur', '') or '')
            if tag_id:
                model_liaison.objects.create(**{fk_field_name: instance, 'tag_id': tag_id, 'valeur': valeur})
        elif isinstance(item, Tag):
            model_liaison.objects.create(**{fk_field_name: instance, 'tag': item, 'valeur': ''})
        elif isinstance(item, int):
            model_liaison.objects.create(**{fk_field_name: instance, 'tag_id': item, 'valeur': ''})


class TagSelectSerializer(serializers.ModelSerializer):
    libelle = serializers.CharField(source='nom', read_only=True)

    class Meta:
        model = Tag
        fields = ['id', 'libelle', 'nom', 'slug']


class JourOuvertureSerializer(serializers.Serializer):
    jour = serializers.CharField(required=True)
    ouvert = serializers.BooleanField(required=True)
    heure_ouverture = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    heure_fermeture = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    def validate(self, attrs):
        ouvert = attrs.get('ouvert', True)
        if ouvert:
            if not attrs.get('heure_ouverture') or not attrs.get('heure_fermeture'):
                raise serializers.ValidationError({
                    'heure_ouverture': 'Les horaires sont requis pour un jour ouvert.',
                    'heure_fermeture': 'Les horaires sont requis pour un jour ouvert.'
                })
        return attrs


class EntrepriseInfoSerializer(serializers.ModelSerializer):
    jours_ouverture = serializers.ListField(
        child=JourOuvertureSerializer(),
        required=False,
        allow_empty=True,
        default=list,
    )
    facebook_url = serializers.CharField(required=False, allow_blank=True, default='')
    instagram_url = serializers.CharField(required=False, allow_blank=True, default='')
    tiktok_url = serializers.CharField(required=False, allow_blank=True, default='')

    class Meta:
        model = EntrepriseInfo
        fields = [
            'id', 'nom', 'jours_ouverture', 'telephone_principal',
            'telephone_secondaire', 'whatsapp', 'facebook_url',
            'instagram_url', 'tiktok_url', 'localisation', 'date_creation', 'date_modification'
        ]

    def validate_facebook_url(self, value):
        if not value:
            return ""
        val = value.strip()
        if not val.startswith(('http://', 'https://')):
            if 'facebook.com' in val.lower():
                val = f"https://{val.lstrip('/')}"
            else:
                val = f"https://facebook.com/{val.lstrip('/')}"
        return val

    def validate_instagram_url(self, value):
        if not value:
            return ""
        val = value.strip()
        if not val.startswith(('http://', 'https://')):
            if 'instagram.com' in val.lower():
                val = f"https://{val.lstrip('/')}"
            else:
                val = f"https://instagram.com/{val.lstrip('/')}"
        return val

    def validate_tiktok_url(self, value):
        if not value:
            return ""
        val = value.strip()
        if not val.startswith(('http://', 'https://')):
            if 'tiktok.com' in val.lower():
                val = f"https://{val.lstrip('/')}"
            else:
                val = f"https://www.tiktok.com/@{val.lstrip('@').lstrip('/')}"
        return val




# PARFUMS

class ParfumSerializer(serializers.ModelSerializer):
    tags = serializers.JSONField(required=False, allow_null=True)
    famille_olfactive   = serializers.ListField(child=serializers.CharField(), read_only=True)
    humeurs_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    occasions           = serializers.ListField(child=serializers.CharField(), read_only=True)
    saisons_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    prix_actuel         = serializers.SerializerMethodField()
    taux_reduction      = serializers.SerializerMethodField()
    en_promotion        = serializers.SerializerMethodField()
    image_principale    = serializers.ImageField(required=False, allow_null=True)
    image_supp_1        = serializers.ImageField(required=False, allow_null=True)
    image_supp_2        = serializers.ImageField(required=False, allow_null=True)
    image_supp_3        = serializers.ImageField(required=False, allow_null=True)
    image_supp_4        = serializers.ImageField(required=False, allow_null=True)
    reference_sku       = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    produits_similaires = serializers.SerializerMethodField()
    is_favori = serializers.SerializerMethodField()
    vente_gros = serializers.SerializerMethodField()

    def validate_reference_sku(self, value):
        if value is None:
            return None
        value = str(value).strip()
        return value if value else None

    class Meta:
        model  = Parfum
        fields = [
            'id', 'marque','nom', 'slug', 'reference_sku',
            'description_courte', 'inspire_de', 'contenance_ml',
            'prix_unitaire', 'prix_actuel',
            'prix_promotionnel', 'date_debut', 'date_fin',
            'taux_reduction', 'en_promotion',
            'genre_cible', 'intensite',
            'notes_tete', 'notes_coeur', 'notes_fond',
            'tags', 'famille_olfactive', 'humeurs_compatibles',
            'occasions', 'saisons_compatibles',
            'est_nouveau', 'est_bestseller', 'actif',
            'image_principale', 'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4',  'stock_quantite', 'seuil_alerte_stock',
            'date_creation','produits_similaires', 'is_favori', 'categorie','description_longue','description_ia',
            'boutique',
            'vente_gros',
        ]
        read_only_fields = ['boutique']

    def create(self, validated_data):
        tags_data = validated_data.pop('tags', None)
        parfum = super().create(validated_data)
        if tags_data is not None:
            _sauvegarder_tags(parfum, tags_data, TagParfum, 'parfum')
        return parfum

    def update(self, instance, validated_data):
        tags_data = validated_data.pop('tags', None)
        parfum = super().update(instance, validated_data)
        if tags_data is not None:
            _sauvegarder_tags(parfum, tags_data, TagParfum, 'parfum')
        return parfum

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        from .vente_gros import requete_vente_gros
        if not requete_vente_gros(self.context.get('request')):
            representation.pop('vente_gros', None)
        representation['tags'] = TagParfumSerializer(instance.tags_associes.all(), many=True).data
        representation['image_principale'] = get_image_url(self.context.get('request'), instance.image_principale)
        for i in range(1, 5):
            img_field = f'image_supp_{i}'
            representation[img_field] = get_image_url(self.context.get('request'), getattr(instance, img_field))
        return representation

    def get_vente_gros(self, obj):
        from .vente_gros import requete_vente_gros
        if not requete_vente_gros(self.context.get('request')):
            return None
        return _details_vente_gros(obj, 'parfum')

    @extend_schema_field(OpenApiTypes.STR)
    def get_prix_actuel(self, obj):
        """
        Retourne le prix final en str formatée '25000.00'.
        Priorité : prix_promotionnel > prix_unitaire.
        """
        prix = obj.prix_actuel
        return formater_prix(prix)

    @extend_schema_field(OpenApiTypes.FLOAT)
    def get_taux_reduction(self, obj):
        """
        Calcule le taux affiché au client.
        Retourne None si aucune réduction n'est appliquée.
        """
        promo = obj.prix_promotionnel_effectif
        if not promo:
            return None
        taux = (1 - promo / obj.prix_unitaire) * 100
        return round(float(taux), 1)

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_en_promotion(self, obj):
        return obj.prix_promotionnel_effectif is not None

    def get_produits_similaires(self, obj):
        from .utils import get_similar_products, validate_short_video
        from .models import Parfum
        similaires = get_similar_products(obj, Parfum, limit=6)
        return ParfumSimilaireSerializer(similaires, many=True, context=self.context).data
  
    def get_is_favori(self, obj):
        request = self.context.get('request')
        # On vérifie si l'utilisateur est connecté[cite: 11]
        if request and request.user.is_authenticated:
            try:
                # On récupère le profil client
                client = request.user.client
                # On filtre spécifiquement sur le champ 'parfum' du modèle Favori
                return Favori.objects.filter(client=client, parfum=obj).exists()
            except AttributeError:
                return False
        return False
# ============================================================

# PARFUMS : sérialiseurs admin/public + list/detail
# ============================================================

class ParfumAdminListSerializer(ParfumSerializer):
    """Admin : liste (sans produits similaires, avec prix d'achat et bénéfice)"""
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(ParfumSerializer.Meta):
        fields = [f for f in ParfumSerializer.Meta.fields if f != 'produits_similaires'] + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat is not None and obj.prix_unitaire:
            prix_vente = obj.prix_promotionnel if (obj.prix_promotionnel is not None) else obj.prix_unitaire
            return str((prix_vente - obj.prix_achat).quantize(Decimal('0.01')))
        return None

class ParfumAdminDetailSerializer(ParfumSerializer):
    """Admin : détail (avec produits similaires et prix d'achat)"""
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(ParfumSerializer.Meta):
        fields = ParfumSerializer.Meta.fields + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat is not None and obj.prix_unitaire:
            prix_vente = obj.prix_promotionnel if (obj.prix_promotionnel is not None) else obj.prix_unitaire
            return str((prix_vente - obj.prix_achat).quantize(Decimal('0.01')))
        return None

class ParfumPublicListSerializer(ParfumSerializer):
    """Public : liste (sans produits similaires, champs réduits)"""
    class Meta(ParfumSerializer.Meta):
        fields = [f for f in ParfumSerializer.Meta.fields if f not in ('boutique', 'produits_similaires', 'reference_sku',  'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4', 'taux_reduction','description_courte',
            'notes_tete', 'notes_coeur', 'notes_fond',
            'tags', 'famille_olfactive', 'humeurs_compatibles',
            'occasions', 'saisons_compatibles',)]

class ParfumPublicDetailSerializer(ParfumSerializer):
    """Public : détail (avec produits similaires)"""
    class Meta(ParfumSerializer.Meta):
        fields = [f for f in ParfumSerializer.Meta.fields if f not in ('boutique', 'reference_sku',  'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4')]
    
# ============================================================
# INGREDIENTS
# ============================================================
class IngredientSerializer(serializers.ModelSerializer):
    class Meta:
        model  = Ingredient
        fields = [
            'id', 'nom', 'slug', 'description',
            'prix_par_ml', 'stock_ml', 'seuil_alerte_ml', 'actif',
            'date_creation',
        ]


class IngredientAdminSerializer(serializers.ModelSerializer):
    """Ingrédient avec prix d'achat (admin uniquement)"""
    class Meta:
        model  = Ingredient
        fields = [
            'id', 'nom', 'slug', 'description',
            'prix_par_ml', 'prix_achat_par_ml',
            'stock_ml', 'seuil_alerte_ml', 'actif',
            'date_creation',
        ]


# ============================================================
# ESSENCES (catalogue complet pour admin)
# ============================================================
class EssenceSerializer(serializers.ModelSerializer):
    tags = serializers.JSONField(required=False, allow_null=True)
    famille_olfactive = serializers.ListField(child=serializers.CharField(), read_only=True)
    humeurs_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    occasions = serializers.ListField(child=serializers.CharField(), read_only=True)
    saisons_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    signes_astrologiques_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    moments_journee = serializers.ListField(child=serializers.CharField(), read_only=True)

    class Meta:
        model = Essence
        fields = [
            'id', 'marque', 'nom', 'slug', 'categorie', 'code_reference',
            'description', 'description_ia', 'image_principale', 'fournisseur', 'origine_pays',
            'concentration_max', 'couleur', 'duree',
            'intensite', 'genre_cible',
            'notes_tete', 'notes_coeur', 'notes_fond',
            'tags', 'famille_olfactive', 'humeurs_compatibles',
            'occasions', 'saisons_compatibles',
            'signes_astrologiques_compatibles', 'moments_journee',
            'prix_par_ml', 'seuil_alerte_ml', 'actif', 'date_creation', 'date_modification'
        ]

    def create(self, validated_data):
        tags_data = validated_data.pop('tags', None) or validated_data.pop('tag_ids', None)
        essence = super().create(validated_data)
        if tags_data is not None:
            _sauvegarder_tags(essence, tags_data, TagEssence, 'essence')
        return essence

    def update(self, instance, validated_data):
        tags_data = validated_data.pop('tags', None) or validated_data.pop('tag_ids', None)
        essence = super().update(instance, validated_data)
        if tags_data is not None:
            _sauvegarder_tags(essence, tags_data, TagEssence, 'essence')
        return essence

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        ret['image_principale'] = get_image_url(self.context.get('request'), instance.image_principale)
        ret['tags'] = TagEssenceSerializer(instance.tags_associes.all(), many=True).data
        ret['stock_total_ml'] = instance.stock_total_ml()
        ret['produits_finis'] = ProduitFiniEssenceInlineSerializer(
            instance.produits_finis.all(),
            many=True,
            context=self.context
        ).data
        return ret
# ============================================================
# ESSENCES : pour le labo et le catalogue
# ============================================================

class EssenceLaboListSerializer(serializers.ModelSerializer):
    stock_total_ml = serializers.SerializerMethodField()
    prix_par_ml = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    image_principale = serializers.SerializerMethodField()

    class Meta:
        model = Essence
        fields = ['id', 'marque', 'nom', 'categorie', 'image_principale', 'stock_total_ml', 'prix_par_ml']

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.image_principale)

    def get_stock_total_ml(self, obj):
        return obj.stock_total_ml()


class EssenceLaboDetailSerializer(EssenceSerializer):
    stock_total_ml = serializers.SerializerMethodField()

    class Meta(EssenceSerializer.Meta):
        fields = EssenceSerializer.Meta.fields + ['stock_total_ml']

    def get_stock_total_ml(self, obj):
        return getattr(obj, 'total_stock_ml', obj.stock_total_ml())

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # Pour le laboratoire, les produits finis pré-conditionnés ne sont pas nécessaires
        ret.pop('produits_finis', None)
        return ret


class EssenceBulkImageSerializer(serializers.Serializer):
    """Serializer pour appliquer une image unique à toutes les essences."""
    image = serializers.ImageField(required=False)
    image_principale = serializers.ImageField(required=False)

    def validate(self, attrs):
        image = attrs.get('image') or attrs.get('image_principale')
        if not image:
            raise serializers.ValidationError({
                "image": "Veuillez fournir un fichier image ('image' ou 'image_principale')."
            })
        attrs['uploaded_image'] = image
        return attrs

# ============================================================
# CATALOGUE : produits finis (essences vendues en flacon)
# ============================================================

class ProduitFiniEssenceInlineSerializer(serializers.ModelSerializer):
    """Présentation simplifiée des formats/tailles disponibles d'une essence dans la boutique."""
    stock_disponible = serializers.SerializerMethodField()
    image_principale = serializers.SerializerMethodField()

    class Meta:
        model = ProduitFiniEssence
        fields = [
            'id', 'taille_ml', 'prix', 'prix_promotionnel', 'prix_actuel',
            'stock_disponible', 'image_principale', 'actif'
        ]

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.essence.image_principale) if obj.essence else None

    @extend_schema_field(OpenApiTypes.INT)
    def get_stock_disponible(self, obj):
        if obj.taille_ml > 0:
            return int(obj.essence.stock_total_ml() // obj.taille_ml)
        return 0


class EssencePublicSerializer(serializers.ModelSerializer):
    """Informations publiques d'une essence parente pour la boutique (incluant ses formats de produits finis)."""
    famille_olfactive = serializers.ListField(child=serializers.CharField(), read_only=True)
    humeurs_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    occasions = serializers.ListField(child=serializers.CharField(), read_only=True)
    saisons_compatibles = serializers.ListField(child=serializers.CharField(), read_only=True)
    moments_journee = serializers.ListField(child=serializers.CharField(), read_only=True)
    stock_total_ml = serializers.SerializerMethodField()
    produits_finis = serializers.SerializerMethodField()
    image_principale = serializers.SerializerMethodField()

    class Meta:
        model = Essence
        fields = [
            'id', 'marque', 'nom', 'slug', 'categorie', 'code_reference',
            'description', 'image_principale', 'origine_pays', 'concentration_max', 'couleur',
            'duree', 'intensite', 'genre_cible',
            'notes_tete', 'notes_coeur', 'notes_fond',
            'famille_olfactive', 'humeurs_compatibles',
            'occasions', 'saisons_compatibles', 'moments_journee',
            'prix_par_ml', 'actif', 'stock_total_ml', 'produits_finis',
        ]

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.image_principale)

    def get_stock_total_ml(self, obj):
        return obj.stock_total_ml()

    def get_produits_finis(self, obj):
        stock_total = obj.stock_total_ml()
        if stock_total <= 0:
            return []
        prods = obj.produits_finis.filter(
            actif=True,
            prix__gt=0,
            taille_ml__gt=0,
            taille_ml__lte=stock_total
        )
        return ProduitFiniEssenceInlineSerializer(prods.order_by('taille_ml'), many=True, context=self.context).data


class ProduitFiniEssencePublicSerializer(serializers.ModelSerializer):
    marque = serializers.CharField(source='essence.marque', read_only=True)
    nom = serializers.CharField(source='essence.nom', read_only=True)
    categorie = serializers.CharField(source='essence.categorie', read_only=True)
    essence_details = EssencePublicSerializer(source='essence', read_only=True)
    image_principale = serializers.SerializerMethodField()
    stock_disponible = serializers.SerializerMethodField()
    is_favori = serializers.SerializerMethodField()
    vente_gros = serializers.SerializerMethodField()

    class Meta:
        model = ProduitFiniEssence
        fields = ['id', 'essence', 'essence_details', 'image_principale', 'marque', 'nom', 'categorie', 'taille_ml', 'prix', 'prix_promotionnel', 'prix_actuel', 'stock_disponible', 'is_favori', 'actif', 'vente_gros']

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        from .vente_gros import requete_vente_gros
        if not requete_vente_gros(self.context.get('request')):
            representation.pop('vente_gros', None)
        return representation

    def get_vente_gros(self, obj):
        from .vente_gros import requete_vente_gros
        if not requete_vente_gros(self.context.get('request')):
            return None
        return _details_vente_gros(obj, 'huile')

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.essence.image_principale) if obj.essence else None

    @extend_schema_field(OpenApiTypes.INT)
    def get_stock_disponible(self, obj):
        if obj.taille_ml > 0:
            return int(obj.essence.stock_total_ml() // obj.taille_ml)
        return 0

    def get_is_favori(self, obj):
        request = self.context.get('request')
        if request and request.user and request.user.is_authenticated:
            try:
                client = request.user.client
                return Favori.objects.filter(client=client, produit_fini_essence=obj).exists()
            except Exception:
                pass
        return False

class LotEssenceSerializer(serializers.ModelSerializer):
    essence_details = EssenceLaboListSerializer(source='essence', read_only=True)
    image_principale = serializers.SerializerMethodField()
    cout_achat_total = serializers.SerializerMethodField()
    chiffre_affaires_genere = serializers.SerializerMethodField()
    benefice_lot = serializers.SerializerMethodField()
    est_termine = serializers.SerializerMethodField()

    class Meta:
        model = LotEssence
        fields = [
            'id', 'essence', 'essence_details', 'image_principale', 'stock_ml',
            'stock_precedent_ml', 'quantite_initiale_ml',
            'prix_achat_par_ml',
            'cout_achat_total', 'chiffre_affaires_genere', 'benefice_lot', 'est_termine',
            'actif',
            'date_reception', 'reference_fournisseur'
        ]
        read_only_fields = ['date_reception', 'cout_achat_total', 'chiffre_affaires_genere', 'benefice_lot', 'est_termine']

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.essence.image_principale) if obj.essence else None

    def create(self, validated_data):
        essence = validated_data.get('essence')
        validated_data['stock_precedent_ml'] = essence.stock_total_ml()
        return super().create(validated_data)

    def get_cout_achat_total(self, obj):
        if obj.prix_achat_par_ml and obj.quantite_initiale_ml:
            return str((obj.quantite_initiale_ml * obj.prix_achat_par_ml).quantize(Decimal('0.01')))
        return None

    def get_chiffre_affaires_genere(self, obj):
        from django.db.models import Sum
        total = obj.consommations.aggregate(total=Sum('prix_vente_attribue'))['total']
        return str(Decimal(str(total or 0)).quantize(Decimal('0.01')))

    def get_benefice_lot(self, obj):
        if not obj.prix_achat_par_ml:
            return None
        from django.db.models import Sum
        ca = obj.consommations.aggregate(total=Sum('prix_vente_attribue'))['total'] or Decimal('0')
        quantite_consommee = (obj.quantite_initiale_ml or Decimal('0')) - obj.stock_ml
        cout = quantite_consommee * obj.prix_achat_par_ml
        return str((Decimal(str(ca)) - cout).quantize(Decimal('0.01')))

    def get_est_termine(self, obj):
        return obj.stock_ml <= Decimal('0')


class ProduitFiniEssenceSerializer(serializers.ModelSerializer):
    essence_details = EssenceSerializer(source='essence', read_only=True)
    image_principale = serializers.SerializerMethodField()
    prix_actuel = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    prix_par_ml = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    stock_disponible = serializers.SerializerMethodField()

    class Meta:
        model = ProduitFiniEssence
        fields = [
            'id', 'essence', 'essence_details', 'image_principale', 'taille_ml',
            'prix', 'prix_promotionnel', 'prix_actuel', 'prix_par_ml',
            'stock_disponible', 'actif'
        ]

    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.essence.image_principale) if obj.essence else None

    @extend_schema_field(OpenApiTypes.INT)
    def get_stock_disponible(self, obj):
        if obj.taille_ml > 0:
            return int(obj.essence.stock_total_ml() // obj.taille_ml)
        return 0

    def create(self, validated_data):
        essence = validated_data.get('essence')
        taille = validated_data.get('taille_ml')
        existing = ProduitFiniEssence.objects.filter(essence=essence, taille_ml=taille).first()
        if existing:
            return self.update(existing, validated_data)
        
        try:
            return super().create(validated_data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)


def cout_revient_unitaire(produit):
    """Calcule le coût connu; retourne None si les coûts d'achat ne sont pas renseignés."""
    if isinstance(produit, Parfum):
        return produit.prix_achat
    if isinstance(produit, (ProduitFiniEssence, FormatGrosEssence)):
        essence = produit.essence
        volume = produit.taille_ml if isinstance(produit, ProduitFiniEssence) else produit.volume_ml
        lots = essence.lots.filter(actif=True, prix_achat_par_ml__gt=0)
        from django.db.models import Sum, F
        from django.db.models.functions import Coalesce
        total_volume = lots.aggregate(total=Coalesce(Sum('stock_ml'), Decimal('0')))['total']
        if not total_volume:
            return None
        weighted_cost = lots.aggregate(total=Sum(F('stock_ml') * F('prix_achat_par_ml')))['total']
        if not weighted_cost:
            return None
        return (Decimal(str(weighted_cost)) / Decimal(str(total_volume))) * Decimal(str(volume))
    return None


def verifier_prix_plancher(produit, prix, marge_minimale_pct):
    cout = cout_revient_unitaire(produit)
    if cout is None or cout <= 0:
        raise serializers.ValidationError(
            "Renseignez d'abord le prix d'achat du parfum ou le coût d'achat des lots de cette essence."
        )
    plancher = cout * (Decimal('1') + Decimal(str(marge_minimale_pct)) / Decimal('100'))
    if Decimal(str(prix)) < plancher:
        raise serializers.ValidationError({
            'prix_unitaire': f"Prix trop bas : minimum {plancher.quantize(Decimal('0.01'))} FCFA pour préserver la marge minimale."
        })
    return plancher


class FormatGrosEssenceSerializer(serializers.ModelSerializer):
    essence_nom = serializers.CharField(source='essence.nom_complet', read_only=True)
    stock_disponible_ml = serializers.SerializerMethodField()
    vente_gros = serializers.SerializerMethodField()

    class Meta:
        model = FormatGrosEssence
        fields = ['id', 'essence', 'essence_nom', 'nom', 'volume_ml', 'prix_unitaire', 'marge_minimale_pct', 'stock_disponible_ml', 'actif', 'date_creation', 'vente_gros']
        read_only_fields = ['id', 'essence_nom', 'stock_disponible_ml', 'date_creation']

    def get_stock_disponible_ml(self, obj):
        return obj.essence.stock_total_ml()

    def get_vente_gros(self, obj):
        return _details_vente_gros(obj, 'format_essence')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated or not (user.is_staff or getattr(getattr(getattr(user, 'client', None), 'serveuse', None), 'actif', False)):
            data.pop('marge_minimale_pct', None)
        return data

    def validate(self, attrs):
        essence = attrs.get('essence', getattr(self.instance, 'essence', None))
        volume = attrs.get('volume_ml', getattr(self.instance, 'volume_ml', None))
        prix = attrs.get('prix_unitaire', getattr(self.instance, 'prix_unitaire', None))
        marge = attrs.get('marge_minimale_pct', getattr(self.instance, 'marge_minimale_pct', 20))
        if essence and volume and prix:
            # Une création de format réserve une quantité de matière, son stock doit être suffisant.
            if essence.stock_total_ml() < volume:
                raise serializers.ValidationError({'volume_ml': 'Le stock actuel de cette essence est inférieur à ce format.'})
            verifier_prix_plancher(FormatGrosEssence(essence=essence, volume_ml=volume), prix, marge)
        return attrs


class VenteGrosConfigSerializer(serializers.ModelSerializer):
    categories_parfum_eligibles = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=CategorieParfum.objects.all(),
        required=False,
    )

    class Meta:
        model = VenteGrosConfig
        fields = [
            'vente_gros_parfums_active',
            'vente_gros_huiles_active',
            'vente_gros_essences_active',
            'categories_parfum_eligibles',
            'minimum_parfums',
            'minimum_huiles',
            'minimum_essences_ml',
            'autoriser_panier_mixte',
            'date_modification',
        ]
        read_only_fields = ['date_modification']


class PalierPrixGrosSerializer(serializers.ModelSerializer):
    type_produit = serializers.ChoiceField(choices=[('parfum', 'Parfum'), ('huile', 'Huile conditionnée'), ('format_essence', 'Format d’essence en gros')], write_only=True, required=True)
    produit_id = serializers.IntegerField(write_only=True, required=True)
    produit_nom = serializers.SerializerMethodField()
    type_produit_detail = serializers.SerializerMethodField()

    class Meta:
        model = PalierPrixGros
        fields = ['id', 'type_produit', 'produit_id', 'type_produit_detail', 'produit_nom', 'quantite_min', 'prix_unitaire', 'marge_minimale_pct', 'actif', 'date_creation']
        read_only_fields = ['id', 'type_produit_detail', 'produit_nom', 'date_creation']

    def _target(self, kind, pk):
        model = {'parfum': Parfum, 'huile': ProduitFiniEssence, 'format_essence': FormatGrosEssence}.get(kind)
        if not model:
            raise serializers.ValidationError({'type_produit': 'Type de produit non pris en charge.'})
        try:
            return model.objects.get(pk=pk)
        except model.DoesNotExist as exc:
            raise serializers.ValidationError({'produit_id': 'Produit introuvable.'}) from exc

    def validate(self, attrs):
        kind = attrs.get('type_produit')
        pk = attrs.get('produit_id')
        if kind is None and self.instance:
            kind = {
                'parfum': 'parfum',
                'produitfiniesence': 'huile',
                'formatgrosessence': 'format_essence',
            }.get(self.instance.content_type.model)
            pk = self.instance.object_id
        produit = self._target(kind, pk)
        attrs['_produit'] = produit
        config = VenteGrosConfig.get_solo()
        enabled_by_kind = {
            'parfum': config.vente_gros_parfums_active,
            'huile': config.vente_gros_huiles_active,
            'format_essence': config.vente_gros_essences_active,
        }
        if not enabled_by_kind[kind]:
            raise serializers.ValidationError({
                'type_produit': 'La vente en gros est désactivée pour cette famille de produits.'
            })
        if kind == 'parfum' and (
            not produit.categorie_id
            or not config.categories_parfum_eligibles.filter(pk=produit.categorie_id).exists()
        ):
            raise serializers.ValidationError({
                'produit_id': 'La catégorie de ce parfum n’est pas éligible à la vente en gros.'
            })
        prix = attrs.get('prix_unitaire', getattr(self.instance, 'prix_unitaire', None))
        quantite_min = attrs.get('quantite_min', getattr(self.instance, 'quantite_min', None))
        marge = attrs.get('marge_minimale_pct', getattr(self.instance, 'marge_minimale_pct', 20))
        existing_tiers = PalierPrixGros.objects.filter(
            content_type=ContentType.objects.get_for_model(produit),
            object_id=produit.pk,
            quantite_min=quantite_min,
        )
        if self.instance:
            existing_tiers = existing_tiers.exclude(pk=self.instance.pk)
        if quantite_min is not None and existing_tiers.exists():
            raise serializers.ValidationError({
                'quantite_min': (
                    'Un palier existe déjà pour ce produit et cette quantité minimale. '
                    'Modifiez le palier existant plutôt que de le recréer.'
                )
            })
        if prix is not None:
            verifier_prix_plancher(produit, prix, marge)
        if quantite_min is not None and prix is not None:
            tiers = PalierPrixGros.objects.filter(
                content_type=ContentType.objects.get_for_model(produit), object_id=produit.pk, actif=True
            )
            if self.instance:
                tiers = tiers.exclude(pk=self.instance.pk)
            if tiers.filter(quantite_min__lt=quantite_min, prix_unitaire__lt=prix).exists():
                raise serializers.ValidationError({'prix_unitaire': 'Un palier de quantité supérieure ne peut pas coûter plus cher à l’unité.'})
            if tiers.filter(quantite_min__gt=quantite_min, prix_unitaire__gt=prix).exists():
                raise serializers.ValidationError({'prix_unitaire': 'Le prix unitaire doit diminuer ou rester égal quand la quantité augmente.'})
        return attrs

    def create(self, validated_data):
        produit = validated_data.pop('_produit')
        validated_data.pop('type_produit', None)
        validated_data.pop('produit_id', None)
        try:
            with transaction.atomic():
                return PalierPrixGros.objects.create(
                    content_type=ContentType.objects.get_for_model(produit),
                    object_id=produit.pk,
                    **validated_data,
                )
        except IntegrityError as exc:
            if PalierPrixGros.objects.filter(
                content_type=ContentType.objects.get_for_model(produit),
                object_id=produit.pk,
                quantite_min=validated_data.get('quantite_min'),
            ).exists():
                raise serializers.ValidationError({
                    'quantite_min': (
                        'Un palier existe déjà pour ce produit et cette quantité minimale. '
                        'Modifiez le palier existant plutôt que de le recréer.'
                    )
                }) from exc
            raise

    def update(self, instance, validated_data):
        validated_data.pop('_produit', None)
        validated_data.pop('type_produit', None)
        validated_data.pop('produit_id', None)
        return super().update(instance, validated_data)

    def get_type_produit_detail(self, obj):
        return {
            'parfum': 'parfum',
            'produitfiniesence': 'huile',
            'formatgrosessence': 'format_essence',
        }.get(obj.content_type.model, obj.content_type.model)

    def get_produit_nom(self, obj):
        return str(obj.produit) if obj.produit else None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['type_produit'] = self.get_type_produit_detail(instance)
        data['produit_id'] = instance.object_id
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated or not (user.is_staff or getattr(getattr(getattr(user, 'client', None), 'serveuse', None), 'actif', False)):
            data.pop('marge_minimale_pct', None)
        return data

class _LotEssenceInputSerializer(serializers.ModelSerializer):
    class Meta:
        model = LotEssence
        fields = ['stock_ml', 'quantite_initiale_ml', 'prix_achat_par_ml', 'reference_fournisseur', 'actif']
        extra_kwargs = {
            'stock_ml': {'required': False},
            'quantite_initiale_ml': {'required': False},
            'prix_achat_par_ml': {'required': False},
            'reference_fournisseur': {'required': False, 'allow_blank': True},
            'actif': {'required': False},
        }

class _ProduitFiniInputSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = ProduitFiniEssence
        fields = ['id', 'taille_ml', 'prix', 'prix_promotionnel', 'actif']
        extra_kwargs = {
            'prix_promotionnel': {'required': False, 'allow_null': True},
            'actif': {'required': False},
        }

class EssenceCreateFullSerializer(EssenceSerializer):
    initial_lot = _LotEssenceInputSerializer(write_only=True, required=False)
    produits_finis = _ProduitFiniInputSerializer(many=True, write_only=True, required=False)

    class Meta(EssenceSerializer.Meta):
        fields = EssenceSerializer.Meta.fields + ['initial_lot', 'produits_finis']

    def to_internal_value(self, data):
        # Support stringified JSON objects/lists for multipart/form-data requests
        if hasattr(data, 'dict'):
            data = data.dict()
        elif isinstance(data, dict):
            data = dict(data)

        initial_lot = data.get('initial_lot')
        if isinstance(initial_lot, str):
            try:
                data['initial_lot'] = json.loads(initial_lot)
            except (json.JSONDecodeError, TypeError):
                pass

        produits_finis = data.get('produits_finis')
        if isinstance(produits_finis, str):
            try:
                data['produits_finis'] = json.loads(produits_finis)
            except (json.JSONDecodeError, TypeError):
                pass

        return super().to_internal_value(data)

    def create(self, validated_data):
        lot_data = validated_data.pop('initial_lot', None)
        prods_data = validated_data.pop('produits_finis', [])
        tags = validated_data.pop('tags', [])
        
        try:
            with transaction.atomic():
                essence = Essence.objects.create(**validated_data)
                if tags:
                    essence.tags.set(tags)
                if lot_data:
                    LotEssence.objects.create(essence=essence, stock_precedent_ml=0, **lot_data)
                for prod in prods_data:
                    ProduitFiniEssence.objects.create(essence=essence, **prod)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        return essence

    def update(self, instance, validated_data):
        lot_data = validated_data.pop('initial_lot', None)
        prods_data = validated_data.pop('produits_finis', None)
        tags = validated_data.pop('tags', None)

        try:
            with transaction.atomic():
                essence = super().update(instance, validated_data)
                if tags is not None:
                    essence.tags.set(tags)
                if lot_data:
                    LotEssence.objects.create(
                        essence=essence,
                        stock_precedent_ml=essence.stock_total_ml(),
                        **lot_data
                    )
                if prods_data is not None:
                    for prod in prods_data:
                        prod_id = prod.get('id')
                        taille = prod.get('taille_ml')
                        if prod_id:
                            ProduitFiniEssence.objects.filter(id=prod_id, essence=essence).update(**prod)
                        elif taille:
                            ProduitFiniEssence.objects.update_or_create(
                                essence=essence,
                                taille_ml=taille,
                                defaults=prod
                            )
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        return essence

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        ret['stock_total_ml'] = instance.stock_total_ml()
        ret['produits_finis'] = ProduitFiniEssenceInlineSerializer(
            instance.produits_finis.all(),
            many=True,
            context=self.context
        ).data
        return ret
        
class EssenceLaboSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    marque = serializers.CharField()
    nom = serializers.CharField()
    categorie = serializers.CharField()
    stock_total_ml = serializers.DecimalField(max_digits=12, decimal_places=2)
    prix_moyen_ml = serializers.DecimalField(max_digits=10, decimal_places=2)
    description = serializers.CharField()
    intensite = serializers.CharField()
    genre_cible = serializers.CharField()
    notes_tete = serializers.CharField()
    notes_coeur = serializers.CharField()
    notes_fond = serializers.CharField()
# ============================================================
# ACCESSOIRES
# ============================================================
class TypeAccessoireSerializer(serializers.ModelSerializer):
    icone = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model  = TypeAccessoire
        fields = [
            'id', 'nom', 'slug', 'description', 'icone',
            'actif', 'taux_reduction', 'date_debut', 'date_fin',
            'message_promotion', 'date_creation'
        ]
        read_only_fields = ['date_creation']

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['icone'] = get_image_url(self.context.get('request'), instance.icone)
        return representation



class AccessoireSerializer(serializers.ModelSerializer):
    type_accessoire = serializers.PrimaryKeyRelatedField(queryset=TypeAccessoire.objects.all())
    tags            = serializers.JSONField(required=False, allow_null=True)
    prix_actuel     = serializers.SerializerMethodField()
    taux_reduction  = serializers.SerializerMethodField()
    en_promotion    = serializers.SerializerMethodField()
    image_principale = serializers.ImageField(required=False, allow_null=True)
    image_supp_1     = serializers.ImageField(required=False, allow_null=True)
    image_supp_2     = serializers.ImageField(required=False, allow_null=True)
    image_supp_3     = serializers.ImageField(required=False, allow_null=True)
    image_supp_4     = serializers.ImageField(required=False, allow_null=True)
    video            = serializers.FileField(required=False, allow_null=True, validators=[validate_short_video])
    reference_sku    = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    produits_similaires = serializers.SerializerMethodField()
    is_favori = serializers.SerializerMethodField()

    def validate_reference_sku(self, value):
        if value is None:
            return None
        value = str(value).strip()
        return value if value else None

    class Meta:
        model  = Accessoire
        fields = [
            'id', 'marque', 'nom', 'slug', 'reference_sku',
            'type_accessoire', 'tags',
            'description_courte', 'description_longue',
            'matiere', 'couleur', 'taille',
            'prix_unitaire', 'prix_promotionnel', 'prix_actuel',
            'date_debut', 'date_fin',
            'taux_reduction', 'en_promotion',
            'stock_quantite', 'seuil_alerte_stock', 'poids_grammes',
            'image_principale', 'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4',
            'video',
            'actif', 'est_bestseller', 'est_hotseller',
            'date_creation', 'date_modification', 'produits_similaires', 'is_favori',
            'boutique',
        ]
        read_only_fields = ['date_creation', 'date_modification', 'boutique']

    def create(self, validated_data):
        tags_data = validated_data.pop('tags', None)
        accessoire = super().create(validated_data)
        if tags_data is not None:
            _sauvegarder_tags(accessoire, tags_data, TagAccessoire, 'accessoire')
        return accessoire

    def update(self, instance, validated_data):
        tags_data = validated_data.pop('tags', None)
        accessoire = super().update(instance, validated_data)
        if tags_data is not None:
            _sauvegarder_tags(accessoire, tags_data, TagAccessoire, 'accessoire')
        return accessoire

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['tags'] = TagAccessoireSerializer(instance.tags_associes.all(), many=True).data
        if instance.type_accessoire:
            representation['type_accessoire'] = TypeAccessoireSerializer(instance.type_accessoire, context=self.context).data
        representation['image_principale'] = get_image_url(self.context.get('request'), instance.image_principale)
        for i in range(1, 5):
            img_field = f'image_supp_{i}'
            representation[img_field] = get_image_url(self.context.get('request'), getattr(instance, img_field))
        representation['video'] = get_image_url(self.context.get('request'), instance.video)
        return representation

    @extend_schema_field(OpenApiTypes.STR)
    def get_prix_actuel(self, obj):
        prix = obj.prix_actuel
        return formater_prix(prix)

    @extend_schema_field(OpenApiTypes.FLOAT)
    def get_taux_reduction(self, obj):
        promo = obj.prix_promotionnel_effectif
        if not promo:
            return None
        taux = (1 - promo / obj.prix_unitaire) * 100
        return round(float(taux), 1)

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_en_promotion(self, obj):
        return obj.prix_promotionnel_effectif is not None

    def get_produits_similaires(self, obj):
        from .utils import get_similar_products, validate_short_video
        similaires = get_similar_products(obj, Accessoire, limit=6)
        return AccessoireSimilaireSerializer(similaires, many=True, context=self.context).data

    def get_is_favori(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            try:
                client = request.user.client
                # On filtre spécifiquement sur le champ 'accessoire' du modèle Favori
                return Favori.objects.filter(client=client, accessoire=obj).exists()
            except AttributeError:
                return False
        return False
# ============================================================
# ACCESSOIRES : sérialiseurs admin/public + list/detail
# ============================================================

class AccessoireAdminListSerializer(AccessoireSerializer):
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(AccessoireSerializer.Meta):
        fields = [f for f in AccessoireSerializer.Meta.fields if f != 'produits_similaires'] + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat and obj.prix_unitaire:
            return str((obj.prix_unitaire - obj.prix_achat).quantize(Decimal('0.01')))
        return None

class AccessoireAdminDetailSerializer(AccessoireSerializer):
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(AccessoireSerializer.Meta):
        fields = AccessoireSerializer.Meta.fields + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat and obj.prix_unitaire:
            return str((obj.prix_unitaire - obj.prix_achat).quantize(Decimal('0.01')))
        return None

class AccessoirePublicListSerializer(AccessoireSerializer):
    class Meta(AccessoireSerializer.Meta):
       fields = [f for f in AccessoireSerializer.Meta.fields if f not in ('boutique', 'description_courte',
            'matiere', 'couleur', 'taille','poids_grammes','produits_similaires', 'reference_sku',  'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4','taux_reduction')] 

class AccessoirePublicDetailSerializer(AccessoireSerializer):
    class Meta(AccessoireSerializer.Meta):
        fields = [f for f in AccessoireSerializer.Meta.fields if f not in ('boutique', 'reference_sku',  'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4')]

# ============================================================
# FLACONS
# ============================================================
class TypeFlaconSerializer(serializers.ModelSerializer):
    image = serializers.ImageField(required=False, allow_null=True)
    class Meta:
        model  = TypeFlacon
        fields = [
            'id', 'nom', 'slug', 'description', 'image',
            'actif', 'taux_reduction', 'date_creation'
        ]
        read_only_fields = ['date_creation']

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['image'] = get_image_url(self.context.get('request'), instance.image)
        return representation


class FlaconSerializer(serializers.ModelSerializer):
    type_flacon = serializers.PrimaryKeyRelatedField(queryset=TypeFlacon.objects.all())
    stock_suffisant = serializers.SerializerMethodField()
    image_principale = serializers.ImageField(required=False, allow_null=True)
    image_supp_1     = serializers.ImageField(required=False, allow_null=True)
    image_supp_2     = serializers.ImageField(required=False, allow_null=True)
    image_supp_3     = serializers.ImageField(required=False, allow_null=True)
    image_supp_4     = serializers.ImageField(required=False, allow_null=True)
    reference_sku    = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    def validate_reference_sku(self, value):
        if value is None:
            return None
        value = str(value).strip()
        return value if value else None

    class Meta:
        model  = Flacon
        fields = ['slug',
            'id', 'nom', 'reference_sku',
            'type_flacon',
            'contenance_ml',
            'matiere', 'couleur',
            'hauteur_cm', 'largeur_cm', 'poids_grammes',
            'prix_unitaire', 'stock_quantite',
            'seuil_alerte_stock', 'stock_suffisant',
            'image_principale', 'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4',
            'actif', 'date_creation', 'date_modification',
        ]
        read_only_fields = ['date_creation', 'date_modification']

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        if instance.type_flacon:
            representation['type_flacon'] = TypeFlaconSerializer(instance.type_flacon, context=self.context).data
        representation['image_principale'] = get_image_url(self.context.get('request'), instance.image_principale)
        for i in range(1, 5):
            img_field = f'image_supp_{i}'
            representation[img_field] = get_image_url(self.context.get('request'), getattr(instance, img_field))
        return representation

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_stock_suffisant(self, obj) -> bool:
        return obj.stock_quantite > obj.seuil_alerte_stock


class FlaconAdminSerializer(FlaconSerializer):
    """Flacon avec prix d'achat et bénéfice (admin uniquement)"""
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(FlaconSerializer.Meta):
        fields = FlaconSerializer.Meta.fields + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat and obj.prix_unitaire:
            return str((obj.prix_unitaire - obj.prix_achat).quantize(Decimal('0.01')))
        return None
    
class FlaconPublicSerializer(serializers.ModelSerializer):
    image_principale = serializers.SerializerMethodField()
    stock_suffisant = serializers.SerializerMethodField()

    class Meta:
        model = Flacon
        fields = [
            'id', 'nom', 'slug', 'image_principale',
            'prix_unitaire', 'contenance_ml',
            'stock_quantite', 'stock_suffisant',
            'matiere', 'couleur', 'type_flacon',
        ]

    @extend_schema_field(OpenApiTypes.URI)
    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.image_principale)

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_stock_suffisant(self, obj) -> bool:
        return obj.stock_quantite > obj.seuil_alerte_stock

 
#favori 

from .models import Favori   # en haut du fichier

class FavoriSerializer(serializers.ModelSerializer):
    nom_produit = serializers.SerializerMethodField()
    prix_produit = serializers.SerializerMethodField()
    image_produit = serializers.SerializerMethodField()
    type_produit = serializers.SerializerMethodField()
    slug_produit = serializers.SerializerMethodField()
    id_produit = serializers.SerializerMethodField()
    produit_id = serializers.SerializerMethodField()
    detail_url = serializers.SerializerMethodField()

    inspire_de = serializers.SerializerMethodField()
    video_produit = serializers.SerializerMethodField()

    class Meta:
        model = Favori
        fields = [
            'id', 'date_ajout', 'nom_produit', 'prix_produit', 'image_produit', 'video_produit',
            'type_produit', 'slug_produit', 'id_produit', 'produit_id', 'detail_url',
            'inspire_de'
        ]

    def get_video_produit(self, obj):
        if obj.accessoire:
            return get_image_url(self.context.get('request'), obj.accessoire.video)
        return None

    def get_inspire_de(self, obj):
        if obj.parfum:
            return obj.parfum.inspire_de
        return None

    def get_nom_produit(self, obj):
        if obj.parfum:
            return obj.parfum.nom
        if obj.accessoire:
            return obj.accessoire.nom
        if obj.produit_fini_essence:
            return f"{obj.produit_fini_essence.essence.nom} - {obj.produit_fini_essence.taille_ml}ml"
        return None

    def get_prix_produit(self, obj):
        if obj.parfum:
            return str(obj.parfum.prix_actuel)
        if obj.accessoire:
            return str(obj.accessoire.prix_actuel)
        if obj.produit_fini_essence:
            return str(obj.produit_fini_essence.prix_actuel)
        return None

    def get_image_produit(self, obj):
        request = self.context.get('request')
        image = None
        if obj.parfum and getattr(obj.parfum, 'image_principale', None):
            image = obj.parfum.image_principale
        elif obj.accessoire and getattr(obj.accessoire, 'image_principale', None):
            image = obj.accessoire.image_principale
        elif obj.produit_fini_essence:
            prod = obj.produit_fini_essence
            if getattr(prod, 'image_principale', None):
                image = prod.image_principale
            elif prod.essence and getattr(prod.essence, 'image_principale', None):
                image = prod.essence.image_principale

        if image:
            if request:
                return request.build_absolute_uri(image.url)
            return image.url
        return None

    def get_type_produit(self, obj):
        if obj.produit_fini_essence:
            return 'produit_fini_essence'
        return 'parfum' if obj.parfum else 'accessoire'

    def get_slug_produit(self, obj):
        if obj.parfum:
            return obj.parfum.slug
        if obj.accessoire:
            return obj.accessoire.slug
        if obj.produit_fini_essence and obj.produit_fini_essence.essence:
            return obj.produit_fini_essence.essence.slug
        return None

    def get_id_produit(self, obj):
        if obj.parfum:
            return obj.parfum.id
        if obj.accessoire:
            return obj.accessoire.id
        if obj.produit_fini_essence:
            return obj.produit_fini_essence.id
        return None

    def get_produit_id(self, obj):
        return self.get_id_produit(obj)

    def get_detail_url(self, obj):
        if obj.parfum:
            return f"/api/v1/shop/parfums/{obj.parfum.id}/"
        if obj.accessoire:
            return f"/api/v1/shop/accessoires/{obj.accessoire.id}/"
        if obj.produit_fini_essence:
            return f"/api/v1/shop/produits-essence/{obj.produit_fini_essence.id}/"
        return None


class CategorieParfumSerializer(serializers.ModelSerializer):
    class Meta:
        model = CategorieParfum
        fields = [
            'id', 'nom', 'slug', 'description', 'image', 'ordre_affichage',
            'actif', 'taux_reduction', 'date_debut', 'date_fin',
            'message_promotion', 'date_creation'
        ]
        read_only_fields = ['date_creation']


class PromotionSerializer(serializers.Serializer):
    type_article = serializers.CharField()
    id = serializers.IntegerField()
    slug = serializers.CharField(allow_null=True)
    nom = serializers.CharField()
    marque = serializers.CharField(allow_blank=True)
    image_principale = serializers.CharField(allow_null=True)
    video = serializers.CharField(allow_null=True, required=False)
    prix_original = serializers.DecimalField(max_digits=10, decimal_places=2)
    prix_promotionnel = serializers.DecimalField(max_digits=10, decimal_places=2)
    taux_reduction = serializers.FloatField()
    message_promotion = serializers.CharField(allow_blank=True)
    date_debut = serializers.DateTimeField(allow_null=True)
    date_fin = serializers.DateTimeField(allow_null=True)


class UnifiedBestsellerHotsellerSerializer(serializers.Serializer):
    type_article = serializers.CharField()
    id = serializers.IntegerField()
    slug = serializers.CharField(allow_null=True)
    nom = serializers.CharField()
    marque = serializers.CharField(allow_blank=True, allow_null=True)
    image_principale = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()
    prix_original = serializers.DecimalField(max_digits=10, decimal_places=2)
    prix_actuel = serializers.DecimalField(max_digits=10, decimal_places=2)
    en_promotion = serializers.BooleanField()
    stock_quantite = serializers.IntegerField()
    actif = serializers.BooleanField()
    ventes = serializers.IntegerField()

    @extend_schema_field(OpenApiTypes.STR)
    def get_image_principale(self, obj):
        image_field = obj.get('image_principale_field')
        return get_image_url(self.context.get('request'), image_field)

    @extend_schema_field(OpenApiTypes.STR)
    def get_video(self, obj):
        video_field = obj.get('video_field')
        return get_image_url(self.context.get('request'), video_field)


# ============================================================
# NOTIFICATIONS CATALOGUE
# ============================================================
class NotificationCatalogueSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationCatalogue
        fields = [
            'id',
            'type_produit',
            'product_id',
            'product_name',
            'message',
            'stock_actuel',
            'seuil_alerte',
            'est_lu',
            'est_encore_en_alerte',
            'metadata',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'est_encore_en_alerte']


class NotificationCatalogueUpdateSerializer(serializers.ModelSerializer):
    """Serializer pour marquer une notification comme lue."""
    class Meta:
        model = NotificationCatalogue
        fields = ['est_lu']


class MouvementStockSerializer(serializers.ModelSerializer):
    utilisateur_details = serializers.SerializerMethodField()

    class Meta:
        model = MouvementStock
        fields = [
            'id', 'utilisateur', 'utilisateur_details', 'type_produit',
            'produit_id', 'nom_produit', 'quantite_avant',
            'quantite_apres', 'quantite_ajoutee', 'date_ajout'
        ]
        read_only_fields = fields

    def get_utilisateur_details(self, obj):
        if obj.utilisateur:
            from utilisateur.serializers import UserSerializer
            return UserSerializer(obj.utilisateur, context=self.context).data
        return None


# ============================================================
# SERIALIZERS DIFFUSEURS DE PARFUM
# ============================================================
class DiffuseurParfumSerializer(serializers.ModelSerializer):
    prix_actuel = serializers.SerializerMethodField()
    en_promotion = serializers.SerializerMethodField()
    image_principale = serializers.ImageField(required=False, allow_null=True)
    image_supp_1 = serializers.ImageField(required=False, allow_null=True)
    image_supp_2 = serializers.ImageField(required=False, allow_null=True)
    image_supp_3 = serializers.ImageField(required=False, allow_null=True)
    image_supp_4 = serializers.ImageField(required=False, allow_null=True)
    video = serializers.FileField(required=False, allow_null=True, validators=[validate_short_video])
    reference_sku = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    produits_similaires = serializers.SerializerMethodField()

    def validate_reference_sku(self, value):
        if value is None:
            return None
        value = str(value).strip()
        return value if value else None

    class Meta:
        model = DiffuseurParfum
        fields = [
            'id', 'nom', 'marque', 'slug', 'reference_sku', 'description',
            'prix_unitaire', 'prix_promotionnel', 'prix_actuel', 'en_promotion',
            'date_debut', 'date_fin', 'stock_quantite', 'seuil_alerte_stock',
            'materiau', 'couleur', 'dimensions', 'poids_grammes',
            'image_principale', 'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4',
            'video',
            'actif', 'est_bestseller', 'est_hotseller', 'date_creation', 'date_modification',
            # Attributs physiques/technologiques
            'type_technologie', 'capacite_reservoir_ml', 'type_alimentation',
            'nombre_vitesses', 'est_connecte', 'surface_couverture_m2', 'a_jeux_de_lumiere',
            'produits_similaires',
        ]

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['image_principale'] = get_image_url(self.context.get('request'), instance.image_principale)
        for i in range(1, 5):
            img_field = f'image_supp_{i}'
            representation[img_field] = get_image_url(self.context.get('request'), getattr(instance, img_field))
        representation['video'] = get_image_url(self.context.get('request'), instance.video)
        return representation

    @extend_schema_field(OpenApiTypes.STR)
    def get_prix_actuel(self, obj):
        return formater_prix(obj.prix_actuel)

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_en_promotion(self, obj):
        return obj.prix_promotionnel_effectif is not None

    def get_produits_similaires(self, obj):
        similaires = get_similar_products(obj, DiffuseurParfum, limit=6)
        return DiffuseurParfumSimilaireSerializer(similaires, many=True, context=self.context).data


class DiffuseurParfumSimilaireSerializer(serializers.ModelSerializer):
    prix_actuel = serializers.SerializerMethodField()
    image_principale = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()

    class Meta:
        model = DiffuseurParfum
        fields = ['id', 'nom', 'slug', 'prix_unitaire', 'prix_actuel', 'image_principale', 'video']

    @extend_schema_field(OpenApiTypes.STR)
    def get_prix_actuel(self, obj):
        return formater_prix(obj.prix_actuel)

    @extend_schema_field(OpenApiTypes.STR)
    def get_image_principale(self, obj):
        return get_image_url(self.context.get('request'), obj.image_principale)

    @extend_schema_field(OpenApiTypes.STR)
    def get_video(self, obj):
        return get_image_url(self.context.get('request'), obj.video)


class DiffuseurParfumAdminListSerializer(DiffuseurParfumSerializer):
    """Admin : liste (sans produits similaires, avec prix d'achat et bénéfice)"""
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(DiffuseurParfumSerializer.Meta):
        fields = [f for f in DiffuseurParfumSerializer.Meta.fields if f != 'produits_similaires'] + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat and obj.prix_unitaire:
            return str((obj.prix_unitaire - obj.prix_achat).quantize(Decimal('0.01')))
        return None


class DiffuseurParfumAdminDetailSerializer(DiffuseurParfumSerializer):
    """Admin : détail (avec produits similaires et prix d'achat)"""
    prix_achat = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    benefice_unitaire = serializers.SerializerMethodField()

    class Meta(DiffuseurParfumSerializer.Meta):
        fields = DiffuseurParfumSerializer.Meta.fields + ['prix_achat', 'benefice_unitaire']

    def get_benefice_unitaire(self, obj):
        if obj.prix_achat and obj.prix_unitaire:
            return str((obj.prix_unitaire - obj.prix_achat).quantize(Decimal('0.01')))
        return None


class DiffuseurParfumPublicListSerializer(DiffuseurParfumSerializer):
    """Public : liste (champs réduits, sans infos admin)"""
    class Meta(DiffuseurParfumSerializer.Meta):
        fields = [f for f in DiffuseurParfumSerializer.Meta.fields if f not in (
            'produits_similaires', 'reference_sku',
            'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4',
            'description', 'poids_grammes',
        )]


class DiffuseurParfumPublicDetailSerializer(DiffuseurParfumSerializer):
    """Public : détail complet (sans champs admin)"""
    class Meta(DiffuseurParfumSerializer.Meta):
        fields = [f for f in DiffuseurParfumSerializer.Meta.fields if f not in (
            'reference_sku', 'image_supp_1', 'image_supp_2', 'image_supp_3', 'image_supp_4',
        )]

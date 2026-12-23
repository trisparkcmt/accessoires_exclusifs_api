from datetime import timezone

from django.shortcuts import render, get_object_or_404
from django.http import FileResponse
import random
import string
from decimal import Decimal
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status, mixins
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from django.db import transaction


from orders.models import (
    Panier, 
    PanierLigneParfum, 
    PanierLigneAccessoire, 
    PanierLigneParfumPerso, 
    PanierLigneProduitFiniEssence, 
    PanierLigneEssencePersonnalisee,
    PanierLigneFormatGrosEssence,
    Commande,
    Facture,
    CodePromoAdmin,
    CodePromoVenteGros,
)
from laboratoire.models import ParfumPersonnalise
from orders.utils import get_or_create_panier
from orders.serializers import (
    AjouterParfumSerializer,
    AjouterAccessoireSerializer,
    AjouterProduitFiniEssenceSerializer,
    AjouterFormatGrosEssenceSerializer,
    AjouterEssencePersonnaliseeSerializer,
    AjouterParfumPersoLabSerializer,
    PanierSerializer,
    AppliquerCodePromoSerializer,
    CommandeSerializer,
    PasserCommandeSerializer,
    FactureSerializer,
    AdminFactureSerializer,
    CodePromoAdminSerializer,
    CodePromoVenteGrosSerializer,
    CommanderCompositionDirecteSerializer,
    PasserCommandeCompositionDirecteSerializer
)
from catalogue.vente_gros import (
    HEADER_VENTE_TYPE,
    erreur_eligibilite_vente_gros,
    requete_vente_gros,
)
from utilisateur.permissions import CommandePermission, is_active_serveuse
from rest_framework import viewsets
from rest_framework.permissions import AllowAny, IsAuthenticated, BasePermission
from backend.search import filter_accent_search


def generate_cmd_code(length=4):
    """Génère un code promo unique de type ACC-XXXXXX"""
    chars = string.ascii_uppercase + string.digits
    code = ''.join(random.choice(chars) for _ in range(length))
    return f"CMD-{code}"


def verifier_mode_panier(panier, vente_gros):
    """Empêche le mélange simple/gros si l'option globale est désactivée."""
    from catalogue.models import VenteGrosConfig
    config = VenteGrosConfig.get_solo()
    if config.autoriser_panier_mixte:
        return None
    has_gros = (
        panier.lignes_parfums.filter(vente_gros=True).exists()
        or panier.lignes_produit_fini_essence.filter(vente_gros=True).exists()
        or panier.lignes_formats_gros_essence.exists()
    )
    has_simple = (
        panier.lignes_parfums.filter(vente_gros=False).exists()
        or panier.lignes_produit_fini_essence.filter(vente_gros=False).exists()
        or panier.lignes_accessoires.exists()
        or panier.lignes_parfums_perso.exists()
        or panier.lignes_essence_personnalisee.exists()
        or panier.lignes_diffuseurs.exists()
    )
    if vente_gros and has_simple:
        return Response({'panier': 'Le panier mixte est désactivé : retirez les achats simples avant d’ajouter du gros.'}, status=status.HTTP_400_BAD_REQUEST)
    if not vente_gros and has_gros:
        return Response({'panier': 'Le panier mixte est désactivé : retirez les achats en gros avant d’ajouter un achat simple.'}, status=status.HTTP_400_BAD_REQUEST)
    return None


class PanierDetailView(APIView):
    """
    Récupère le panier actif courant (session ou utilisateur connecté).
    """
    permission_classes = [AllowAny]

    def get(self, request, *args, **kwargs):
        panier_id = request.query_params.get('panier_id')
        panier = get_or_create_panier(request, panier_id)
        # Recalculate totals to ensure promo codes are applied correctly
        panier.recalculer_total()
        return Response(PanierSerializer(panier, context={'request': request}).data)


class AjouterParfumView(APIView):
    """
    Ajoute un parfum au panier actif.
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = AjouterParfumSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        
        panier_id = serializer.validated_data.get('panier_id')
        parfum = serializer.validated_data['parfum_obj']
        quantite = serializer.validated_data['quantite']
        vente_gros = serializer.validated_data.get('vente_gros', False)
        if vente_gros and not requete_vente_gros(request):
            return Response(
                {"detail": f"Les ajouts en gros exigent l'en-tête {HEADER_VENTE_TYPE}: gros."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if vente_gros:
            eligibility_error = erreur_eligibilite_vente_gros('parfum', parfum)
            if eligibility_error:
                return Response(eligibility_error, status=status.HTTP_400_BAD_REQUEST)
        from catalogue.models import prix_unitaire_avec_palier_gros
        
        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, vente_gros)
            if mode_error:
                return mode_error
            prix_unitaire = prix_unitaire_avec_palier_gros(parfum, quantite, parfum.prix_actuel)[0] if vente_gros else parfum.prix_actuel
            
            ligne, created = PanierLigneParfum.objects.get_or_create(
                panier=panier,
                parfum=parfum,
                vente_gros=vente_gros,
                defaults={
                    'prix_unitaire_snapshot': prix_unitaire,
                    'quantite': quantite,
                    'sous_total': parfum.prix_actuel * quantite
                }
            )
            
            if not created:
                total_quantite = ligne.quantite + quantite
                if parfum.stock_quantite < total_quantite:
                    return Response(
                        {"quantite": f"Stock insuffisant. Seulement {parfum.stock_quantite} disponibles (vous en avez déjà {ligne.quantite} dans le panier)."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                ligne.quantite = total_quantite
                ligne.prix_unitaire_snapshot = prix_unitaire_avec_palier_gros(parfum, total_quantite, parfum.prix_actuel)[0] if vente_gros else parfum.prix_actuel
                ligne.save()
            
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class AjouterAccessoireView(APIView):
    """
    Ajoute un accessoire au panier actif.
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = AjouterAccessoireSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        
        panier_id = serializer.validated_data.get('panier_id')
        accessoire = serializer.validated_data['accessoire_obj']
        quantite = serializer.validated_data['quantite']
        
        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, False)
            if mode_error:
                return mode_error
            
            ligne, created = PanierLigneAccessoire.objects.get_or_create(
                panier=panier,
                accessoire=accessoire,
                defaults={
                    'prix_unitaire_snapshot': accessoire.prix_actuel,
                    'quantite': quantite,
                    'sous_total': accessoire.prix_actuel * quantite
                }
            )
            
            if not created:
                total_quantite = ligne.quantite + quantite
                if accessoire.stock_quantite < total_quantite:
                    return Response(
                        {"quantite": f"Stock insuffisant. Seulement {accessoire.stock_quantite} disponibles (vous en avez déjà {ligne.quantite} dans le panier)."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                ligne.quantite = total_quantite
                ligne.prix_unitaire_snapshot = accessoire.prix_actuel
                ligne.save()
            
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class AjouterProduitFiniEssenceView(APIView):
    """
    Ajoute un produit fini essence (essence en flacon) au panier actif.
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = AjouterProduitFiniEssenceSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        
        panier_id = serializer.validated_data.get('panier_id')
        produit = serializer.validated_data['produit_fini_essence_obj']
        quantite = serializer.validated_data['quantite']
        vente_gros = serializer.validated_data.get('vente_gros', False)
        if vente_gros and not requete_vente_gros(request):
            return Response(
                {"detail": f"Les ajouts en gros exigent l'en-tête {HEADER_VENTE_TYPE}: gros."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if vente_gros:
            eligibility_error = erreur_eligibilite_vente_gros('huile', produit)
            if eligibility_error:
                return Response(eligibility_error, status=status.HTTP_400_BAD_REQUEST)
        from catalogue.models import prix_unitaire_avec_palier_gros
        
        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, vente_gros)
            if mode_error:
                return mode_error
            prix_unitaire = prix_unitaire_avec_palier_gros(produit, quantite, produit.prix_actuel)[0] if vente_gros else produit.prix_actuel
            
            ligne, created = PanierLigneProduitFiniEssence.objects.get_or_create(
                panier=panier,
                produit_fini_essence=produit,
                vente_gros=vente_gros,
                defaults={
                    'prix_unitaire_snapshot': prix_unitaire,
                    'quantite': quantite,
                    'sous_total': produit.prix_actuel * quantite
                }
            )
            
            if not created:
                total_quantite = ligne.quantite + quantite
                quantite_ml = Decimal(str(total_quantite)) * Decimal(str(produit.taille_ml))
                if produit.essence.stock_total_ml() < quantite_ml:
                    return Response(
                        {"quantite": f"Stock d'essence insuffisant pour {produit.essence.nom}. (vous en avez déjà {ligne.quantite} dans le panier)."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                ligne.quantite = total_quantite
                ligne.prix_unitaire_snapshot = prix_unitaire_avec_palier_gros(produit, total_quantite, produit.prix_actuel)[0] if vente_gros else produit.prix_actuel
                ligne.save()
            
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class AjouterFormatGrosEssenceView(APIView):
    """Ajoute un format d’essence en gros au panier public du client."""
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        if not requete_vente_gros(request):
            return Response(
                {"detail": f"Les ajouts en gros exigent l'en-tête {HEADER_VENTE_TYPE}: gros."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = AjouterFormatGrosEssenceSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        panier_id = serializer.validated_data.get('panier_id')
        format_gros = serializer.validated_data['format_gros_obj']
        quantite = serializer.validated_data['quantite']
        eligibility_error = erreur_eligibilite_vente_gros('format_essence', format_gros)
        if eligibility_error:
            return Response(eligibility_error, status=status.HTTP_400_BAD_REQUEST)
        from catalogue.models import prix_unitaire_avec_palier_gros

        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, True)
            if mode_error:
                return mode_error
            ligne, created = PanierLigneFormatGrosEssence.objects.get_or_create(
                panier=panier,
                format_gros=format_gros,
                defaults={
                    'quantite': quantite,
                    'prix_unitaire_snapshot': prix_unitaire_avec_palier_gros(format_gros, quantite, format_gros.prix_unitaire)[0],
                    'sous_total': Decimal('0'),
                },
            )
            if not created:
                total_quantite = ligne.quantite + quantite
                volume_total = Decimal(str(total_quantite)) * Decimal(str(format_gros.volume_ml))
                if format_gros.essence.stock_total_ml() < volume_total:
                    return Response({'quantite': f"Stock insuffisant : {format_gros.essence.stock_total_ml()} ml disponibles."}, status=status.HTTP_400_BAD_REQUEST)
                ligne.quantite = total_quantite
                ligne.prix_unitaire_snapshot = prix_unitaire_avec_palier_gros(format_gros, total_quantite, format_gros.prix_unitaire)[0]
                ligne.save()
            panier.recalculer_total()
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class CommanderCompositionDirecteView(APIView):
    """
    Crée un parfum personnalisé et l'ajoute directement au panier (LIA & Borne boutique).
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = CommanderCompositionDirecteSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        panier_id = serializer.validated_data.get('panier_id')
        panier = get_or_create_panier(request, panier_id)
        mode_error = verifier_mode_panier(panier, False)
        if mode_error:
            return mode_error
        
        parfum_perso = serializer.save()
        
        quantite = serializer.validated_data.get('quantite', 1)
        note_client = serializer.validated_data.get('note_client', '')
        
        with transaction.atomic():
            ligne, created = PanierLigneParfumPerso.objects.get_or_create(
                panier=panier,
                parfum_personnalise=parfum_perso,
                defaults={
                    'prix_calcule': parfum_perso.prix_total,
                    'quantite': quantite,
                    'sous_total': parfum_perso.prix_total * quantite,
                    'couleur': parfum_perso.couleur,
                    'nom_sur_flacon': parfum_perso.nom_sur_flacon,
                    'note_client': note_client
                }
            )
            
            if not created:
                ligne.quantite += quantite
                ligne.prix_calcule = parfum_perso.prix_total
                if parfum_perso.couleur:
                    ligne.couleur = parfum_perso.couleur
                if parfum_perso.nom_sur_flacon:
                    ligne.nom_sur_flacon = parfum_perso.nom_sur_flacon
                if note_client:
                    ligne.note_client = note_client
                ligne.save()
            
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class AjouterParfumPersoLabView(APIView):
    """
    Ajoute au panier un parfum personnalisé déjà enregistré dans le labo du client.
    ✔ Requiert d'être connecté (le parfum doit appartenir au client).
    ✔ Le parfum doit avoir enregistre=True (créé via POST /labo/compositions/).

    Payload :
        parfum_personnalise_id  (int, requis)   - ID du ParfumPersonnalise
        quantite                (int, défaut 1) - Nombre d'exemplaires
        panier_id               (int, optionnel) - ID du panier cible
        couleur                 (str, optionnel) - Couleur personnalisée
        nom_sur_flacon          (str, optionnel) - Texte personnalisé sur le flacon
        note_client             (str, optionnel) - Note associée à la ligne
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        serializer = AjouterParfumPersoLabSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        parfum_perso = serializer.validated_data['parfum_perso_obj']
        quantite = serializer.validated_data.get('quantite', 1)
        note_client = serializer.validated_data.get('note_client', '')
        panier_id = serializer.validated_data.get('panier_id')
        couleur = serializer.validated_data.get('couleur') or parfum_perso.couleur
        nom_sur_flacon = serializer.validated_data.get('nom_sur_flacon') or parfum_perso.nom_sur_flacon

        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, False)
            if mode_error:
                return mode_error

            ligne, created = PanierLigneParfumPerso.objects.get_or_create(
                panier=panier,
                parfum_personnalise=parfum_perso,
                defaults={
                    'prix_calcule': parfum_perso.prix_total,
                    'quantite': quantite,
                    'sous_total': parfum_perso.prix_total * quantite,
                    'couleur': couleur,
                    'nom_sur_flacon': nom_sur_flacon,
                    'note_client': note_client
                }
            )

            if not created:
                ligne.quantite += quantite
                ligne.prix_calcule = parfum_perso.prix_total
                ligne.sous_total = ligne.prix_calcule * ligne.quantite
                if couleur:
                    ligne.couleur = couleur
                if nom_sur_flacon:
                    ligne.nom_sur_flacon = nom_sur_flacon
                if note_client:
                    ligne.note_client = note_client
                ligne.save()

            panier.recalculer_total()

        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)



class AjouterEssencePersonnaliseeView(APIView):
    """
    Ajoute une essence personnalisée au panier actif (requiert d'être connecté).
    """
    permission_classes = [AllowAny]


    def post(self, request, *args, **kwargs):
        serializer = AjouterEssencePersonnaliseeSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        
        panier_id = serializer.validated_data.get('panier_id')
        essence_perso = serializer.validated_data['essence_perso_obj']
        quantite = serializer.validated_data['quantite']
        total_prix = serializer.validated_data['total_prix']
        
        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, False)
            if mode_error:
                return mode_error
            
            ligne, created = PanierLigneEssencePersonnalisee.objects.get_or_create(
                panier=panier,
                essence_personnalisee=essence_perso,
                defaults={
                    'prix_calcule': total_prix,
                    'quantite': quantite,
                    'sous_total': total_prix * quantite
                }
            )
            
            if not created:
                ligne.quantite += quantite
                ligne.prix_calcule = total_prix
                ligne.save()
            
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class PanierLigneDetailView(APIView):
    """s
    Modifie la quantité ou supprime une ligne de panier spécifique.
    Le paramètre type_ligne doit être l'un des suivants :
    - 'parfum'
    - 'accessoire'
    - 'produit-fini-essence'
    - 'format-gros-essence'
    - 'parfum-personnalise'
    - 'essence-personnalisee'
    """
    permission_classes = [AllowAny]
    
    def get_model_and_line(self, type_ligne, ligne_id, panier):
        if type_ligne == 'parfum':
            return PanierLigneParfum, PanierLigneParfum.objects.filter(id=ligne_id, panier=panier).first()
        elif type_ligne == 'accessoire':
            return PanierLigneAccessoire, PanierLigneAccessoire.objects.filter(id=ligne_id, panier=panier).first()
        elif type_ligne == 'produit-fini-essence':
            return PanierLigneProduitFiniEssence, PanierLigneProduitFiniEssence.objects.filter(id=ligne_id, panier=panier).first()
        elif type_ligne == 'format-gros-essence':
            return PanierLigneFormatGrosEssence, PanierLigneFormatGrosEssence.objects.filter(id=ligne_id, panier=panier).first()
        elif type_ligne == 'parfum-personnalise':
            return PanierLigneParfumPerso, PanierLigneParfumPerso.objects.filter(id=ligne_id, panier=panier).first()
        elif type_ligne == 'essence-personnalisee':
            return PanierLigneEssencePersonnalisee, PanierLigneEssencePersonnalisee.objects.filter(id=ligne_id, panier=panier).first()
        elif type_ligne == 'diffuseur-parfum':
            from .models import PanierLigneDiffuseurParfum
            return PanierLigneDiffuseurParfum, PanierLigneDiffuseurParfum.objects.filter(id=ligne_id, panier=panier).first()
        return None, None

    def patch(self, request, type_ligne, ligne_id, *args, **kwargs):
        panier_id = request.data.get('panier_id') or request.query_params.get('panier_id')
        panier = get_or_create_panier(request, panier_id)
        
        model_cls, ligne = self.get_model_and_line(type_ligne, ligne_id, panier)
        if not ligne:
            return Response({"detail": f"Ligne de panier '{type_ligne}' avec ID {ligne_id} introuvable dans ce panier."}, status=status.HTTP_404_NOT_FOUND)

        wholesale_kind = None
        if type_ligne == 'parfum' and ligne.vente_gros:
            wholesale_kind = 'parfum'
            wholesale_product = ligne.parfum
        elif type_ligne == 'produit-fini-essence' and ligne.vente_gros:
            wholesale_kind = 'huile'
            wholesale_product = ligne.produit_fini_essence
        elif type_ligne == 'format-gros-essence':
            wholesale_kind = 'format_essence'
            wholesale_product = ligne.format_gros
        if wholesale_kind:
            if not requete_vente_gros(request):
                return Response(
                    {"detail": f"La modification d'une ligne en gros exige l'en-tête {HEADER_VENTE_TYPE}: gros."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            eligibility_error = erreur_eligibilite_vente_gros(
                wholesale_kind, wholesale_product
            )
            if eligibility_error:
                return Response(eligibility_error, status=status.HTTP_400_BAD_REQUEST)

        quantite = request.data.get('quantite')
        if quantite is None:
            return Response({"quantite": "Ce champ est requis."}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            quantite = int(quantite)
            if quantite < 1:
                raise ValueError()
        except ValueError:
            return Response({"quantite": "La quantité doit être un entier supérieur ou égal à 1."}, status=status.HTTP_400_BAD_REQUEST)
            
        # Validation des stocks pour les produits du catalogue
        if type_ligne == 'parfum':
            if ligne.parfum.stock_quantite < quantite:
                return Response({"quantite": f"Stock insuffisant. Seulement {ligne.parfum.stock_quantite} disponibles."}, status=status.HTTP_400_BAD_REQUEST)
        elif type_ligne == 'accessoire':
            if ligne.accessoire.stock_quantite < quantite:
                return Response({"quantite": f"Stock insuffisant. Seulement {ligne.accessoire.stock_quantite} disponibles."}, status=status.HTTP_400_BAD_REQUEST)
        elif type_ligne == 'produit-fini-essence':
            quantite_ml = Decimal(str(quantite)) * Decimal(str(ligne.produit_fini_essence.taille_ml))
            if ligne.produit_fini_essence.essence.stock_total_ml() < quantite_ml:
                return Response({"quantite": f"Stock d'essence insuffisant pour {ligne.produit_fini_essence.essence.nom}."}, status=status.HTTP_400_BAD_REQUEST)
        elif type_ligne == 'format-gros-essence':
            volume = Decimal(str(quantite)) * Decimal(str(ligne.format_gros.volume_ml))
            if ligne.format_gros.essence.stock_total_ml() < volume:
                return Response({"quantite": f"Stock d'essence insuffisant : {ligne.format_gros.essence.stock_total_ml()} ml disponibles."}, status=status.HTTP_400_BAD_REQUEST)
        elif type_ligne == 'diffuseur-parfum':
            if ligne.diffuseur.stock_quantite < quantite:
                return Response({"quantite": f"Stock insuffisant. Seulement {ligne.diffuseur.stock_quantite} disponibles."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            ligne.quantite = quantite
            if type_ligne == 'parfum':
                from catalogue.models import prix_unitaire_avec_palier_gros
                ligne.prix_unitaire_snapshot = (
                    prix_unitaire_avec_palier_gros(ligne.parfum, quantite, ligne.parfum.prix_actuel)[0]
                    if ligne.vente_gros else ligne.parfum.prix_actuel
                )
            elif type_ligne == 'produit-fini-essence':
                from catalogue.models import prix_unitaire_avec_palier_gros
                ligne.prix_unitaire_snapshot = (
                    prix_unitaire_avec_palier_gros(ligne.produit_fini_essence, quantite, ligne.produit_fini_essence.prix_actuel)[0]
                    if ligne.vente_gros else ligne.produit_fini_essence.prix_actuel
                )
            elif type_ligne == 'format-gros-essence':
                from catalogue.models import prix_unitaire_avec_palier_gros
                ligne.prix_unitaire_snapshot = prix_unitaire_avec_palier_gros(
                    ligne.format_gros, quantite, ligne.format_gros.prix_unitaire
                )[0]
            ligne.save()
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)

    def delete(self, request, type_ligne, ligne_id, *args, **kwargs):
        panier_id = request.data.get('panier_id') or request.query_params.get('panier_id')
        panier = get_or_create_panier(request, panier_id)
        
        model_cls, ligne = self.get_model_and_line(type_ligne, ligne_id, panier)
        if not ligne:
            return Response({"detail": f"Ligne de panier '{type_ligne}' avec ID {ligne_id} introuvable dans ce panier."}, status=status.HTTP_404_NOT_FOUND)
            
        with transaction.atomic():
            ligne.delete()
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class AppliquerCodePromoView(APIView):
    """
    Applique un code promo au panier.
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = AppliquerCodePromoSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        
        panier_id = serializer.validated_data.get('panier_id')
        prestataire = serializer.validated_data.get('prestataire_obj')
        promo_admin = serializer.validated_data.get('promo_admin_obj')
        promo_vente_gros = serializer.validated_data.get('promo_vente_gros_obj')
        code_promo = serializer.validated_data['code_promo'].strip()
        
        with transaction.atomic():
            panier = serializer.validated_data.get('panier_obj') or get_or_create_panier(
                request, panier_id
            )
            panier.code_promo_applique = code_promo
            if prestataire:
                panier.prestataire = prestataire
                panier.remise_pourcentage = prestataire.reduction_client_pourcentage
            elif promo_admin:
                panier.prestataire = None
                panier.remise_pourcentage = promo_admin.reduction_pourcentage
            elif promo_vente_gros:
                panier.prestataire = None
                panier.remise_pourcentage = Decimal('0')
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class RetirerCodePromoView(APIView):
    """
    Retire le code promo appliqué au panier.
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        panier_id = request.data.get('panier_id') or request.query_params.get('panier_id')
        
        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            panier.code_promo_applique = ""
            panier.prestataire = None
            panier.remise_pourcentage = 0
            panier.remise_montant = 0
            panier.recalculer_total()
            
        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)


class CommandePagination(PageNumberPagination):
    page_size = 100
    page_size_query_param = 'page_size'
    max_page_size = 1000


class MesCommandesPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200


class CommandeListView(APIView):
    permission_classes = [IsAuthenticated, CommandePermission]

    def get(self, request, *args, **kwargs):
        user = request.user
        
        from utilisateur.permissions import is_active_serveuse, is_active_livreur, is_active_client
        if user.is_superuser or is_active_serveuse(user):
            commandes = Commande.objects.all().order_by('-date_creation')
        elif is_active_livreur(user):
            client = getattr(user, 'client', None)
            livreur = getattr(client, 'livreur', None) if client else None
            if livreur:
                commandes = Commande.objects.filter(livreur=livreur).order_by('-date_creation')
            else:
                commandes = Commande.objects.none()
        elif is_active_client(user):
            client = getattr(user, 'client', None)
            if client:
                commandes = Commande.objects.filter(client=client).order_by('-date_creation')
            else:
                commandes = Commande.objects.none()
        else:
            commandes = Commande.objects.none()
            
        # Filtres par statuts
        statut = request.query_params.get('statut')
        if statut:
            commandes = commandes.filter(statut=statut)
            
        statut_paiement = request.query_params.get('statut_paiement')
        if statut_paiement:
            commandes = commandes.filter(statut_paiement=statut_paiement)
            
        statut_livraison = request.query_params.get('statut_livraison')
        if statut_livraison:
            commandes = commandes.filter(statut_livraison=statut_livraison)

        # Filtre sur les commandes avec au moins une ligne de vente en gros.
        filtre_gros = request.query_params.get('vente_gros', '').lower()
        from django.db.models import Q
        if filtre_gros in ('true', '1', 'oui', 'gros'):
            commandes = commandes.filter(
                Q(lignes_parfums__vente_gros=True)
                | Q(lignes_produit_fini_essence__vente_gros=True)
                | Q(lignes_formats_gros_essence__isnull=False)
            ).distinct()
        elif filtre_gros in ('false', '0', 'non', 'simple'):
            commandes = commandes.exclude(
                Q(lignes_parfums__vente_gros=True)
                | Q(lignes_produit_fini_essence__vente_gros=True)
                | Q(lignes_formats_gros_essence__isnull=False)
            ).distinct()
        elif filtre_gros and filtre_gros not in ('tous', 'all'):
            return Response(
                {'vente_gros': "Valeur invalide. Utilisez true, false ou tous."},
                status=status.HTTP_400_BAD_REQUEST,
            )
            
        # Filtre par nom du client (ou nom complet de livraison)
        nom = request.query_params.get('nom')
        if nom:
            from django.db.models import Q
            commandes = commandes.filter(
                Q(client__user__first_name__icontains=nom) |
                Q(client__user__last_name__icontains=nom) |
                Q(livraison_nom_complet__icontains=nom)
            )
            
        # Recherche générale (numéro de commande, e-mail, téléphone)
        search = request.query_params.get('search')
        if search:
            commandes = filter_accent_search(commandes, search, (
                'numero_commande', 'client__user__email', 'client__user__telephone', 'livraison_telephone',
            ))
            
        # Pagination
        paginator = CommandePagination()
        page = paginator.paginate_queryset(commandes, request, view=self)
        if page is not None:
            serializer = CommandeSerializer(page, many=True, context={'request': request})
            return paginator.get_paginated_response(serializer.data)
            
        serializer = CommandeSerializer(commandes, many=True, context={'request': request})
        return Response(serializer.data)


class MesCommandesView(APIView):
    """
    Retourne la liste paginée (50 par page) de toutes les commandes du client connecté
    avec filtres (statut, statut_paiement, statut_livraison, search, date_debut, date_fin)
    et le détail complet des lignes (parfums, accessoires, essences finies, créations, diffuseurs).
    """
    permission_classes = [IsAuthenticated]
    pagination_class = MesCommandesPagination

    def get(self, request, *args, **kwargs):
        client = getattr(request.user, 'client', None)
        paginator = self.pagination_class()

        if not client:
            page = paginator.paginate_queryset(Commande.objects.none(), request, view=self)
            return paginator.get_paginated_response(page)

        from utilisateur.serializers import MeCommandeSerializer
        commandes = (
            Commande.objects
            .filter(client=client)
            .select_related('livreur', 'prestataire')
            .prefetch_related(
                'lignes_parfums__parfum',
                'lignes_parfums_perso__parfum_personnalise__flacon',
                'lignes_parfums_perso__parfum_personnalise__lignes__essence__essence',
                'lignes_parfums_perso__parfum_personnalise__lignes__essence_personnalisee',
                'lignes_accessoires__accessoire',
                'lignes_produit_fini_essence__produit_fini_essence',
                'lignes_essence_personnalisee__essence_personnalise',
                'lignes_diffuseurs__diffuseur',
            )
            .order_by('-date_creation')
        )

        # Filtres
        statut = request.query_params.get('statut')
        if statut:
            commandes = commandes.filter(statut=statut)

        statut_paiement = request.query_params.get('statut_paiement')
        if statut_paiement:
            commandes = commandes.filter(statut_paiement=statut_paiement)

        statut_livraison = request.query_params.get('statut_livraison')
        if statut_livraison:
            commandes = commandes.filter(statut_livraison=statut_livraison)

        search = request.query_params.get('search')
        if search:
            commandes = filter_accent_search(commandes, search, (
                'numero_commande', 'livraison_telephone', 'livraison_ville', 'livraison_quartier', 'code_promo_utilise',
            ))

        date_debut = request.query_params.get('date_debut')
        if date_debut:
            commandes = commandes.filter(date_creation__date__gte=date_debut)

        date_fin = request.query_params.get('date_fin')
        if date_fin:
            commandes = commandes.filter(date_creation__date__lte=date_fin)

        page = paginator.paginate_queryset(commandes, request, view=self)
        if page is not None:
            serializer = MeCommandeSerializer(page, many=True, context={'request': request})
            return paginator.get_paginated_response(serializer.data)

        serializer = MeCommandeSerializer(commandes, many=True, context={'request': request})
        return Response(serializer.data)


class CommandeDetailView(APIView):
    permission_classes = [IsAuthenticated, CommandePermission]

    def get(self, request, numero, *args, **kwargs):
        commande = get_object_or_404(Commande, numero_commande=numero)
        self.check_object_permissions(request, commande)
        return Response(CommandeSerializer(commande, context={'request': request}).data)

    def patch(self, request, numero, *args, **kwargs):
        commande = get_object_or_404(Commande, numero_commande=numero)
        self.check_object_permissions(request, commande)

        user = request.user
        data = request.data

        from utilisateur.permissions import is_active_serveuse, is_active_livreur
        is_admin_or_serv = user.is_superuser or is_active_serveuse(user)
        is_liv = is_active_livreur(user)
        is_client_owner = hasattr(user, 'client') and commande.client == user.client

        if is_admin_or_serv:
            # 1. Commande annulée -> Figée
            if commande.statut == 'annulée':
                return Response(
                    {"detail": "Cette commande est annulée. Aucune modification de statut n'est possible sur une commande annulée."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 2. Rejet de la tentative de retour à 'en_attente'
            nouveau_statut = data.get('statut')
            if data.get('action') == 'annuler':
                nouveau_statut = 'annulée'
            if nouveau_statut == 'en_attente' and commande.statut != 'en_attente':
                return Response(
                    {"detail": "Dès qu'une commande quitte le statut 'en attente', elle ne peut plus y revenir."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 3. Validation des champs de statut secondaires (livraison, paiement, commission)
            CHAMPS_PROTEGES = {'statut_livraison', 'statut_paiement', 'commission_statut'}
            champs_proteges_demandes = CHAMPS_PROTEGES.intersection(data.keys())

            target_statut = nouveau_statut or commande.statut
            # Les champs secondaires sont modifiables si la commande est 'validée' ou 'livrée'
            statuts_autorises_secondaires = {'validé', 'livrée'}
            if champs_proteges_demandes and target_statut not in statuts_autorises_secondaires:
                if commande.statut == 'en_attente':
                    return Response(
                        {"detail": "Veuillez d'abord mettre la commande au statut 'validé' avant tout autre opération."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                else:
                    return Response(
                        {"detail": "Les statuts de livraison, paiement et commission ne peuvent être modifiés que lorsque la commande est au statut 'validé' ou 'livrée'."},
                        status=status.HTTP_400_BAD_REQUEST
                    )

            # 4. Annulation d'une commande payée interdite
            if commande.statut_paiement == 'payé' and nouveau_statut == 'annulée':
                return Response(
                    {"detail": "Une commande déjà payée ne peut pas être annulée."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Application des modifications autorisées
            allowed_fields = {
                'statut', 'statut_livraison', 'livreur', 'date_livraison_estimee',
                'note_interne', 'motif_echec_livraison', 'frais_livraison',
                'statut_paiement', 'commission_statut'
            }
            update_data = {k: v for k, v in data.items() if k in allowed_fields}
            if data.get('action') == 'annuler':
                update_data['statut'] = 'annulée'

            if 'livreur' in update_data:
                if update_data['livreur'] is not None:
                    from utilisateur.models import Livreur
                    try:
                        livreur_obj = Livreur.objects.get(id=update_data['livreur'])
                        update_data['livreur'] = livreur_obj
                    except (Livreur.DoesNotExist, ValueError):
                        return Response({"livreur": "Livreur introuvable."}, status=status.HTTP_400_BAD_REQUEST)
                else:
                    update_data['livreur'] = None

            for k, v in update_data.items():
                setattr(commande, k, v)

            # Logique automatique : si statut_livraison passe à 'livrée' → paiement = 'payé'
            if update_data.get('statut_livraison') == 'livrée' and 'statut_paiement' not in update_data:
                commande.statut_paiement = 'payé'
                if not commande.date_livraison_reelle:
                    commande.date_livraison_reelle = timezone.now()

            # Logique automatique : si statut_livraison passe à 'échouée' → paiement = 'échoué'
            if update_data.get('statut_livraison') == 'échouée' and 'statut_paiement' not in update_data:
                commande.statut_paiement = 'échoué'

            commande.save()
            return Response(CommandeSerializer(commande, context={'request': request}).data, status=status.HTTP_200_OK)

        elif is_liv:
            statut_paiement = data.get('statut_paiement')
            statut_livraison = data.get('statut_livraison')
            motif_echec = data.get('motif_echec_livraison')

            action = data.get('action')
            motif = data.get('motif')
            if action == 'livrer':
                statut_paiement = 'payé'
                statut_livraison = 'livrée'
            elif action == 'echouer':
                statut_paiement = 'échoué'
                statut_livraison = 'échouée'
                motif_echec = motif

            if commande.statut != 'validé':
                return Response(
                    {"detail": "Vous ne pouvez mettre à jour la livraison que sur une commande au statut 'validé'."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            updated = False
            if statut_paiement is not None:
                if statut_paiement not in ['payé', 'échoué']:
                    return Response({"statut_paiement": "Le livreur peut uniquement définir le paiement sur 'payé' ou 'échoué'."}, status=status.HTTP_400_BAD_REQUEST)
                commande.statut_paiement = statut_paiement
                updated = True

            if statut_livraison is not None:
                if statut_livraison not in ['livrée', 'échouée']:
                    return Response({"statut_livraison": "Le livreur peut uniquement définir la livraison sur 'livrée' ou 'échouée'."}, status=status.HTTP_400_BAD_REQUEST)
                commande.statut_livraison = statut_livraison
                updated = True

                if statut_livraison == 'livrée':
                    commande.statut_paiement = 'payé'
                    commande.statut = 'validé'
                    commande.date_livraison_reelle = timezone.now()
                elif statut_livraison == 'échouée':
                    commande.statut_paiement = 'échoué'

            if motif_echec is not None:
                commande.motif_echec_livraison = motif_echec
                updated = True

            if not updated:
                return Response({"detail": "Aucune modification autorisée pour votre rôle n'a été transmise."}, status=status.HTTP_400_BAD_REQUEST)

            from orders.models import AffectationLivraison
            aff = AffectationLivraison.objects.filter(commande=commande, livreur=user.client.livreur).last()
            if aff:
                if statut_livraison == 'livrée':
                    aff.statut = 'livrée'
                    aff.date_livraison_reelle = commande.date_livraison_reelle
                elif statut_livraison == 'échouée':
                    aff.statut = 'échouée'
                    if motif_echec:
                        aff.motif_echec = motif_echec
                aff.save()

            commande.save()
            return Response(CommandeSerializer(commande, context={'request': request}).data, status=status.HTTP_200_OK)

        elif is_client_owner:
            # Annulation par le client propriétaire
            action = data.get('action')
            nouveau_statut = data.get('statut')
            if nouveau_statut == 'annulée' or action == 'annuler':
                if commande.statut != 'en_attente':
                    return Response(
                        {"detail": "Vous ne pouvez annuler la commande que lorsqu'elle est au statut 'en attente'. Dès qu'elle est validée ou annulée, vous ne pouvez plus l'annuler."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                commande.statut = 'annulée'
                commande.save()
                return Response(CommandeSerializer(commande, context={'request': request}).data, status=status.HTTP_200_OK)
            else:
                return Response(
                    {"detail": "En tant que client, la seule modification autorisée est l'annulation de votre commande en attente."},
                    status=status.HTTP_400_BAD_REQUEST
                )
        else:
            return Response({"detail": "Vous n'avez pas la permission de modifier cette commande."}, status=status.HTTP_403_FORBIDDEN)

    def delete(self, request, numero, *args, **kwargs):
        """
        Permet d'annuler une commande (met son statut à 'annulée' au lieu de supprimer le record).
        Client : autorisé uniquement si la commande est au statut 'en_attente'.
        Admin/Serveuse : autorisé si la commande n'est pas déjà 'annulée'.
        """
        commande = get_object_or_404(Commande, numero_commande=numero)
        self.check_object_permissions(request, commande)

        user = request.user
        from utilisateur.permissions import is_active_serveuse
        is_admin_or_serv = user.is_superuser or is_active_serveuse(user)

        if is_admin_or_serv:
            if commande.statut_paiement == 'payé':
                return Response(
                    {"detail": "Une commande déjà payée ne peut pas être annulée."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if commande.statut == 'annulée':
                return Response(
                    {"detail": "Cette commande est déjà au statut 'annulée' et ne peut plus être annulée."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            commande.statut = 'annulée'
            commande.save()
            return Response(
                {"detail": f"Commande {numero} annulée avec succès.", "statut": commande.statut},
                status=status.HTTP_200_OK
            )

        client = getattr(user, 'client', None)
        if not client or commande.client != client:
            return Response(
                {"detail": "Vous n'êtes pas autorisé à annuler cette commande."},
                status=status.HTTP_403_FORBIDDEN
            )

        if commande.statut != 'en_attente':
            return Response(
                {"detail": "Vous ne pouvez annuler la commande que lorsqu'elle est au statut 'en attente'. Dès qu'elle est validée ou annulée, vous ne pouvez plus l'annuler."},
                status=status.HTTP_400_BAD_REQUEST
            )

        commande.statut = 'annulée'
        commande.save()
        return Response(
            {"detail": f"Votre commande {numero} a été annulée avec succès.", "statut": commande.statut},
            status=status.HTTP_200_OK
        )


class CommandeAnnulerView(APIView):
    """
    Endpoint POST /api/v1/orders/commandes/<numero>/annuler/
    Permet à un client d'annuler sa propre commande (si elle est 'en_attente').
    Permet aussi à l'admin/serveuse d'annuler une commande.
    """
    permission_classes = [IsAuthenticated, CommandePermission]

    def post(self, request, numero, *args, **kwargs):
        commande = get_object_or_404(Commande, numero_commande=numero)
        self.check_object_permissions(request, commande)

        user = request.user
        from utilisateur.permissions import is_active_serveuse
        is_admin_or_serv = user.is_superuser or is_active_serveuse(user)

        if is_admin_or_serv:
            if commande.statut_paiement == 'payé':
                return Response(
                    {"detail": "Une commande déjà payée ne peut pas être annulée."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if commande.statut == 'annulée':
                return Response(
                    {"detail": "Cette commande est déjà au statut 'annulée' et ne peut plus être annulée."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            commande.statut = 'annulée'
            commande.save()
            return Response(
                {"detail": f"Commande {numero} annulée avec succès.", "statut": commande.statut},
                status=status.HTTP_200_OK
            )

        client = getattr(user, 'client', None)
        if not client or commande.client != client:
            return Response(
                {"detail": "Vous n'êtes pas autorisé à annuler cette commande."},
                status=status.HTTP_403_FORBIDDEN
            )

        if commande.statut != 'en_attente':
            return Response(
                {"detail": "Vous ne pouvez annuler la commande que lorsqu'elle est au statut 'en attente'. Dès qu'elle est validée ou annulée, vous ne pouvez plus l'annuler."},
                status=status.HTTP_400_BAD_REQUEST
            )

        commande.statut = 'annulée'
        commande.save()
        return Response(
            {"detail": f"Votre commande {numero} a été annulée avec succès.", "statut": commande.statut},
            status=status.HTTP_200_OK
        )


class PasserCommandeView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = PasserCommandeSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        
        commande = serializer.save()
        return Response(CommandeSerializer(commande, context={'request': request}).data, status=status.HTTP_201_CREATED)


class PasserCommandeCompositionDirecteView(APIView):
    """
    Crée une composition personnalisée sur-mesure et passe la commande immédiatement
    sans affecter ni utiliser le panier d'achat actif de l'utilisateur.
    Tous les champs d'identification/livraison/nom sont facultatifs.
    """
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = PasserCommandeCompositionDirecteSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        commande = serializer.save()
        return Response(CommandeSerializer(commande, context={'request': request}).data, status=status.HTTP_201_CREATED)



class FactureDownloadView(APIView):
    """
    Télécharger le PDF d'une facture.
    Accessible par :
    - Le client propriétaire de la commande.
    - L'administrateur (staff / superuser).
    - La serveuse active.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, numero, *args, **kwargs):
        commande = get_object_or_404(Commande, numero_commande=numero)
        
        # Vérifier si la facture existe
        if not hasattr(commande, 'facture') or not commande.facture:
            return Response(
                {"detail": "Aucune facture disponible pour cette commande. Elle n'est peut-être pas encore payée."},
                status=status.HTTP_404_NOT_FOUND
            )
            
        facture = commande.facture
        user = request.user
        
        # Vérification des droits d'accès
        is_owner = (commande.client and commande.client.user == user)
        is_staff_or_admin = user.is_superuser or user.is_staff
        is_serv = is_active_serveuse(user)
        
        if not (is_owner or is_staff_or_admin or is_serv):
            return Response(
                {"detail": "Vous n'avez pas la permission de consulter cette facture."},
                status=status.HTTP_403_FORBIDDEN
            )
            
        # Renvoyer le fichier PDF
        if not facture.fichier_pdf:
            return Response(
                {"detail": "Le fichier PDF de la facture est introuvable sur le serveur."},
                status=status.HTTP_404_NOT_FOUND
            )
            
        return FileResponse(facture.fichier_pdf, content_type='application/pdf')


class AdminFactureListView(APIView):
    """
    Liste toutes les factures.
    Accessible uniquement par les administrateurs et les serveuses actives.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user = request.user
        is_staff_or_admin = user.is_superuser or user.is_staff
        is_serv = is_active_serveuse(user)
        
        if not (is_staff_or_admin or is_serv):
            return Response(
                {"detail": "Accès réservé aux administrateurs et serveuses actives."},
                status=status.HTTP_403_FORBIDDEN
            )
            
        factures = Facture.objects.select_related(
            'commande',
            'commande__client',
            'commande__client__user'
        ).all().order_by('-date_emission')
        
        # Filtres possibles par recherche de numéro de facture ou de commande
        search = request.query_params.get('search')
        if search:
            factures = filter_accent_search(factures, search, (
                'numero_facture', 'commande__numero_commande', 'commande__client__user__email',
            ))
            
        paginator = CommandePagination() # réutilisation du paginateur de commande
        page = paginator.paginate_queryset(factures, request, view=self)
        if page is not None:
            serializer = AdminFactureSerializer(page, many=True, context={'request': request})
            return paginator.get_paginated_response(serializer.data)
            
        serializer = AdminFactureSerializer(factures, many=True, context={'request': request})
        return Response(serializer.data)


class AdminFactureRenvoyerView(APIView):
    """
    Renvoyer la facture PDF d'une commande par email.
    Accessible uniquement par les administrateurs et les serveuses actives.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, numero_facture, *args, **kwargs):
        user = request.user
        is_staff_or_admin = user.is_superuser or user.is_staff
        is_serv = is_active_serveuse(user)
        
        if not (is_staff_or_admin or is_serv):
            return Response(
                {"detail": "Accès réservé aux administrateurs et serveuses actives."},
                status=status.HTTP_403_FORBIDDEN
            )
            
        facture = get_object_or_404(Facture, numero_facture=numero_facture)
        email_client = facture.commande.client.user.email
        
        if not email_client:
            return Response(
                {"detail": "Le client n'a pas d'adresse e-mail configurée."},
                status=status.HTTP_400_BAD_REQUEST
            )
            
        if not facture.fichier_pdf:
            return Response(
                {"detail": "Le fichier PDF de la facture est introuvable sur le serveur."},
                status=status.HTTP_404_NOT_FOUND
            )
            
        from django.conf import settings
        if not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
            try:
                from orders.tasks import renvoyer_facture_email_async
                renvoyer_facture_email_async.delay(facture.id, email_client)
                return Response(
                    {"detail": f"Facture {facture.numero_facture} renvoyée avec succès à {email_client}."},
                    status=status.HTTP_200_OK
                )
            except Exception:
                pass  # Fallback synchrone ci-dessous

        try:
            from orders.services import envoyer_email_facture
            # Lire le contenu du fichier PDF
            pdf_content = facture.fichier_pdf.read()
            envoyer_email_facture(facture, pdf_content, email_client)
            return Response(
                {"detail": f"Facture {facture.numero_facture} renvoyée avec succès à {email_client}."},
                status=status.HTTP_200_OK
            )
        except Exception as e:
            return Response(
                {"detail": f"Erreur lors de l'envoi de l'e-mail : {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class IsSuperUser(BasePermission):
    """
    Permet l'accès uniquement aux super-utilisateurs.
    """
    def has_permission(self, request, view):
        return request.user and request.user.is_authenticated and request.user.is_superuser


class AdminCodePromoViewSet(viewsets.ModelViewSet):
    """
    CRUD des codes promo réservé au Super-Admin.
    Envoie des notifications FCM/Emails à la création.
    """
    queryset = CodePromoAdmin.objects.all().order_by('-date_creation')
    serializer_class = CodePromoAdminSerializer
    permission_classes = [IsAuthenticated, IsSuperUser]

    def perform_create(self, serializer):
        instance = serializer.save()
        instance.refresh_from_db()
        
        # Envoi de la notification et de l'e-mail de manière asynchrone en arrière-plan
        import threading
        from utilisateur.models import Notification
        from django.core.mail import EmailMultiAlternatives
        from django.template.loader import render_to_string
        from django.utils.html import strip_tags
        from django.conf import settings

        clients = serializer.validated_data.get('clients_autorises', [])
        clients_info = [
            (c.user.email, c.user.first_name or c.user.username, c.user)
            for c in clients if hasattr(c, 'user') and c.user and c.user.email
        ]
        promo_code = instance.code
        pourcentage_val = instance.reduction_pourcentage
        reduction_pourcentage_fmt = int(pourcentage_val) if (pourcentage_val is not None and pourcentage_val % 1 == 0) else pourcentage_val

        def _send_promo_notifications():
            try:
                for email, prenom, user in clients_info:
                    subject = "Nouveau code promo exclusif pour vous !"
                    context = {
                        'prenom': prenom,
                        'user': user,
                        'code_promo': promo_code,
                        'reduction_pourcentage': reduction_pourcentage_fmt,
                        'frontend_url': settings.FRONTEND_URL,
                    }
                    html_content = render_to_string('emails/code_promo_exclusif.html', context)
                    text_content = strip_tags(html_content)
                    
                    from django.core.mail import send_mail
                    send_mail(subject, text_content, settings.DEFAULT_FROM_EMAIL, [email], html_message=html_content, fail_silently=True)

                    Notification.objects.create(
                        recipient=user,
                        type='code_promo_admin',
                        title="Code promo exclusif",
                        message=f"Vous avez reçu le code promo exclusif {promo_code} ({reduction_pourcentage_fmt}% de réduction) !",
                        url='/catalog',
                        metadata={
                            'code_promo': promo_code,
                            'reduction_pourcentage': str(reduction_pourcentage_fmt),
                        }
                    )
            except Exception as err:
                import logging
                logger = logging.getLogger(__name__)
                logger.error(f"[CODE-PROMO-EMAIL] Erreur d'envoi d'emails promo: {err}")

        import sys
        if 'test' in sys.argv:
            _send_promo_notifications()
        else:
            threading.Thread(target=_send_promo_notifications, daemon=True).start()


class AdminCodePromoVenteGrosViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    queryset = CodePromoVenteGros.objects.select_related(
        'client__user', 'panier_source', 'commande_utilisatrice'
    ).order_by('-date_creation')
    serializer_class = CodePromoVenteGrosSerializer
    permission_classes = [IsAuthenticated, IsSuperUser]


# ============================================================
# STATISTIQUES FINANCIÈRES — ADMIN UNIQUEMENT
# ============================================================

class IsAdminUser(BasePermission):
    """Accès réservé aux utilisateurs is_staff (admin / superuser)."""
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_staff)


class AdminStatistiquesBeneficesView(APIView):
    """
    Vue admin-only qui retourne un rapport financier complet :
    
    - Ventes et bénéfices par essence (regroupés par lots, basés sur
      LotEssenceConsommation pour un calcul historique exact).
    - Ventes et bénéfices pour les parfums, accessoires et produits labo.
    - Totaux globaux.
    
    Paramètres de filtrage optionnels :
      ?date_debut=YYYY-MM-DD  &date_fin=YYYY-MM-DD
      ?statut=validé          (filtre sur le statut de commande)
    """
    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request, *args, **kwargs):
        from django.db.models import Sum, Count, Q, F, ExpressionWrapper, DecimalField
        from decimal import Decimal
        from orders.models import (
            Commande,
            CommandeLigneParfum,
            CommandeLigneAccessoire,
            CommandeLigneParfumPerso,
            CommandeProduitFiniEssence,
            CommandeLigneEssencePersonnalisee,
            CommandeLigneDiffuseurParfum,
            CommandeLigneFormatGrosEssence,
            VenteBoutique,
        )
        from catalogue.models import (
            Parfum,
            Accessoire,
            DiffuseurParfum,
            Flacon,
            LotEssence,
        )

        # ---- Filtres de date / statut ----------------------------------------
        date_debut = request.query_params.get('date_debut')
        date_fin   = request.query_params.get('date_fin')
        statut_cmd = request.query_params.get('statut')
        statut_paiement = request.query_params.get('statut_paiement', 'payé')

        # Filtre sur les commandes :
        # Par défaut : toutes les commandes non annulées et PAYÉES (argent encaissé).
        # L'admin peut filtrer par ?statut_paiement=tous pour inclure aussi les commandes non encore payées,
        # ou cibler un statut spécifique (ex: ?statut=en_attente, ?statut=validé, ?statut=livrée, ?statut=tous).
        filtre_commande = ~Q(statut='annulée')
        if statut_paiement and statut_paiement not in ('tous', 'all'):
            filtre_commande &= Q(statut_paiement=statut_paiement)
        if statut_cmd and statut_cmd not in ('tous', 'all'):
            filtre_commande &= Q(statut=statut_cmd)
        if date_debut:
            filtre_commande &= Q(date_creation__date__gte=date_debut)
        if date_fin:
            filtre_commande &= Q(date_creation__date__lte=date_fin)

        commandes_ids = list(Commande.objects.filter(filtre_commande).values_list('id', flat=True))
        nb_commandes = len(commandes_ids)

        # Le filtre « gros » ne retient que les lignes en gros : dans un panier
        # mixte, les ventes au détail ne sont donc pas attribuées au gros.
        type_vente = request.query_params.get('type_vente', 'toutes').lower()
        if type_vente not in ('toutes', 'gros', 'simple'):
            return Response(
                {'type_vente': "Valeur invalide. Valeurs possibles : 'toutes', 'gros', 'simple'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if type_vente == 'gros':
            lignes_parfum = CommandeLigneParfum.objects.filter(commande__in=commandes_ids, vente_gros=True)
            lignes_huile = CommandeProduitFiniEssence.objects.filter(commande__in=commandes_ids, vente_gros=True)
            lignes_essence = CommandeLigneFormatGrosEssence.objects.filter(commande__in=commandes_ids)
            agg_parfum = lignes_parfum.aggregate(nb=Count('id'), quantite=Sum('quantite'), ca=Sum('sous_total'), cout=Sum('prix_achat_total_snapshot'))
            agg_huile = lignes_huile.aggregate(nb=Count('id'), quantite=Sum('quantite'), ca=Sum('sous_total'), cout=Sum('prix_achat_total_snapshot'))
            agg_essence = lignes_essence.aggregate(nb=Count('id'), quantite=Sum('quantite'), ca=Sum('sous_total'), cout=Sum('prix_achat_total_snapshot'))

            def chiffres_gros(agg):
                ca = Decimal(str(agg['ca'] or 0))
                cout = Decimal(str(agg['cout'] or 0))
                return {
                    'nb_lignes': agg['nb'] or 0,
                    'quantite': agg['quantite'] or 0,
                    'chiffre_affaires': str(ca.quantize(Decimal('0.01'))),
                    'cout_total': str(cout.quantize(Decimal('0.01'))),
                    'benefice': str((ca - cout).quantize(Decimal('0.01'))),
                }

            tot_ca = sum((Decimal(str(a['ca'] or 0)) for a in (agg_parfum, agg_huile, agg_essence)), Decimal('0'))
            tot_cout = sum((Decimal(str(a['cout'] or 0)) for a in (agg_parfum, agg_huile, agg_essence)), Decimal('0'))
            nb_commandes_gros = len(set(lignes_parfum.values_list('commande_id', flat=True)) | set(lignes_huile.values_list('commande_id', flat=True)) | set(lignes_essence.values_list('commande_id', flat=True)))
            return Response({
                'filtres_appliques': {
                    'statut_commande': statut_cmd or 'tous', 'statut_paiement': statut_paiement or 'tous',
                    'date_debut': date_debut, 'date_fin': date_fin, 'type_vente': 'gros',
                },
                'nb_commandes': nb_commandes_gros,
                'totaux': {
                    'chiffre_affaires': str(tot_ca.quantize(Decimal('0.01'))),
                    'cout_total': str(tot_cout.quantize(Decimal('0.01'))),
                    'benefice_net': str((tot_ca - tot_cout).quantize(Decimal('0.01'))),
                },
                'par_categorie': {
                    'parfums_gros': chiffres_gros(agg_parfum),
                    'huiles_gros': chiffres_gros(agg_huile),
                    'essences_gros': chiffres_gros(agg_essence),
                },
            })

        # ===================================================================
        # 1. PARFUMS (Maison vs Boutiques partenaires)
        # ===================================================================
        parfums_maison_agg = CommandeLigneParfum.objects.filter(
            commande__in=commandes_ids,
            parfum__boutique__isnull=True
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        parfums_boutiques_agg = CommandeLigneParfum.objects.filter(
            commande__in=commandes_ids,
            parfum__boutique__isnull=False
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        ca_parfums_maison   = Decimal(str(parfums_maison_agg['ca'] or 0))
        cout_parfums_maison = Decimal(str(parfums_maison_agg['cout'] or 0))
        ca_parfums_boutiques   = Decimal(str(parfums_boutiques_agg['ca'] or 0))
        cout_parfums_boutiques = Decimal(str(parfums_boutiques_agg['cout'] or 0))
        ca_parfums   = ca_parfums_maison + ca_parfums_boutiques
        cout_parfums = cout_parfums_maison + cout_parfums_boutiques

        # ===================================================================
        # 2. ACCESSOIRES (Maison vs Boutiques partenaires)
        # ===================================================================
        access_maison_agg = CommandeLigneAccessoire.objects.filter(
            commande__in=commandes_ids,
            accessoire__boutique__isnull=True
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        access_boutiques_agg = CommandeLigneAccessoire.objects.filter(
            commande__in=commandes_ids,
            accessoire__boutique__isnull=False
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        ca_access_maison   = Decimal(str(access_maison_agg['ca'] or 0))
        cout_access_maison = Decimal(str(access_maison_agg['cout'] or 0))
        ca_access_boutiques   = Decimal(str(access_boutiques_agg['ca'] or 0))
        cout_access_boutiques = Decimal(str(access_boutiques_agg['cout'] or 0))
        ca_access   = ca_access_maison + ca_access_boutiques
        cout_access = cout_access_maison + cout_access_boutiques

        # ===================================================================
        # 3. PRODUITS DU LABORATOIRE (Maison uniquement - sans doublon)
        # ===================================================================
        perso_agg = CommandeLigneParfumPerso.objects.filter(
            commande__in=commandes_ids
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        ca_perso   = Decimal(str(perso_agg['ca']   or 0))
        cout_perso = Decimal(str(perso_agg['cout'] or 0))

        pfe_agg = CommandeProduitFiniEssence.objects.filter(
            commande__in=commandes_ids
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        ca_pfe   = Decimal(str(pfe_agg['ca']   or 0))
        cout_pfe = Decimal(str(pfe_agg['cout'] or 0))

        ep_agg = CommandeLigneEssencePersonnalisee.objects.filter(
            commande__in=commandes_ids
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        ca_ep   = Decimal(str(ep_agg['ca']   or 0))
        cout_ep = Decimal(str(ep_agg['cout'] or 0))

        gros_essences_agg = CommandeLigneFormatGrosEssence.objects.filter(
            commande__in=commandes_ids
        ).aggregate(nb=Count('id'), ca=Sum('sous_total'), cout=Sum('prix_achat_total_snapshot'))
        ca_gros_essences = Decimal(str(gros_essences_agg['ca'] or 0))
        cout_gros_essences = Decimal(str(gros_essences_agg['cout'] or 0))

        ca_labo_total = ca_perso + ca_pfe + ca_ep + ca_gros_essences
        cout_labo_total = cout_perso + cout_pfe + cout_ep + cout_gros_essences
        benefice_labo_total = ca_labo_total - cout_labo_total

        # ===================================================================
        # 4. DIFFUSEURS DE PARFUM (Maison uniquement)
        # ===================================================================
        diff_agg = CommandeLigneDiffuseurParfum.objects.filter(
            commande__in=commandes_ids
        ).aggregate(
            nb=Count('id'),
            ca=Sum('sous_total'),
            cout=Sum('prix_achat_total_snapshot'),
        )
        ca_diff   = Decimal(str(diff_agg['ca']   or 0))
        cout_diff = Decimal(str(diff_agg['cout'] or 0))

        # ===================================================================
        # 5. VENTES BOUTIQUES PARTENAIRES (Commissions Admin & Net Boutiques)
        # ===================================================================
        vb_global_agg = VenteBoutique.objects.filter(
            commande__in=commandes_ids
        ).aggregate(
            ca_brut=Sum('montant_brut'),
            commissions=Sum('montant_commission_admin'),
            net_boutiques=Sum('montant_net_boutique'),
        )
        ca_boutiques_brut = Decimal(str(vb_global_agg['ca_brut'] or 0))
        commissions_admin_boutiques = Decimal(str(vb_global_agg['commissions'] or 0))
        net_a_reverser_boutiques = Decimal(str(vb_global_agg['net_boutiques'] or 0))

        # ===================================================================
        # 6. TOTAUX FINANCIERS (Maison, Boutiques, Global Plateforme)
        # ===================================================================
        ca_maison = ca_parfums_maison + ca_access_maison + ca_labo_total + ca_diff
        cout_maison = cout_parfums_maison + cout_access_maison + cout_labo_total + cout_diff
        benefice_maison = ca_maison - cout_maison

        ca_global = ca_maison + ca_boutiques_brut
        cout_global = cout_maison + cout_parfums_boutiques + cout_access_boutiques
        benefice_global = benefice_maison + commissions_admin_boutiques

        # ===================================================================
        # 7. VALEUR EN STOCK DU MARCHAND (basée uniquement sur les prix de vente)
        # ===================================================================
        def _calc_stock_valeur(qs, price_field='prix_unitaire', qty_field='stock_quantite'):
            agg = qs.annotate(
                val=ExpressionWrapper(
                    F(qty_field) * F(price_field),
                    output_field=DecimalField(max_digits=14, decimal_places=2)
                )
            ).aggregate(
                total_valeur=Sum('val'),
                total_quantite=Sum(qty_field)
            )
            v = Decimal(str(agg['total_valeur'] or 0))
            q = agg['total_quantite'] or 0
            return v, q

        # Stock Parfums
        v_parfums_global, q_parfums_global = _calc_stock_valeur(
            Parfum.objects.filter(actif=True, stock_quantite__gt=0)
        )
        v_parfums_maison, q_parfums_maison = _calc_stock_valeur(
            Parfum.objects.filter(boutique__isnull=True, actif=True, stock_quantite__gt=0)
        )
        v_parfums_boutiques, q_parfums_boutiques = _calc_stock_valeur(
            Parfum.objects.filter(boutique__isnull=False, actif=True, stock_quantite__gt=0)
        )

        # Stock Accessoires
        v_access_global, q_access_global = _calc_stock_valeur(
            Accessoire.objects.filter(actif=True, stock_quantite__gt=0)
        )
        v_access_maison, q_access_maison = _calc_stock_valeur(
            Accessoire.objects.filter(boutique__isnull=True, actif=True, stock_quantite__gt=0)
        )
        v_access_boutiques, q_access_boutiques = _calc_stock_valeur(
            Accessoire.objects.filter(boutique__isnull=False, actif=True, stock_quantite__gt=0)
        )

        # Stock Articles Maison (Diffuseurs, Flacons, Essences Labo)
        v_diffuseurs, q_diffuseurs = _calc_stock_valeur(
            DiffuseurParfum.objects.filter(actif=True, stock_quantite__gt=0)
        )
        v_flacons, q_flacons = _calc_stock_valeur(
            Flacon.objects.filter(actif=True, stock_quantite__gt=0)
        )
        v_essences, q_essences_ml = _calc_stock_valeur(
            LotEssence.objects.filter(actif=True, stock_ml__gt=0, essence__actif=True),
            price_field='essence__prix_par_ml',
            qty_field='stock_ml'
        )

        # Totaux de valeur marchande (sans doublon de structure)
        v_maison_totale = v_parfums_maison + v_access_maison + v_diffuseurs + v_flacons + v_essences
        v_boutiques_totale = v_parfums_boutiques + v_access_boutiques
        v_total_global = v_maison_totale + v_boutiques_totale

        # Détail par boutique partenaire
        from utilisateur.models import Boutique as BoutiqueModel
        detail_par_boutique = []
        for bq in BoutiqueModel.objects.filter(statut='actif').order_by('nom'):
            v_p_bq, q_p_bq = _calc_stock_valeur(
                Parfum.objects.filter(boutique=bq, actif=True, stock_quantite__gt=0)
            )
            v_a_bq, q_a_bq = _calc_stock_valeur(
                Accessoire.objects.filter(boutique=bq, actif=True, stock_quantite__gt=0)
            )
            v_tot_bq = v_p_bq + v_a_bq
            detail_par_boutique.append({
                'boutique_id':  bq.id,
                'boutique_nom': bq.nom,
                'ville':        bq.ville,
                'valeur_totale': str(v_tot_bq.quantize(Decimal('0.01'))),
                'parfums': {
                    'valeur_totale':   str(v_p_bq.quantize(Decimal('0.01'))),
                    'quantite_totale': q_p_bq,
                },
                'accessoires': {
                    'valeur_totale':   str(v_a_bq.quantize(Decimal('0.01'))),
                    'quantite_totale': q_a_bq,
                },
            })

        return Response({
            'filtres_appliques': {
                'statut_commande': statut_cmd or 'tous',
                'statut_paiement': statut_paiement or 'tous',
                'date_debut': date_debut,
                'date_fin':   date_fin,
            },
            'nb_commandes': nb_commandes,
            'totaux': {
                'chiffre_affaires': str(ca_global.quantize(Decimal('0.01'))),
                'cout_total':       str(cout_global.quantize(Decimal('0.01'))),
                'benefice_net':     str(benefice_global.quantize(Decimal('0.01'))),
                'boutique_globale_maison': {
                    'description': "Chiffre d'affaires et bénéfices générés exclusivement par les produits propres de la maison.",
                    'chiffre_affaires': str(ca_maison.quantize(Decimal('0.01'))),
                    'cout_total':       str(cout_maison.quantize(Decimal('0.01'))),
                    'benefice_net':     str(benefice_maison.quantize(Decimal('0.01'))),
                },
                'boutiques_partenaires': {
                    'description': "Ventes réalisées par les boutiques partenaires, commissions gagnées par l'admin et montants reversés.",
                    'chiffre_affaires_brut':   str(ca_boutiques_brut.quantize(Decimal('0.01'))),
                    'commission_admin_gagne': str(commissions_admin_boutiques.quantize(Decimal('0.01'))),
                    'net_a_reverser':         str(net_a_reverser_boutiques.quantize(Decimal('0.01'))),
                },
            },
            'par_categorie': {
                'parfums': {
                    'nb_ventes':        (parfums_maison_agg['nb'] or 0) + (parfums_boutiques_agg['nb'] or 0),
                    'chiffre_affaires': str(ca_parfums.quantize(Decimal('0.01'))),
                    'cout_total':       str(cout_parfums.quantize(Decimal('0.01'))),
                    'benefice':         str((ca_parfums - cout_parfums).quantize(Decimal('0.01'))),
                    'maison': {
                        'nb_ventes':        parfums_maison_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_parfums_maison.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_parfums_maison.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_parfums_maison - cout_parfums_maison).quantize(Decimal('0.01'))),
                    },
                    'boutiques': {
                        'nb_ventes':        parfums_boutiques_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_parfums_boutiques.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_parfums_boutiques.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_parfums_boutiques - cout_parfums_boutiques).quantize(Decimal('0.01'))),
                    },
                },
                'accessoires': {
                    'nb_ventes':        (access_maison_agg['nb'] or 0) + (access_boutiques_agg['nb'] or 0),
                    'chiffre_affaires': str(ca_access.quantize(Decimal('0.01'))),
                    'cout_total':       str(cout_access.quantize(Decimal('0.01'))),
                    'benefice':         str((ca_access - cout_access).quantize(Decimal('0.01'))),
                    'maison': {
                        'nb_ventes':        access_maison_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_access_maison.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_access_maison.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_access_maison - cout_access_maison).quantize(Decimal('0.01'))),
                    },
                    'boutiques': {
                        'nb_ventes':        access_boutiques_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_access_boutiques.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_access_boutiques.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_access_boutiques - cout_access_boutiques).quantize(Decimal('0.01'))),
                    },
                },
                'laboratoire': {
                    'nb_ventes':        (perso_agg['nb'] or 0) + (pfe_agg['nb'] or 0) + (ep_agg['nb'] or 0) + (gros_essences_agg['nb'] or 0),
                    'chiffre_affaires': str(ca_labo_total.quantize(Decimal('0.01'))),
                    'cout_total':       str(cout_labo_total.quantize(Decimal('0.01'))),
                    'benefice':         str(benefice_labo_total.quantize(Decimal('0.01'))),
                    'parfums_personnalises': {
                        'nb_ventes':        perso_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_perso.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_perso.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_perso - cout_perso).quantize(Decimal('0.01'))),
                    },
                    'produits_finis_essence': {
                        'nb_ventes':        pfe_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_pfe.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_pfe.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_pfe - cout_pfe).quantize(Decimal('0.01'))),
                    },
                    'formats_gros_essence': {
                        'nb_ventes': gros_essences_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_gros_essences.quantize(Decimal('0.01'))),
                        'cout_total': str(cout_gros_essences.quantize(Decimal('0.01'))),
                        'benefice': str((ca_gros_essences - cout_gros_essences).quantize(Decimal('0.01'))),
                    },
                    'essences_personnalisees': {
                        'nb_ventes':        ep_agg['nb'] or 0,
                        'chiffre_affaires': str(ca_ep.quantize(Decimal('0.01'))),
                        'cout_total':       str(cout_ep.quantize(Decimal('0.01'))),
                        'benefice':         str((ca_ep - cout_ep).quantize(Decimal('0.01'))),
                    },
                },
                'diffuseurs': {
                    'nb_ventes':        diff_agg['nb'] or 0,
                    'chiffre_affaires': str(ca_diff.quantize(Decimal('0.01'))),
                    'cout_total':       str(cout_diff.quantize(Decimal('0.01'))),
                    'benefice':         str((ca_diff - cout_diff).quantize(Decimal('0.01'))),
                },
            },
            'valeur_stock_marchand': {
                'description': "Valeur marchande actuelle du stock calculée uniquement sur la base des prix de vente.",
                'valeur_totale_globale': str(v_total_global.quantize(Decimal('0.01'))),
                'par_categorie_global': {
                    'parfums': {
                        'valeur_totale': str(v_parfums_global.quantize(Decimal('0.01'))),
                        'quantite_totale': q_parfums_global,
                    },
                    'accessoires': {
                        'valeur_totale': str(v_access_global.quantize(Decimal('0.01'))),
                        'quantite_totale': q_access_global,
                    },
                    'diffuseurs': {
                        'valeur_totale': str(v_diffuseurs.quantize(Decimal('0.01'))),
                        'quantite_totale': q_diffuseurs,
                    },
                    'flacons': {
                        'valeur_totale': str(v_flacons.quantize(Decimal('0.01'))),
                        'quantite_totale': q_flacons,
                    },
                    'essences_labo': {
                        'valeur_totale': str(v_essences.quantize(Decimal('0.01'))),
                        'stock_ml_total': str(Decimal(str(q_essences_ml)).quantize(Decimal('0.01'))),
                    },
                },
                'produits_maison': {
                    'valeur_totale': str(v_maison_totale.quantize(Decimal('0.01'))),
                    'parfums': {
                        'valeur_totale': str(v_parfums_maison.quantize(Decimal('0.01'))),
                        'quantite_totale': q_parfums_maison,
                    },
                    'accessoires': {
                        'valeur_totale': str(v_access_maison.quantize(Decimal('0.01'))),
                        'quantite_totale': q_access_maison,
                    },
                    'diffuseurs': {
                        'valeur_totale': str(v_diffuseurs.quantize(Decimal('0.01'))),
                        'quantite_totale': q_diffuseurs,
                    },
                    'flacons': {
                        'valeur_totale': str(v_flacons.quantize(Decimal('0.01'))),
                        'quantite_totale': q_flacons,
                    },
                    'essences_labo': {
                        'valeur_totale': str(v_essences.quantize(Decimal('0.01'))),
                        'stock_ml_total': str(Decimal(str(q_essences_ml)).quantize(Decimal('0.01'))),
                    },
                },
                'produits_boutiques': {
                    'valeur_totale': str(v_boutiques_totale.quantize(Decimal('0.01'))),
                    'quantite_totale': q_parfums_boutiques + q_access_boutiques,
                    'parfums': {
                        'valeur_totale': str(v_parfums_boutiques.quantize(Decimal('0.01'))),
                        'quantite_totale': q_parfums_boutiques,
                    },
                    'accessoires': {
                        'valeur_totale': str(v_access_boutiques.quantize(Decimal('0.01'))),
                        'quantite_totale': q_access_boutiques,
                    },
                    'detail_par_boutique': detail_par_boutique,
                },
            },
        }, status=status.HTTP_200_OK)

# ============================================================
# VIEW — AJOUTER DIFFUSEUR AU PANIER
# ============================================================
class AjouterDiffuseurParfumView(APIView):
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        from .serializers import AjouterDiffuseurParfumSerializer
        from .models import PanierLigneDiffuseurParfum
        from .serializers import PanierSerializer

        serializer = AjouterDiffuseurParfumSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        panier_id = serializer.validated_data.get('panier_id')
        diffuseur = serializer.validated_data['diffuseur_obj']
        quantite = serializer.validated_data['quantite']

        with transaction.atomic():
            panier = get_or_create_panier(request, panier_id)
            mode_error = verifier_mode_panier(panier, False)
            if mode_error:
                return mode_error

            ligne, created = PanierLigneDiffuseurParfum.objects.get_or_create(
                panier=panier,
                diffuseur=diffuseur,
                defaults={
                    'prix_calcule': diffuseur.prix_actuel,
                    'quantite': quantite,
                    'sous_total': diffuseur.prix_actuel * quantite
                }
            )

            if not created:
                total_quantite = ligne.quantite + quantite
                if diffuseur.stock_quantite < total_quantite:
                    return Response(
                        {"quantite": f"Stock insuffisant. Seulement {diffuseur.stock_quantite} disponibles (vous en avez déjà {ligne.quantite} dans le panier)."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                ligne.quantite = total_quantite
                ligne.prix_calcule = diffuseur.prix_actuel
                ligne.save()

            panier.recalculer_total()

        return Response(PanierSerializer(panier, context={'request': request}).data, status=status.HTTP_200_OK)

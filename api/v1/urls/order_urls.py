from django.urls import path, include
from rest_framework.routers import DefaultRouter
from orders.views import (
    PanierDetailView,
    AjouterParfumView,
    AjouterAccessoireView,
    AjouterProduitFiniEssenceView,
    AjouterFormatGrosEssenceView,
    AjouterEssencePersonnaliseeView,
    AjouterParfumPersoLabView,
    PanierLigneDetailView,
    AppliquerCodePromoView,
    RetirerCodePromoView,
    CommandeListView,
    CommandeDetailView,
    CommandeAnnulerView,
    PasserCommandeView,
    PasserCommandeCompositionDirecteView,
    FactureDownloadView,
    AdminFactureListView,
    AdminFactureRenvoyerView,
    AdminCodePromoViewSet,
    AdminCodePromoVenteGrosViewSet,
    CommanderCompositionDirecteView,
    AdminStatistiquesBeneficesView,
    AjouterDiffuseurParfumView,
    MesCommandesView,
)

router = DefaultRouter()
router.register(r'admin/codes-promo', AdminCodePromoViewSet, basename='admin-codes-promo')
router.register(
    r'admin/codes-promo-gros',
    AdminCodePromoVenteGrosViewSet,
    basename='admin-codes-promo-gros',
)

urlpatterns = [
    # Panier
    path('panier/', PanierDetailView.as_view(), name='panier-detail'),
    path('panier/ajouter/parfum/', AjouterParfumView.as_view(), name='panier-ajouter-parfum'),
    path('panier/ajouter/accessoire/', AjouterAccessoireView.as_view(), name='panier-ajouter-accessoire'),
    path('panier/ajouter/produit-fini-essence/', AjouterProduitFiniEssenceView.as_view(), name='panier-ajouter-produit-fini-essence'),
    path('panier/ajouter/format-gros-essence/', AjouterFormatGrosEssenceView.as_view(), name='panier-ajouter-format-gros-essence'),
    path('panier/ajouter/essence-personnalisee/', AjouterEssencePersonnaliseeView.as_view(), name='panier-ajouter-essence-personnalisee'),
    path('panier/ajouter/composition-directe/', CommanderCompositionDirecteView.as_view(), name='panier-ajouter-composition-directe'),
    path('panier/ajouter/parfum-personnalise-labo/', AjouterParfumPersoLabView.as_view(), name='panier-ajouter-parfum-perso-labo'),
    path('panier/ligne/<str:type_ligne>/<int:ligne_id>/', PanierLigneDetailView.as_view(), name='panier-ligne-detail'),
    path('panier/appliquer-promo/', AppliquerCodePromoView.as_view(), name='panier-appliquer-promo'),
    path('panier/retirer-promo/', RetirerCodePromoView.as_view(), name='panier-retirer-promo'),
    path('panier/ajouter/diffuseur-parfum/', AjouterDiffuseurParfumView.as_view(), name='panier-ajouter-diffuseur'),

    # Commandes
    path('commandes/', CommandeListView.as_view(), name='commandes-list'),
    path('mes-commandes/', MesCommandesView.as_view(), name='mes-commandes'),
    path('commandes/mes-commandes/', MesCommandesView.as_view(), name='commandes-mes-commandes'),
    path('commandes/passer/', PasserCommandeView.as_view(), name='commande-passer'),
    path('commandes/passer-composition-directe/', PasserCommandeCompositionDirecteView.as_view(), name='commande-passer-composition-directe'),
    path('commandes/statistiques-benefices/', AdminStatistiquesBeneficesView.as_view(), name='admin-statistiques-benefices'),
    path('commandes/<str:numero>/', CommandeDetailView.as_view(), name='commande-detail'),
    path('commandes/<str:numero>/annuler/', CommandeAnnulerView.as_view(), name='commande-annuler'),

    # Factures
    path('commandes/<str:numero>/facture/', FactureDownloadView.as_view(), name='commande-facture-download'),
    path('admin/factures/', AdminFactureListView.as_view(), name='admin-factures-list'),
    path('admin/factures/<str:numero_facture>/renvoyer/', AdminFactureRenvoyerView.as_view(), name='admin-facture-renvoyer'),

    # Routeur Admin
    path('', include(router.urls)),
]

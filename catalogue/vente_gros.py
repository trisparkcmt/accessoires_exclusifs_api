HEADER_VENTE_TYPE = 'X-Vente-Type'
VALEUR_VENTE_GROS = 'gros'


def requete_vente_gros(request):
    return (
        request.headers.get(HEADER_VENTE_TYPE, '').strip().lower()
        == VALEUR_VENTE_GROS
    )


def reponse_vente_gros(request):
    return requete_vente_gros(request) or request.query_params.get(
        'vente_gros', ''
    ).strip().lower() in {'1', 'true', 'yes'}


def erreur_eligibilite_vente_gros(type_produit, produit, config=None):
    from .models import VenteGrosConfig

    config = config or VenteGrosConfig.get_solo()
    actif_par_type = {
        'parfum': config.vente_gros_parfums_active,
        'huile': config.vente_gros_huiles_active,
        'format_essence': config.vente_gros_essences_active,
    }
    if not actif_par_type[type_produit]:
        return {
            'type_produit': 'La vente en gros est désactivée pour cette famille de produits.'
        }
    if type_produit == 'parfum' and (
        not produit.categorie_id
        or not config.categories_parfum_eligibles.filter(pk=produit.categorie_id).exists()
    ):
        return {
            'produit_id': 'La catégorie de ce parfum n’est pas éligible à la vente en gros.'
        }
    return None

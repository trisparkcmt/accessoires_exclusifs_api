HEADER_VENTE_TYPE = 'X-Vente-Type'
VALEUR_VENTE_GROS = 'gros'


def requete_vente_gros(request):
    return (
        request.headers.get(HEADER_VENTE_TYPE, '').strip().lower()
        == VALEUR_VENTE_GROS
    )


def reponse_vente_gros(request):
    return request.query_params.get('vente_gros', '').strip().lower() in {
        '1', 'true', 'yes'
    }

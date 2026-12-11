from math import ceil

from rest_framework.exceptions import Throttled
from rest_framework.views import exception_handler


IA_ENDPOINTS = {
    '/api/v1/lab/ia-recommandation/',
    '/api/v1/lab/ia-conversations/',
    '/api/v1/lab/ia-conversations/resume/',
}


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    request = context.get('request')

    if (
        response is not None
        and isinstance(exc, Throttled)
        and request is not None
        and request.path in IA_ENDPOINTS
    ):
        retry_after = ceil(exc.wait) if exc.wait is not None else None
        if retry_after is None:
            message = "Vous avez atteint la limite de requêtes de Lia. Veuillez réessayer plus tard."
        elif retry_after < 60:
            message = (
                "Vous avez atteint la limite de requêtes de Lia. "
                f"Veuillez réessayer dans {retry_after} seconde(s)."
            )
        else:
            minutes = ceil(retry_after / 60)
            hours, remaining_minutes = divmod(minutes, 60)
            delay = f"{hours} h {remaining_minutes} min" if hours else f"{minutes} min"
            message = (
                "Vous avez atteint la limite de requêtes de Lia. "
                f"Veuillez réessayer dans environ {delay}."
            )

        response.data = {
            'detail': message,
            'retry_after': retry_after,
        }

    return response

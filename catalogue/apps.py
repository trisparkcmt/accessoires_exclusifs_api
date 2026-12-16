
# catalogue/apps.py
from django.apps import AppConfig


class CatalogueConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name               = 'catalogue'

    def ready(self):
        import catalogue.signals  # ← charge les signals au démarrage
        import backend.search  # enregistre aussi la fonction unaccent pour SQLite

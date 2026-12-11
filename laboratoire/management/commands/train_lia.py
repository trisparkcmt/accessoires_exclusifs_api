from pathlib import Path
from django.core.management.base import BaseCommand

from catalogue.models import Accessoire, DiffuseurParfum, Essence, Flacon, LotEssence, Parfum
from laboratoire.lia_local_model import TRAINING_DATA_PATH, train_and_save_model


class Command(BaseCommand):
    help = "Entraîne le modèle local Lia à partir de lia_training_data.json et optionnellement de l'historique des conversations."

    def add_arguments(self, parser):
        parser.add_argument(
            '--include-conversations',
            action='store_true',
            help="Inclut les échanges passés réussis de IAConversationMessage dans l'entraînement.",
        )
        parser.add_argument(
            '--evaluate',
            action='store_true',
            help="Lance une validation croisée (5-fold) et affiche la précision par intention.",
        )
        parser.add_argument(
            '--data-file',
            type=str,
            default=str(TRAINING_DATA_PATH),
            help="Chemin vers un fichier JSON d'entraînement personnalisé.",
        )

    def handle(self, *args, **options):
        include_conversations = options['include_conversations']
        evaluate = options['evaluate']
        data_file = Path(options['data_file'])

        if not data_file.exists():
            self.stderr.write(self.style.ERROR(f"Fichier d'entraînement introuvable : {data_file}"))
            return

        self.stdout.write(self.style.NOTICE("Entraînement du modèle local Lia en cours..."))

        result = train_and_save_model(
            data_path=data_file,
            include_conversations=include_conversations,
            evaluate=evaluate,
        )

        stats = result['training_stats']
        self.stdout.write(
            self.style.SUCCESS(
                f"Modèle sauvegardé dans {result['model_path']} "
                f"({stats['num_samples']} exemples, {stats['num_classes']} intentions, "
                f"vocabulaire={stats.get('vocab_size', 0)}, "
                f"conversations apprises={stats.get('conversation_samples_added', 0)})."
            )
        )

        if result.get('evaluation'):
            ev = result['evaluation']
            self.stdout.write(
                self.style.SUCCESS(
                    f"Validation croisée (5-fold) : {ev['correct']}/{ev['total']} "
                    f"({ev['accuracy'] * 100:.1f}%)"
                )
            )
            for intent_name, acc in sorted(ev.get('per_class', {}).items()):
                self.stdout.write(f"  - {intent_name}: {acc * 100:.1f}%")

        # Diagnostic rapide du catalogue indexable en direct
        parfums_ok = Parfum.objects.filter(actif=True, stock_quantite__gt=0).count()
        essences_ids = LotEssence.objects.filter(actif=True, stock_ml__gt=0).values_list('essence_id', flat=True).distinct()
        essences_ok = Essence.objects.filter(actif=True, prix_par_ml__gt=0, id__in=essences_ids).count()
        flacons_ok = Flacon.objects.filter(actif=True).count()
        acc_ok = Accessoire.objects.filter(actif=True, stock_quantite__gt=0).count()
        diff_ok = DiffuseurParfum.objects.filter(actif=True, stock_quantite__gt=0).count()

        self.stdout.write(
            "\nCatalogue actif indexé en temps réel :\n"
            f"  - Parfums en stock : {parfums_ok}\n"
            f"  - Essences avec lot en stock : {essences_ok}\n"
            f"  - Flacons actifs : {flacons_ok}\n"
            f"  - Accessoires en stock : {acc_ok}\n"
            f"  - Diffuseurs en stock : {diff_ok}"
        )

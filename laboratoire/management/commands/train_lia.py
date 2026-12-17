from pathlib import Path
from django.core.management.base import BaseCommand, CommandError

from catalogue.models import Accessoire, DiffuseurParfum, Essence, Flacon, LotEssence, Parfum
from laboratoire.lia_local_model import TRAINING_DATA_PATH
from laboratoire.lia_model_lifecycle import prepare_model_candidate


class Command(BaseCommand):
    help = "Prépare un modèle candidat et le compare au modèle actif sans le déployer."

    def add_arguments(self, parser):
        parser.add_argument(
            '--include-conversations',
            action='store_true',
            help="Inclut les échanges passés réussis de IAConversationMessage dans l'entraînement.",
        )
        parser.add_argument(
            '--evaluate',
            action='store_true',
            help="Option conservée pour compatibilité : les diagnostics sont toujours calculés.",
        )
        parser.add_argument(
            '--data-file',
            type=str,
            default=str(TRAINING_DATA_PATH),
            help="Chemin vers un fichier JSON d'entraînement personnalisé.",
        )

    def handle(self, *args, **options):
        include_conversations = options['include_conversations']
        data_file = Path(options['data_file'])

        if not data_file.exists():
            self.stderr.write(self.style.ERROR(f"Fichier d'entraînement introuvable : {data_file}"))
            return

        self.stdout.write(self.style.NOTICE("Préparation d'un candidat Lia; le modèle actif ne sera pas modifié..."))
        try:
            candidate = prepare_model_candidate(
                data_path=data_file,
                include_conversations=include_conversations,
            )
        except Exception as exc:
            raise CommandError(f"Échec de la préparation du candidat Lia : {exc}") from exc

        stats = candidate.training_stats
        report = candidate.evaluation_report
        baseline = report.get('baseline') or {}
        candidate_score = report.get('candidate') or {}
        self.stdout.write(
            self.style.SUCCESS(
                f"Candidat #{candidate.pk} enregistré pour validation admin "
                f"({stats.get('num_samples', 0)} exemples, {stats.get('num_classes', 0)} intentions, "
                f"vocabulaire={stats.get('vocab_size', 0)}, "
                f"conversations apprises={stats.get('conversation_samples_added', 0)}). "
                "Le modèle actif reste inchangé."
            )
        )
        self.stdout.write(
            f"Jeu fixe ({report.get('case_count', 0)} cas) : actif "
            f"{baseline.get('accuracy', 'indisponible')} → candidat "
            f"{candidate_score.get('accuracy', 'indisponible')}; "
            f"prévalidation={'OK' if report.get('passed') else 'régression ou référence absente'}."
        )
        cv = report.get('training_cross_validation') or {}
        if cv:
            self.stdout.write(
                f"Diagnostic croisé des exemples d'entraînement (informatif) : "
                f"{cv.get('correct', 0)}/{cv.get('total', 0)} "
                f"({cv.get('accuracy', 0) * 100:.1f}%)."
            )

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

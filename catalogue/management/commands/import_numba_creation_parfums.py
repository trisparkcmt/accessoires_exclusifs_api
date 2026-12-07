import re
from pathlib import Path

from django.core.files import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalogue.models import CategorieParfum, Parfum, Tag, TagParfum


DEFAULT_SOURCE_DIR = Path(__file__).resolve().parents[3] / "PICT RESULT" / "Parfums"
IMAGE_FIELDS = {
    "Carre 1x1": "image_principale",
    "Portrait 4x5": "image",
    "Story 9x16": "image",
}
SECONDARY_IMAGE_FIELDS = (
    "image_supp_1",
    "image_supp_2",
    "image_supp_3",
    "image_supp_4",
)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
PRICES = {
    10: 4000,
}
PERFUME_FILENAME = re.compile(r"numba-parfum-(\d+)-(.+)", re.IGNORECASE)

PERFUME_PROFILES = {
    1: ("Boisé ambré", "Bergamote, Notes fraîches", "Bois précieux, Epices douces", "Ambre, Musc, Cuir", "mixte", "moyenne", "Toutes saisons", "Quotidien, Soirée", "Sophistiquée, Chaleureuse"),
    2: ("Boisé oriental", "Poivre noir, Agrumes", "Bois d'ébène, Iris", "Encens, Ambre, Musc", "mixte", "forte", "Automne, Hiver", "Soirée, Occasion spéciale", "Mystérieuse, Élégante"),
    3: ("Arômatique boisé", "Lavande, Bergamote", "Sauge, Romarin, Bois", "Cèdre, Musc blanc", "mixte", "moyenne", "Toutes saisons", "Professionnel, Quotidien", "Propre, Moderne"),
    4: ("Floral oriental", "Orange, Mandarine", "Fleur d'oranger, Jasmin", "Vanille, Ambre, Musc", "femme", "forte", "Automne, Hiver", "Soirée, Élégance", "Chaleureuse, Sensuelle"),
    5: ("Oriental ambré", "Safran, Agrumes", "Rose, Résines précieuses", "Ambre, Oud, Vanille", "mixte", "forte", "Automne, Hiver", "Soirée, Cérémonie", "Luxueuse, Envoûtante"),
    6: ("Boisé vert", "Bergamote, Notes vertes", "Muguet, Bois de rose", "Patchouli, Musc, Cèdre", "mixte", "moyenne", "Printemps, Automne", "Quotidien, Bureau", "Naturelle, Raffinée"),
    7: ("Floral épicé", "Poire, Agrumes", "Jasmin, Rose, Epices", "Santal, Musc, Ambre", "femme", "moyenne", "Printemps, Automne", "Sortie, Quotidien", "Romantique, Lumineuse"),
    8: ("Boisé épicé", "Cardamome, Pamplemousse", "Cuir, Poivre rose", "Bois de gaïac, Vanille, Musc", "homme", "forte", "Automne, Hiver", "Soirée, Professionnel", "Charismatique, Intense"),
    9: ("Aromatique frais", "Menthe, Citron, Bergamote", "Lavande, Géranium", "Vétiver, Cèdre, Musc", "homme", "moyenne", "Printemps, Été", "Quotidien, Bureau", "Fraîche, Dynamique"),
    10: ("Fruité gourmand", "Orange, Pêche", "Nectar de fruit, Fleur de jasmin", "Vanille, Caramel, Musc", "femme", "moyenne", "Printemps, Été", "Sortie, Quotidien", "Joyieuse, Ensoleillée"),
    11: ("Boisé musqué", "Néroli, Notes vertes", "Thé, Iris", "Santal, Musc blanc, Cèdre", "mixte", "moyenne", "Toutes saisons", "Quotidien, Bureau", "Calme, Élégante"),
    12: ("Floral musqué", "Mandarine, Pêche", "Tubéreuse, Jasmin", "Musc, Vanille, Bois doux", "femme", "forte", "Printemps, Automne", "Soirée, Élégance", "Féminine, Enveloppante"),
    13: ("Floral poudré", "Poire, Bergamote", "Rose, Iris, Jasmin", "Musc, Cèdre, Ambre", "mixte", "moyenne", "Toutes saisons", "Quotidien, Occasion spéciale", "Douce, Distinguée"),
}


def perfume_profile(number):
    return PERFUME_PROFILES.get(number, (
        "Boisé oriental", "Agrumes, Notes fraîches", "Fleurs, Epices",
        "Bois précieux, Ambre, Musc", "mixte", "moyenne",
        "Toutes saisons", "Quotidien, Soirée", "Élégante, Chaleureuse",
    ))


def perfume_metadata(number, name):
    famille, tete, coeur, fond, genre, intensite, saisons, occasions, humeurs = perfume_profile(number)
    long_description = (
        f"{name} est une création olfactive NUMBA aux accents {famille.lower()}, "
        f"avec des notes de tête en {tete.lower()}, un cœur de {coeur.lower()} "
        f"et une base enveloppante de {fond.lower()}."
    )
    short_description = f"Création NUMBA {famille.lower()}, élégante et personnalisable."
    ia_description = (
        f"Création sur-mesure inspirée par une composition {famille.lower()}. "
        f"Notes de tête: {tete}. Notes de cœur: {coeur}. Notes de fond: {fond}."
    )
    return {
        "famille": famille,
        "notes_tete": tete,
        "notes_coeur": coeur,
        "notes_fond": fond,
        "genre_cible": genre,
        "intensite": intensite,
        "duree": "Longue tenue",
        "description_courte": short_description,
        "description_longue": long_description,
        "description_ia": ia_description,
        "saisons": [value.strip() for value in saisons.split(",")],
        "occasions": [value.strip() for value in occasions.split(",")],
        "humeurs": [value.strip() for value in humeurs.split(",")],
    }


def set_parfum_tags(parfum, metadata):
    tag_values = {
        "Famille olfactive": metadata["famille"],
        "Genre": {"homme": "Homme", "femme": "Femme", "mixte": "Mixte"}[metadata["genre_cible"]],
        "Intensité": metadata["intensite"].capitalize(),
        "Saison": ", ".join(metadata["saisons"]),
        "Occasion": ", ".join(metadata["occasions"]),
        "Humeur": ", ".join(metadata["humeurs"]),
    }
    for tag_name, valeur in tag_values.items():
        tag, _ = Tag.objects.get_or_create(nom=tag_name, defaults={"actif": True})
        relation, created = TagParfum.objects.update_or_create(
            parfum=parfum,
            tag=tag,
            defaults={"valeur": valeur},
        )


def discover_perfumes(source_dir):
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise CommandError(f"Dossier des images introuvable : {source_dir}")

    captures = {}
    for folder_name in IMAGE_FIELDS:
        image_dir = next(
            (path for path in source_dir.iterdir()
             if path.is_dir() and path.name.casefold() == folder_name.casefold()),
            None,
        )
        if image_dir is None:
            raise CommandError(f"Sous-dossier requis introuvable : {folder_name}")

        for image_path in sorted(image_dir.iterdir()):
            if not image_path.is_file() or image_path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            match = PERFUME_FILENAME.fullmatch(image_path.stem)
            if match is None:
                raise CommandError(
                    f"Nom d'image inattendu : {image_path.name}. "
                    "Format attendu : numba-parfum-NN-nom.jpg"
                )

            number, name_part = match.groups()
            number = int(number)
            capture = captures.setdefault(
                number,
                {"name_part": name_part, "images": {}},
            )
            if capture["name_part"].casefold() != name_part.casefold():
                raise CommandError(
                    f"Les images du parfum {number:02d} n'ont pas le même nom de base."
                )

            if folder_name in capture["images"]:
                raise CommandError(
                    f"Plusieurs images trouvées pour le parfum {number:02d} "
                    f"dans {folder_name}."
                )
            capture["images"][folder_name] = image_path

    if not captures:
        raise CommandError(f"Aucune image de parfum trouvée dans : {source_dir}")

    perfumes = {}
    for number, capture in sorted(captures.items()):
        if "Carre 1x1" not in capture["images"]:
            raise CommandError(f"Image carrée manquante pour le parfum {number:02d}.")

        name_part = capture["name_part"]
        selected_images = {
            "image_principale": capture["images"]["Carre 1x1"],
        }

        secondary_paths = []
        for folder_name in ("Portrait 4x5", "Story 9x16"):
            if folder_name in capture["images"]:
                secondary_paths.append(capture["images"][folder_name])

        for field_name, image_path in zip(SECONDARY_IMAGE_FIELDS, secondary_paths):
            selected_images[field_name] = image_path

        perfumes[number] = {
            "name_part": name_part,
            "images": selected_images,
            "number": number,
        }

    return perfumes


def product_name(number, name_part):
    readable_name = " ".join(part.capitalize() for part in name_part.split("-"))
    return f"NUMBA PARFUM {number:02d} - {readable_name}"


class Command(BaseCommand):
    help = (
        "Importe les parfums NUMBA CREATION et leurs images depuis "
        "PICT RESULT/Parfums."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-dir",
            type=Path,
            default=DEFAULT_SOURCE_DIR,
            help="Dossier contenant Carre 1x1, Portrait 4x5 et Story 9x16.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Enregistre les produits et téléverse les images. Sans cette option, simule.",
        )

    def handle(self, *args, **options):
        perfumes = discover_perfumes(options["source_dir"])
        apply_changes = options["apply"]
        self.stdout.write(
            f"{'IMPORT' if apply_changes else 'SIMULATION'} : "
            f"{len(perfumes)} parfums, {len(PRICES)} formats chacun."
        )

        category = None
        if apply_changes:
            category = CategorieParfum.objects.filter(nom__iexact="NUMBA CREATION").first()
            if category is None:
                category = CategorieParfum.objects.create(
                    nom="NUMBA CREATION",
                    description="Créations parfumées NUMBA.",
                    actif=True,
                )

        created_count = 0
        updated_count = 0
        unchanged_count = 0
        for perfume in sorted(perfumes.values(), key=lambda item: item["number"]):
            number = perfume["number"]
            name = product_name(number, perfume["name_part"])
            products = []
            for size, price in PRICES.items():
                existing = Parfum.objects.filter(
                    nom__iexact=name,
                    marque__in=("NUMBA", "NUMBA CREATION"),
                    contenance_ml=size,
                    boutique__isnull=True,
                ).first()
                products.append((size, price, existing))

            self.stdout.write(
                f"{name} : "
                + ", ".join(
                    f"{size} ml = {price} FCFA"
                    f"{' (existant, actualisation possible)' if existing else ''}"
                    for size, price, existing in products
                )
            )
            if not apply_changes:
                created_count += sum(
                    existing is None for _, _, existing in products
                )
                updated_count += sum(
                    existing is not None for _, _, existing in products
                )
                continue

            newly_uploaded = []
            try:
                with transaction.atomic():
                    image_names = {}
                    for field_name, image_path in perfume["images"].items():
                        relative_source_path = image_path.relative_to(
                            options["source_dir"].parent
                        ).as_posix()
                        storage_name = f"numba-creation/{relative_source_path}"
                        if not default_storage.exists(storage_name):
                            with image_path.open("rb") as source_file:
                                storage_name = default_storage.save(
                                    storage_name,
                                    File(source_file, name=image_path.name),
                                )
                            newly_uploaded.append(storage_name)
                        image_names[field_name] = storage_name

                    for size, price, _ in products:
                        parfum = Parfum.objects.filter(
                            nom__iexact=name,
                            marque__in=("NUMBA", "NUMBA CREATION"),
                            contenance_ml=size,
                            boutique__isnull=True,
                        ).first()
                        if parfum is None:
                            metadata = perfume_metadata(number, name)
                            parfum = Parfum.objects.create(
                                categorie=category,
                                nom=name,
                                marque="NUMBA",
                                contenance_ml=size,
                                prix_unitaire=price,
                                actif=True,
                                duree=metadata["duree"],
                                description_courte=metadata["description_courte"],
                                description_longue=metadata["description_longue"],
                                description_ia=metadata["description_ia"],
                                notes_tete=metadata["notes_tete"],
                                notes_coeur=metadata["notes_coeur"],
                                notes_fond=metadata["notes_fond"],
                                genre_cible=metadata["genre_cible"],
                                intensite=metadata["intensite"],
                                **image_names,
                            )
                            set_parfum_tags(parfum, metadata)
                            created_count += 1
                            continue

                        metadata = perfume_metadata(number, name)
                        changed_fields = []
                        if parfum.marque != "NUMBA":
                            parfum.marque = "NUMBA"
                            changed_fields.append("marque")
                        if parfum.categorie_id != category.id:
                            parfum.categorie = category
                            changed_fields.append("categorie")
                        if parfum.prix_unitaire != price:
                            parfum.prix_unitaire = price
                            changed_fields.append("prix_unitaire")
                        metadata_fields = {
                            "duree": metadata["duree"],
                            "description_courte": metadata["description_courte"],
                            "description_longue": metadata["description_longue"],
                            "description_ia": metadata["description_ia"],
                            "notes_tete": metadata["notes_tete"],
                            "notes_coeur": metadata["notes_coeur"],
                            "notes_fond": metadata["notes_fond"],
                            "genre_cible": metadata["genre_cible"],
                            "intensite": metadata["intensite"],
                        }
                        for field_name, value in metadata_fields.items():
                            if getattr(parfum, field_name) != value:
                                setattr(parfum, field_name, value)
                                changed_fields.append(field_name)
                        for field_name, storage_name in image_names.items():
                            if getattr(parfum, field_name).name != storage_name:
                                setattr(parfum, field_name, storage_name)
                                changed_fields.append(field_name)
                        for field_name in SECONDARY_IMAGE_FIELDS:
                            if field_name not in image_names and getattr(parfum, field_name).name:
                                setattr(parfum, field_name, "")
                                changed_fields.append(field_name)
                        if changed_fields:
                            parfum.save(update_fields=changed_fields)
                            updated_count += 1
                        else:
                            unchanged_count += 1
                        set_parfum_tags(parfum, metadata)
            except Exception:
                for storage_name in newly_uploaded:
                    default_storage.delete(storage_name)
                raise

        deprecated_count = 0
        if apply_changes:
            deprecated_count = Parfum.objects.filter(
                marque__in=("NUMBA", "NUMBA CREATION"),
                boutique__isnull=True,
                actif=True,
            ).exclude(contenance_ml=10).update(actif=False)

        self.stdout.write(
            self.style.SUCCESS(
                f"Terminé : {created_count} produit(s) "
                f"{'créé(s)' if apply_changes else 'à créer'}, "
                f"{updated_count} à mettre à jour, "
                f"{unchanged_count} inchangé(s), "
                f"{deprecated_count} ancienne(s) contenance(s) désactivée(s)."
            )
        )

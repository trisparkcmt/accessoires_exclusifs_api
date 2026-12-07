import re
from pathlib import Path

from django.core.files import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalogue.models import Accessoire, Tag, TagAccessoire, TypeAccessoire


DEFAULT_SOURCE_DIR = Path(__file__).resolve().parents[3] / "PICT RESULT"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ACCESSORY_FILENAME = re.compile(r"numba-(\d+)-(.+)", re.IGNORECASE)

BRANDS = (
    "Vacheron Constantin",
    "Patek Philippe",
    "Louis Vuitton",
    "Tommy Hilfiger",
    "Hyper Tech",
    "Casio",
    "Reward",
    "Festina",
    "Encar",
    "Tiscien",
    "Pegasus",
    "Aureole",
    "Pierce",
    "Seiko",
    "Citizen",
    "Lord Elgin",
    "Delvina",
    "Bentley",
    "Kiosk Paris",
    "Ricoh",
    "Phinix",
    "Sandoz",
    "Town",
    "Omega",
    "Breitling",
    "Cartier",
    "Rolex",
)


def readable_name(number, name_part):
    words = name_part.replace("-", " ").strip()
    return f"NUMBA MONTRE {number:02d} - {words.title()}"


def infer_brand(name_part):
    normalized = name_part.lower().replace("-", " ")
    for brand in BRANDS:
        if brand.lower() in normalized:
            return brand
    return "NUMBA"


def infer_metadata(name_part):
    text = name_part.lower().replace("-", " ")

    if any(token in text for token in ("cuir", "bracelet bleu", "bracelets", "marron")):
        matiere = "Cuir"
    elif "acier" in text or "bicolore" in text or "bracelet caoutchouc" in text:
        matiere = "Métal / Caoutchouc"
    else:
        matiere = "Métal"

    color_tokens = (
        ("or rose", "rose"),
        ("doree", "dore", "or"),
        ("bleu", "bleue"),
        ("vert", "verte"),
        ("noir", "noire"),
        ("rouge",),
        ("saumon",),
        ("blanc", "blanche"),
        ("marron",),
    )
    couleur = ""
    for tokens in color_tokens:
        if any(token in text for token in tokens):
            couleur = tokens[0].title()
            break

    if "chronographe" in text or "phases de lune" in text:
        style = "Montre chronographe"
    elif "petite seconde" in text:
        style = "Montre à petite seconde"
    elif "quartz" in text:
        style = "Montre quartz"
    else:
        style = "Montre de luxe"

    return matiere, couleur, style


def discover_accessories(source_dir):
    source_dir = Path(source_dir)
    square_dir = source_dir / "Carre 1x1"
    portrait_dir = source_dir / "Portrait 4x5"

    for folder in (square_dir, portrait_dir):
        if not folder.is_dir():
            raise CommandError(f"Dossier requis introuvable: {folder}")

    accessories = {}
    for folder in (square_dir, portrait_dir):
        for image_path in sorted(folder.iterdir()):
            if not image_path.is_file() or image_path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            match = ACCESSORY_FILENAME.fullmatch(image_path.stem)
            if not match:
                raise CommandError(
                    f"Nom d'image inattendu: {image_path.name}. "
                    "Format attendu: numba-NN-description.jpg"
                )

            number_text, name_part = match.groups()
            number = int(number_text)
            accessory = accessories.setdefault(
                number,
                {"first_number": number, "name_part": name_part, "images": {}},
            )
            if accessory["name_part"] != name_part:
                raise CommandError(
                    f"Les images du numéro {number:02d} n'ont pas le même nom de base."
                )
            accessory["images"][folder.name] = image_path

    if not accessories:
        raise CommandError(f"Aucune image d'accessoire trouvée dans {source_dir}")

    for number, accessory in accessories.items():
        if "Carre 1x1" not in accessory["images"]:
            raise CommandError(f"Image carrée manquante pour la montre {number:02d}.")
        if "Portrait 4x5" not in accessory["images"]:
            raise CommandError(f"Image portrait manquante pour la montre {number:02d}.")
        accessory["selected_images"] = [
            accessory["images"]["Carre 1x1"],
            accessory["images"]["Portrait 4x5"],
        ]

    return accessories


def set_accessory_tags(accessory, metadata):
    tag_values = {
        "Type": "Montre",
        "Marque": metadata["marque"],
        "Matière": metadata["matiere"],
        "Genre": "Mixte",
    }
    if metadata["couleur"]:
        tag_values["Couleur"] = metadata["couleur"]

    for tag_name, valeur in tag_values.items():
        tag, _ = Tag.objects.get_or_create(nom=tag_name, defaults={"actif": True})
        TagAccessoire.objects.update_or_create(
            accessoire=accessory,
            tag=tag,
            defaults={"valeur": valeur},
        )


class Command(BaseCommand):
    help = "Importe les montres NUMBA depuis PICT RESULT/Carre 1x1 et Portrait 4x5."

    def add_arguments(self, parser):
        parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
        parser.add_argument("--price", type=int, default=25000)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        source_dir = options["source_dir"]
        apply_changes = options["apply"]
        price = options["price"]
        accessories = discover_accessories(source_dir)

        self.stdout.write(
            f"{'IMPORT' if apply_changes else 'SIMULATION'}: "
            f"{len(accessories)} montres uniques au prix de {price} FCFA."
        )

        type_montre = None
        if apply_changes:
            type_montre = TypeAccessoire.objects.filter(nom__iexact="Montre").first()
            if type_montre is None:
                type_montre = TypeAccessoire.objects.create(
                    nom="Montre",
                    description="Montres et accessoires horlogers.",
                    actif=True,
                )

        created_count = 0
        updated_count = 0
        unchanged_count = 0

        for accessory_data in sorted(accessories.values(), key=lambda item: item["first_number"]):
            number = accessory_data["first_number"]
            name_part = accessory_data["name_part"]
            name = readable_name(number, name_part)
            brand = infer_brand(name_part)
            matiere, couleur, style = infer_metadata(name_part)

            existing = Accessoire.objects.filter(
                nom__iexact=name,
                marque__iexact=brand,
                boutique__isnull=True,
            ).first()

            metadata = {
                "marque": brand,
                "matiere": matiere,
                "couleur": couleur,
                "style": style,
            }
            self.stdout.write(f"{name}: {price} FCFA{' (existant)' if existing else ''}")

            if not apply_changes:
                if existing:
                    updated_count += 1
                else:
                    created_count += 1
                continue

            description_courte = f"{style} NUMBA, marque {brand}."
            description_longue = (
                f"Cette {style.lower()} {brand} propose un cadran élégant, "
                f"une finition {couleur.lower() if couleur else 'assortie'} "
                f"et une conception en {matiere.lower()}. "
                "Une création destinée à compléter une tenue quotidienne ou élégante."
            )

            newly_uploaded = []
            try:
                with transaction.atomic():
                    image_names = {}
                    for index, image_path in enumerate(accessory_data["selected_images"][:5]):
                        relative_path = image_path.relative_to(source_dir).as_posix()
                        storage_name = f"numba-accessoires/{relative_path}"
                        if not default_storage.exists(storage_name):
                            with image_path.open("rb") as source_file:
                                storage_name = default_storage.save(
                                    storage_name,
                                    File(source_file, name=image_path.name),
                                )
                            newly_uploaded.append(storage_name)
                        field_name = "image_principale" if index == 0 else f"image_supp_{index}"
                        image_names[field_name] = storage_name

                    if existing is None:
                        existing = Accessoire.objects.create(
                            type_accessoire=type_montre,
                            nom=name,
                            marque=brand,
                            matiere=matiere,
                            couleur=couleur,
                            taille="Standard",
                            prix_unitaire=price,
                            stock_quantite=10,
                            actif=True,
                            description_courte=description_courte,
                            description_longue=description_longue,
                            **image_names,
                        )
                        created_count += 1
                    else:
                        changed_fields = []
                        values = {
                            "type_accessoire": type_montre,
                            "marque": brand,
                            "matiere": matiere,
                            "couleur": couleur,
                            "taille": "Standard",
                            "prix_unitaire": price,
                            "description_courte": description_courte,
                            "description_longue": description_longue,
                        }
                        values.update(image_names)
                        for field_name, value in values.items():
                            old_value = getattr(existing, field_name)
                            if hasattr(old_value, "name"):
                                old_value = old_value.name
                            if old_value != value:
                                setattr(existing, field_name, value)
                                changed_fields.append(field_name)
                        for field_name in ("image_supp_1", "image_supp_2", "image_supp_3", "image_supp_4"):
                            if field_name not in image_names and getattr(existing, field_name).name:
                                setattr(existing, field_name, "")
                                changed_fields.append(field_name)
                        if changed_fields:
                            existing.save(update_fields=changed_fields)
                            updated_count += 1
                        else:
                            unchanged_count += 1

                    set_accessory_tags(existing, metadata)
            except Exception:
                for storage_name in newly_uploaded:
                    default_storage.delete(storage_name)
                raise

        self.stdout.write(
            self.style.SUCCESS(
                f"Terminé: {created_count} créé(s), {updated_count} mis à jour, "
                f"{unchanged_count} inchangé(s)."
            )
        )

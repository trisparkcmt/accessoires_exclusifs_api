import csv
import hashlib
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.files import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalogue.models import DiffuseurParfum


DEFAULT_SOURCE_DIR = Path(__file__).resolve().parents[3] / "diffuseur"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
IMAGE_FIELDS = (
    "image_principale",
    "image_supp_1",
    "image_supp_2",
    "image_supp_3",
    "image_supp_4",
)
MANIFEST_FIELDS = (
    "reference_sku",
    "nom",
    "marque",
    "prix_unitaire",
    "stock_quantite",
    "seuil_alerte_stock",
    "description",
    "images",
    "materiau",
    "couleur",
    "dimensions",
    "poids_grammes",
    "type_technologie",
    "capacite_reservoir_ml",
    "type_alimentation",
    "nombre_vitesses",
    "est_connecte",
    "surface_couverture_m2",
    "a_jeux_de_lumiere",
    "actif",
)


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source_file:
        for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unique_images(source_dir):
    """Retourne les photos distinctes (1 par image unique, en ignorant les copies '(1)' identiques)."""
    unique_by_hash = {}
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        file_hash = _file_sha256(path)
        current = unique_by_hash.get(file_hash)
        if current is None or ("(1)" in current.name and "(1)" not in path.name):
            unique_by_hash[file_hash] = path
    return sorted(unique_by_hash.values())


def _write_template(source_dir, manifest_path, overwrite=False):
    if manifest_path.exists() and not overwrite:
        raise CommandError(
            f"Le manifeste existe déjà: {manifest_path}. "
            "Ne le remplace pas sans --force-template."
        )

    images = _unique_images(source_dir)
    if not images:
        raise CommandError(f"Aucune image compatible trouvée dans {source_dir}.")

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("w", encoding="utf-8-sig", newline="") as manifest_file:
        writer = csv.DictWriter(manifest_file, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        for image_path in images:
            writer.writerow({
                "reference_sku": f"NUMBA-DIFF-{hashlib.sha256(image_path.relative_to(source_dir).as_posix().encode('utf-8')).hexdigest()[:12].upper()}",
                "nom": f"Diffuseur NUMBA {image_path.stem}",
                "marque": "NUMBA",
                "prix_unitaire": "35000",
                "stock_quantite": "10",
                "seuil_alerte_stock": "1",
                "images": image_path.relative_to(source_dir).as_posix(),
                "est_connecte": "false",
                "a_jeux_de_lumiere": "false",
                "actif": "true",
            })
    return len(images)


def _parse_bool(value, field_name, row_number):
    normalized = (value or "").strip().lower()
    if normalized in ("true", "1", "yes", "oui"):
        return True
    if normalized in ("false", "0", "no", "non", ""):
        return False
    raise CommandError(f"Ligne {row_number}: valeur booléenne invalide pour {field_name}.")


def _parse_optional_int(value, field_name, row_number):
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise CommandError(f"Ligne {row_number}: {field_name} doit être un entier.") from exc
    if parsed < 0:
        raise CommandError(f"Ligne {row_number}: {field_name} ne peut pas être négatif.")
    return parsed


def _validate_manifest(source_dir, manifest_path):
    if not manifest_path.is_file():
        raise CommandError(
            f"Manifeste absent: {manifest_path}. "
            "Génère-le d'abord avec --write-template, puis renseigne les noms, prix et groupes d'images."
        )

    products = []
    seen_skus = set()
    seen_names = set()
    source_root = source_dir.resolve()

    with manifest_path.open("r", encoding="utf-8-sig", newline="") as manifest_file:
        reader = csv.DictReader(manifest_file)
        missing_fields = set(MANIFEST_FIELDS) - set(reader.fieldnames or [])
        if missing_fields:
            raise CommandError(f"Colonnes manquantes dans le manifeste: {', '.join(sorted(missing_fields))}.")

        for row_number, row in enumerate(reader, start=2):
            sku = (row.get("reference_sku") or "").strip()
            name = (row.get("nom") or "").strip()
            brand = (row.get("marque") or "NUMBA").strip()
            price_text = (row.get("prix_unitaire") or "").strip()
            if not sku or not name or not price_text:
                raise CommandError(
                    f"Ligne {row_number}: reference_sku, nom et prix_unitaire sont obligatoires."
                )
            if sku in seen_skus:
                raise CommandError(f"Ligne {row_number}: référence dupliquée: {sku}.")
            if name.casefold() in seen_names:
                raise CommandError(f"Ligne {row_number}: nom dupliqué: {name}. Chaque photo doit avoir un nom distinct.")
            seen_skus.add(sku)
            seen_names.add(name.casefold())

            try:
                price = Decimal(price_text.replace(",", "."))
            except InvalidOperation as exc:
                raise CommandError(f"Ligne {row_number}: prix_unitaire invalide.") from exc
            if not price.is_finite() or price <= 0:
                raise CommandError(f"Ligne {row_number}: prix_unitaire doit être supérieur à zéro.")

            try:
                stock = int((row.get("stock_quantite") or "0").strip())
            except ValueError as exc:
                raise CommandError(f"Ligne {row_number}: stock_quantite doit être un entier.") from exc
            if stock < 0:
                raise CommandError(f"Ligne {row_number}: stock_quantite ne peut pas être négatif.")
            alert_threshold = _parse_optional_int(row.get("seuil_alerte_stock"), "seuil_alerte_stock", row_number)
            if alert_threshold is None:
                raise CommandError(f"Ligne {row_number}: seuil_alerte_stock est obligatoire.")

            image_paths = []
            for relative_path in (row.get("images") or "").split(";"):
                relative_path = relative_path.strip()
                if not relative_path:
                    continue
                image_path = (source_dir / relative_path).resolve()
                try:
                    image_path.relative_to(source_root)
                except ValueError as exc:
                    raise CommandError(f"Ligne {row_number}: chemin image hors du dossier source.") from exc
                if not image_path.is_file() or image_path.suffix.lower() not in IMAGE_EXTENSIONS:
                    raise CommandError(f"Ligne {row_number}: image introuvable ou non prise en charge: {relative_path}.")
                image_paths.append((relative_path, image_path))

            if not image_paths:
                raise CommandError(f"Ligne {row_number}: ajoute au moins une image.")
            if len(image_paths) > len(IMAGE_FIELDS):
                raise CommandError(f"Ligne {row_number}: maximum {len(IMAGE_FIELDS)} images par diffuseur.")
            if len({relative_path for relative_path, _ in image_paths}) != len(image_paths):
                raise CommandError(f"Ligne {row_number}: une image est répétée dans la liste.")

            technology = (row.get("type_technologie") or "").strip()
            allowed_technologies = {value for value, _ in DiffuseurParfum.TECHNOLOGIE_CHOICES}
            if technology and technology not in allowed_technologies:
                raise CommandError(f"Ligne {row_number}: type_technologie invalide: {technology}.")

            power = (row.get("type_alimentation") or "").strip()
            allowed_power = {value for value, _ in DiffuseurParfum.ALIMENTATION_CHOICES}
            if power and power not in allowed_power:
                raise CommandError(f"Ligne {row_number}: type_alimentation invalide: {power}.")

            weight_text = (row.get("poids_grammes") or "").strip().replace(",", ".")
            try:
                weight = Decimal(weight_text) if weight_text else None
            except InvalidOperation as exc:
                raise CommandError(f"Ligne {row_number}: poids_grammes invalide.") from exc

            products.append({
                "row_number": row_number,
                "reference_sku": sku,
                "nom": name,
                "marque": brand,
                "prix_unitaire": price,
                "stock_quantite": stock,
                "seuil_alerte_stock": alert_threshold,
                "description": (row.get("description") or "").strip(),
                "images": image_paths,
                "materiau": (row.get("materiau") or "").strip(),
                "couleur": (row.get("couleur") or "").strip(),
                "dimensions": (row.get("dimensions") or "").strip(),
                "poids_grammes": weight,
                "type_technologie": technology,
                "capacite_reservoir_ml": _parse_optional_int(row.get("capacite_reservoir_ml"), "capacite_reservoir_ml", row_number),
                "type_alimentation": power,
                "nombre_vitesses": _parse_optional_int(row.get("nombre_vitesses"), "nombre_vitesses", row_number),
                "est_connecte": _parse_bool(row.get("est_connecte"), "est_connecte", row_number),
                "surface_couverture_m2": _parse_optional_int(row.get("surface_couverture_m2"), "surface_couverture_m2", row_number),
                "a_jeux_de_lumiere": _parse_bool(row.get("a_jeux_de_lumiere"), "a_jeux_de_lumiere", row_number),
                "actif": _parse_bool(row.get("actif"), "actif", row_number),
            })

    return products


class Command(BaseCommand):
    help = "Importe les diffuseurs NUMBA et leurs images à partir d'un manifeste CSV."

    def add_arguments(self, parser):
        parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
        parser.add_argument("--manifest", type=Path, default=None)
        parser.add_argument("--write-template", action="store_true")
        parser.add_argument("--force-template", action="store_true")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        source_dir = options["source_dir"]
        if not source_dir.is_dir():
            raise CommandError(f"Dossier source introuvable: {source_dir}")

        manifest_path = options["manifest"] or source_dir / "import_manifest.csv"
        if options["write_template"]:
            if options["apply"]:
                raise CommandError("Utilise --write-template seul, puis complète le CSV avant --apply.")
            count = _write_template(source_dir, manifest_path, overwrite=options["force_template"])
            self.stdout.write(self.style.SUCCESS(
                f"Manifeste créé: {manifest_path} ({count} photos distinctes, une par diffuseur). "
                "Chaque photo distincte correspond à une fiche diffuseur."
            ))
            return

        products = _validate_manifest(source_dir, manifest_path)
        mode = "IMPORT" if options["apply"] else "SIMULATION"
        self.stdout.write(f"{mode}: {len(products)} diffuseur(s) depuis {manifest_path}")
        if not options["apply"]:
            for product in products:
                self.stdout.write(
                    f"{product['reference_sku']} | {product['nom']} | "
                    f"{product['prix_unitaire']} FCFA | {len(product['images'])} image(s)"
                )
            self.stdout.write("Aucune donnée enregistrée. Ajoute --apply pour importer.")
            return

        created_count = 0
        updated_count = 0
        for product in products:
            newly_uploaded = []
            try:
                with transaction.atomic():
                    image_names = {}
                    for field_name, (relative_path, image_path) in zip(IMAGE_FIELDS, product["images"]):
                        image_hash = _file_sha256(image_path)[:10]
                        storage_name = f"diffuseurs/numba/{image_hash}_{image_path.name}"
                        if not default_storage.exists(storage_name):
                            with image_path.open("rb") as source_file:
                                storage_name = default_storage.save(
                                    storage_name,
                                    File(source_file, name=image_path.name),
                                )
                            newly_uploaded.append(storage_name)
                        image_names[field_name] = storage_name

                    diffuseur, created = DiffuseurParfum.objects.get_or_create(
                        reference_sku=product["reference_sku"],
                        defaults={
                            "nom": product["nom"],
                            "marque": product["marque"],
                            "prix_unitaire": product["prix_unitaire"],
                            "stock_quantite": product["stock_quantite"],
                            "seuil_alerte_stock": product["seuil_alerte_stock"],
                            "actif": product["actif"],
                        },
                    )
                    values = {
                        key: value
                        for key, value in product.items()
                        if key in {
                            "nom", "marque", "prix_unitaire", "stock_quantite", "seuil_alerte_stock", "description",
                            "materiau", "couleur", "dimensions", "poids_grammes",
                            "capacite_reservoir_ml", "nombre_vitesses", "est_connecte",
                            "surface_couverture_m2", "a_jeux_de_lumiere", "actif",
                        }
                    }
                    if product["type_technologie"]:
                        values["type_technologie"] = product["type_technologie"]
                    if product["type_alimentation"]:
                        values["type_alimentation"] = product["type_alimentation"]
                    values.update(image_names)

                    changed_fields = []
                    for field_name in IMAGE_FIELDS[1:]:
                        if field_name not in image_names and getattr(diffuseur, field_name).name:
                            setattr(diffuseur, field_name, "")
                            changed_fields.append(field_name)
                    for field_name, value in values.items():
                        current_value = (
                            (getattr(diffuseur, field_name).name or "")
                            if field_name in IMAGE_FIELDS
                            else getattr(diffuseur, field_name)
                        )
                        if current_value != value:
                            setattr(diffuseur, field_name, value)
                            changed_fields.append(field_name)

                    if changed_fields:
                        diffuseur.save(update_fields=changed_fields)
                    if created:
                        created_count += 1
                    else:
                        updated_count += 1
            except Exception:
                for storage_name in newly_uploaded:
                    default_storage.delete(storage_name)
                raise

        self.stdout.write(self.style.SUCCESS(
            f"Terminé: {created_count} créé(s), {updated_count} mis à jour."
        ))

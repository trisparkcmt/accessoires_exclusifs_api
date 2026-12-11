from django.db.models import Count, Q, Case, When, Value, IntegerField


def get_similar_products(instance, model, tag_field='tags', limit=6):
    """
    Sélectionne les produits similaires pour un produit donné :
    - Priorité 1 : Produits ayant les mêmes valeurs de tags (ex: temps=nuit)
    - Priorité 2 : Produits ayant les mêmes tags (tag_id)
    - Priorité 3 : Produits de la même marque (marque)
    - Trier par : Priorité (1 puis 2 puis 3), nombre de valeurs/tags en commun (décroissant), date de création (-date_creation)
    - Limite : 6 produits max.
    """
    if not instance.pk:
        return model.objects.none()

    # 1. Extraction des tag_ids et sous-tokens (tag_id, valeur) associés au produit
    tag_ids = []
    tokens = []
    if hasattr(instance, 'tags_associes'):
        for ta in instance.tags_associes.all():
            tag_ids.append(ta.tag_id)
            if ta.valeur and str(ta.valeur).strip():
                parts = [p.strip() for p in str(ta.valeur).split(',') if p.strip()]
                for part in parts:
                    tokens.append((ta.tag_id, part))
    elif hasattr(instance, tag_field):
        tags_mgr = getattr(instance, tag_field, None)
        if tags_mgr is not None:
            tag_ids = list(tags_mgr.values_list('id', flat=True))

    # 2. Marque du produit
    marque_val = getattr(instance, 'marque', None)
    has_marque = bool(marque_val and str(marque_val).strip() and str(marque_val).strip().lower() != 'non indiquée')

    if not tag_ids and not tokens and not has_marque:
        return model.objects.none()

    qs = model.objects.filter(actif=True).exclude(pk=instance.pk)

    q_tag_valeurs = Q()
    for tag_id, val in tokens:
        q_tag_valeurs |= (Q(tags_associes__tag_id=tag_id) & Q(tags_associes__valeur__icontains=val))

    if tag_ids:
        if hasattr(model, 'tags_associes'):
            q_tags = Q(tags_associes__tag_id__in=tag_ids)
        elif hasattr(model, tag_field):
            q_tags = Q(**{f'{tag_field}__id__in': tag_ids})
        else:
            q_tags = Q(pk__in=[])
    else:
        q_tags = Q(pk__in=[])

    q_marque = Q(marque__iexact=marque_val.strip()) if has_marque else Q(pk__in=[])

    filter_q = Q()
    if tokens:
        filter_q |= q_tag_valeurs
    if tag_ids:
        filter_q |= q_tags
    if has_marque:
        filter_q |= q_marque

    if not filter_q:
        return model.objects.none()

    qs = qs.filter(filter_q)

    annotation_kwargs = {}
    if tokens:
        annotation_kwargs['communs_valeurs'] = Count('tags_associes', filter=q_tag_valeurs, distinct=True)
    else:
        annotation_kwargs['communs_valeurs'] = Value(0)

    if tag_ids:
        if hasattr(model, 'tags_associes'):
            annotation_kwargs['communs_tags'] = Count('tags_associes', filter=q_tags, distinct=True)
        else:
            annotation_kwargs['communs_tags'] = Count(tag_field, filter=q_tags, distinct=True)
    else:
        annotation_kwargs['communs_tags'] = Value(0)

    when_clauses = []
    if tokens:
        when_clauses.append(When(communs_valeurs__gt=0, then=Value(1)))
    if tag_ids:
        when_clauses.append(When(communs_tags__gt=0, then=Value(2)))
    if has_marque:
        when_clauses.append(When(q_marque, then=Value(3)))

    if when_clauses:
        annotation_kwargs['priority'] = Case(
            *when_clauses,
            default=Value(4),
            output_field=IntegerField()
        )
        qs = qs.annotate(**annotation_kwargs).order_by('priority', '-communs_valeurs', '-communs_tags', '-date_creation')
    else:
        return model.objects.none()

    return qs.distinct()[:limit]


# ============================================================
# COMPRESSION ET CONVERSION DES IMAGES EN WEBP (QUALITÉ 80%)
# ============================================================
import io
import os
from PIL import Image, ImageOps
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile


def compress_image_to_webp(image_field, max_dimension=1600, quality=80):
    """
    Compress et convertit une image de type ImageField au format WebP.
    - Qualité : 80%
    - Dimension max : 1600px par défaut (garde le ratio d'aspect)
    - Gestion de l'orientation EXIF
    - Conservation de la transparence pour PNG/RGBA
    """
    if not image_field:
        return None

    try:
        file_obj = getattr(image_field, 'file', None)
        if not file_obj:
            return None
    except Exception:
        return None

    # Vérification si c'est un nouveau fichier uploadé
    filename = getattr(image_field, 'name', '') or ''
    if filename.startswith(('http://', 'https://')):
        return None
    is_uploaded = isinstance(file_obj, UploadedFile)
    is_webp = filename.lower().endswith('.webp')

    # Si le fichier n'est pas nouvellement uploadé et est déjà en .webp, ne pas recompresser
    if not is_uploaded and is_webp:
        return None

    try:
        if hasattr(file_obj, 'seek'):
            file_obj.seek(0)

        img = Image.open(file_obj)

        # Orientation EXIF automatique
        img = ImageOps.exif_transpose(img)

        # Gestion du mode couleur (Transparence vs RGB)
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            img = img.convert('RGBA')
        else:
            img = img.convert('RGB')

        # Redimensionnement si > max_dimension
        w, h = img.size
        if w > max_dimension or h > max_dimension:
            img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)

        # Enregistrement WebP en mémoire avec qualité 80%
        output = io.BytesIO()
        img.save(output, format='WEBP', quality=quality, optimize=True)
        output.seek(0)

        # Génération du nouveau nom de fichier avec extension .webp
        base_name = os.path.splitext(os.path.basename(filename))[0] if filename else 'image'
        new_filename = f"{base_name}.webp"

        return ContentFile(output.getvalue(), name=new_filename)
    except Exception:
        return None


def compress_model_images(instance, image_field_names, max_dimension=1600, quality=80):
    """
    Parcourt tous les champs d'images spécifiés d'un modèle et les compresse en WebP (qualité 80%).
    À appeler dans un signal pre_save.
    """
    for field_name in image_field_names:
        image_field = getattr(instance, field_name, None)
        if image_field:
            new_content = compress_image_to_webp(image_field, max_dimension=max_dimension, quality=quality)
            if new_content:
                image_field.save(new_content.name, new_content, save=False)


# ============================================================
# VALIDATION ET COMPRESSION VIDÉO (MAX 5 SECONDES)
# ============================================================
import json as _json
import shutil
import subprocess
import tempfile
from django.core.exceptions import ValidationError

ALLOWED_VIDEO_EXTENSIONS = {'.mp4', '.mov', '.webm', '.m4v', '.avi', '.mkv', '.3gp'}
MAX_VIDEO_DURATION_SECONDS = 5.0


def _probe_video_file(file_path):
    """Retourne (has_video_stream, duration_seconds) via ffprobe."""
    ffprobe_bin = shutil.which('ffprobe')
    if not ffprobe_bin:
        return True, None
    cmd = [
        ffprobe_bin,
        '-v', 'error',
        '-show_entries', 'format=duration:stream=codec_type,duration',
        '-of', 'json',
        file_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if res.returncode != 0:
        return False, None
    try:
        info = _json.loads(res.stdout or '{}')
    except Exception:
        return False, None

    streams = info.get('streams') or []
    video_streams = [s for s in streams if s.get('codec_type') == 'video']
    if not video_streams:
        return False, None

    raw_dur = (info.get('format') or {}).get('duration')
    if raw_dur in (None, 'N/A', ''):
        raw_dur = video_streams[0].get('duration')
    try:
        duration = float(raw_dur) if raw_dur not in (None, 'N/A', '') else None
    except (TypeError, ValueError):
        duration = None
    return True, duration


def get_video_duration_seconds(file_obj):
    """
    Extrait la durée (en secondes) d'un fichier vidéo uploadé ou FieldFile.
    Lève ValidationError si le fichier n'est pas une vidéo exploitable.
    """
    if not file_obj:
        return None

    # Utiliser directement le chemin temporaire si disponible
    tmp_path = None
    if hasattr(file_obj, 'temporary_file_path'):
        try:
            tmp_path = file_obj.temporary_file_path()
        except Exception:
            tmp_path = None

    if tmp_path and os.path.exists(tmp_path):
        has_video, duration = _probe_video_file(tmp_path)
        if not has_video:
            raise ValidationError("Le fichier vidéo est invalide ou ne contient pas de flux vidéo.")
        return duration

    filename = getattr(file_obj, 'name', '') or 'video.mp4'
    _, ext = os.path.splitext(os.path.basename(filename))
    ext = ext if ext.lower() in ALLOWED_VIDEO_EXTENSIONS else '.mp4'

    is_uploaded_file = isinstance(file_obj, UploadedFile)
    opened_here = False
    tmp_file = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
    try:
        if not is_uploaded_file and hasattr(file_obj, 'open'):
            try:
                file_obj.open('rb')
                opened_here = True
            except Exception:
                pass
        if hasattr(file_obj, 'seek'):
            try:
                file_obj.seek(0)
            except Exception:
                pass

        if hasattr(file_obj, 'chunks'):
            for chunk in file_obj.chunks():
                tmp_file.write(chunk)
        else:
            raw = file_obj.read()
            if raw:
                tmp_file.write(raw)
        tmp_file.flush()
        tmp_file.close()

        has_video, duration = _probe_video_file(tmp_file.name)
        if not has_video:
            raise ValidationError("Le fichier vidéo est invalide ou ne contient pas de flux vidéo.")
        return duration
    finally:
        if hasattr(file_obj, 'seek'):
            try:
                file_obj.seek(0)
            except Exception:
                pass
        if opened_here and hasattr(file_obj, 'close'):
            try:
                file_obj.close()
            except Exception:
                pass
        try:
            os.unlink(tmp_file.name)
        except OSError:
            pass


def validate_short_video(uploaded_file, max_duration=MAX_VIDEO_DURATION_SECONDS):
    """
    Valide le format et la durée maximale (<= 5 secondes) d'une vidéo uploadée.
    """
    if not uploaded_file or isinstance(uploaded_file, str):
        return

    filename = getattr(uploaded_file, 'name', '') or ''
    if filename.startswith(('http://', 'https://')):
        return

    # Éviter de re-bloquer un FieldFile déjà compressé en base lors d'un full_clean() sans ré-upload
    if not isinstance(uploaded_file, UploadedFile) and filename.lower().endswith('_compressed.mp4'):
        return

    _, ext = os.path.splitext(os.path.basename(filename))
    content_type = (getattr(uploaded_file, 'content_type', '') or '').lower()
    if ext and ext.lower() not in ALLOWED_VIDEO_EXTENSIONS and not content_type.startswith('video/'):
        raise ValidationError(
            "Format vidéo non supporté. Formats acceptés : MP4, MOV, WebM, M4V, AVI, MKV, 3GP."
        )

    duration = get_video_duration_seconds(uploaded_file)
    if duration is None:
        raise ValidationError("Impossible de vérifier la durée de la vidéo. Vérifiez que le fichier est valide.")
    if duration > float(max_duration) + 0.05:
        raise ValidationError(
            f"La vidéo ne doit pas dépasser {int(max_duration)} secondes (durée détectée : {duration:.1f} s)."
        )


def compress_video_to_mp4(video_field, max_duration=MAX_VIDEO_DURATION_SECONDS):
    """
    Compresse une vidéo en MP4 (H.264 + AAC, max 720p, +faststart, tronquée à max_duration s)
    et retourne un ContentFile prêt à être sauvegardé.
    """
    if not video_field or not getattr(video_field, 'name', None):
        return None
    filename = video_field.name
    if filename.startswith(('http://', 'https://')):
        return None

    ffmpeg_bin = shutil.which('ffmpeg')
    if not ffmpeg_bin:
        return None

    _, ext = os.path.splitext(os.path.basename(filename))
    ext = ext if ext.lower() in ALLOWED_VIDEO_EXTENSIONS else '.mp4'
    base_name = os.path.splitext(os.path.basename(filename))[0] or 'video'
    if base_name.endswith('_compressed'):
        return None

    in_tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
    out_tmp = tempfile.NamedTemporaryFile(suffix='.mp4', delete=False)
    out_tmp.close()

    try:
        video_field.open('rb')
        try:
            while True:
                chunk = video_field.read(65536)
                if not chunk:
                    break
                in_tmp.write(chunk)
        finally:
            video_field.close()
        in_tmp.flush()
        in_tmp.close()

        cmd = [
            ffmpeg_bin,
            '-y',
            '-i', in_tmp.name,
            '-t', str(float(max_duration)),
            '-vf', "scale='min(720,iw)':-2",
            '-c:v', 'libx264',
            '-preset', 'fast',
            '-crf', '28',
            '-pix_fmt', 'yuv420p',
            '-movflags', '+faststart',
            '-c:a', 'aac',
            '-b:a', '96k',
            out_tmp.name,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode != 0 or not os.path.exists(out_tmp.name) or os.path.getsize(out_tmp.name) == 0:
            return None

        with open(out_tmp.name, 'rb') as fh:
            compressed_bytes = fh.read()
        return ContentFile(compressed_bytes, name=f"{base_name}_compressed.mp4")
    finally:
        for p in (in_tmp.name, out_tmp.name):
            try:
                os.unlink(p)
            except OSError:
                pass





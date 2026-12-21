import json
import logging
import os
import re

import requests
from django.conf import settings
from backend.search import filter_accent_search, normalize_search_text
from google import genai
from google.genai import types

from catalogue.models import Parfum, Essence, Accessoire, Flacon, Ingredient, DiffuseurParfum, LotEssence

logger = logging.getLogger(__name__)


def normaliser_reponse_composition(reponse_dict):
    """Normalise la réponse IA pour respecter la logique métier du laboratoire."""
    if not isinstance(reponse_dict, dict):
        return reponse_dict

    # Normalisation de flacon_id (en entier)
    if 'flacon_id' in reponse_dict:
        try:
            reponse_dict['flacon_id'] = int(reponse_dict['flacon_id']) if reponse_dict['flacon_id'] is not None else 0
        except (ValueError, TypeError):
            reponse_dict['flacon_id'] = 0

    essences = []
    vus_essences = set()
    for item in (reponse_dict.get('essences_pre_faites', []) or []):
        # Fallback : si l'IA retourne un simple entier ou une chaîne numérique (ex: [11, 12] ou ["11", "12"])
        if isinstance(item, (int, float, str)) and not isinstance(item, bool):
            try:
                item_id = int(item)
                item = {'id': item_id, 'quantite_ml': 1.0}
                print(f"[NORMALISE] Essence plain ID/string détectée ({item_id}), convertie en dict.", flush=True)
            except (ValueError, TypeError):
                pass

        if not isinstance(item, dict):
            continue

        item_norm = dict(item)
        raw_id = item_norm.get('id')
        try:
            e_id = int(raw_id) if raw_id is not None else None
        except (ValueError, TypeError):
            continue

        if not e_id or e_id in vus_essences:
            continue

        # Vérifier si l'essence existe réellement en BD et est active
        if not Essence.objects.filter(id=e_id, actif=True).exists():
            print(f"[NORMALISE] Essence ID {e_id} ignorée (inexistante en BD ou inactive).", flush=True)
            continue

        vus_essences.add(e_id)
        item_norm['id'] = e_id

        try:
            item_norm['quantite_ml'] = round(float(item_norm.get('quantite_ml', 0) or 0), 2)
        except (TypeError, ValueError):
            item_norm['quantite_ml'] = 0.0

        if item_norm['quantite_ml'] <= 0:
            item_norm['quantite_ml'] = 1.0
        essences.append(item_norm)

    reponse_dict['essences_pre_faites'] = essences
    reponse_dict['ingredients_sur_mesure'] = []

    def _dedup_ids(valeur):
        valeurs = []
        vus = set()
        for item in valeur or []:
            identifiant = item.get('id') if isinstance(item, dict) else item
            try:
                identifiant = int(identifiant) if identifiant is not None else None
            except (ValueError, TypeError):
                continue

            if identifiant is None or identifiant in vus:
                continue
            vus.add(identifiant)
            valeurs.append(identifiant)
        return valeurs

    reponse_dict['accessoires'] = _dedup_ids(reponse_dict.get('accessoires', []))
    reponse_dict['diffuseurs'] = _dedup_ids(reponse_dict.get('diffuseurs', []))
    reponse_dict['parfums_existants_recommandes'] = _dedup_ids(reponse_dict.get('parfums_existants_recommandes', []))
    return reponse_dict


def ajuster_composition_45_percent(reponse_dict):
    """
    Ajuste de façon 100% déterministe en Python les quantités (en ml) d'une composition sur mesure
    pour que leur somme égale EXACTEMENT 45% de la contenance du flacon choisi.
    Les compositions sur mesure doivent être composées uniquement d'essences.
    """
    if not isinstance(reponse_dict, dict):
        return reponse_dict

    reponse_dict = normaliser_reponse_composition(reponse_dict)

    flacon_id = reponse_dict.get('flacon_id', 0)
    essences = reponse_dict.get('essences_pre_faites', []) or []
    ingredients = reponse_dict.get('ingredients_sur_mesure', []) or []

    print(f"\n[ENGINE 45%] Debut de l'ajustement. Flacon ID: {flacon_id}, Essences: {len(essences)}, Ingredients: {len(ingredients)}", flush=True)

    if not flacon_id or not essences:
        print(f"[ENGINE 45%] Pas de creation sur mesure detectee (flacon_id=0 ou vide).", flush=True)
        reponse_dict['flacon_id'] = 0
        reponse_dict['essences_pre_faites'] = []
        reponse_dict['ingredients_sur_mesure'] = []
        return reponse_dict

    try:
        flacon = Flacon.objects.get(id=flacon_id, actif=True)
    except Flacon.DoesNotExist:
        flacon = Flacon.objects.filter(actif=True).order_by('-contenance_ml').first()
        if not flacon:
            print(f"[ENGINE 45%] Aucun flacon actif en base !", flush=True)
            reponse_dict['flacon_id'] = 0
            reponse_dict['essences_pre_faites'] = []
            reponse_dict['ingredients_sur_mesure'] = []
            return reponse_dict
        reponse_dict['flacon_id'] = flacon.id

    volume_cible = round(float(flacon.contenance_ml) * 0.45, 2)
    total_elements = len(essences)
    print(f"[ENGINE 45%] Flacon trouve: {flacon.nom} ({flacon.contenance_ml}ml). Volume cible (45%): {volume_cible}ml", flush=True)

    if total_elements == 0:
        reponse_dict['flacon_id'] = 0
        return reponse_dict

    somme_fournie = 0.0
    for e in essences:
        if isinstance(e, dict):
            somme_fournie += float(e.get('quantite_ml', 0) or 0)

    print(f"[ENGINE 45%] Volume fourni par l'IA: {somme_fournie}ml", flush=True)

    if somme_fournie <= 0:
        part_egale = round(volume_cible / total_elements, 2)
        total_attribue = 0.0

        for idx, e in enumerate(essences):
            if isinstance(e, dict):
                if idx == total_elements - 1:
                    e['quantite_ml'] = round(volume_cible - total_attribue, 2)
                else:
                    e['quantite_ml'] = part_egale
                    total_attribue += part_egale
    else:
        total_ajuste = 0.0
        for idx, e in enumerate(essences):
            if not isinstance(e, dict):
                continue
            if idx == len(essences) - 1:
                q_ajustee = round(volume_cible - total_ajuste, 2)
            else:
                q_orig = float(e.get('quantite_ml', 0) or 0)
                q_ajustee = round((q_orig / somme_fournie) * volume_cible, 2)
                total_ajuste += q_ajustee
            e['quantite_ml'] = q_ajustee

    print(f"[ENGINE 45%] Ajustement termine avec succes. Essences: {essences}", flush=True)
    return reponse_dict


# --- TOOLS PYTHON POUR FUNCTION CALLING ---

# --- TOOLS PYTHON POUR FUNCTION CALLING ---

def tool_rechercher_parfums(notes=None, budget_max=None, contenance_ml=None, **kwargs):
    """Recherche des parfums dans la base de données."""
    print(f"\n[TOOL CALL] tool_rechercher_parfums - Parametres: notes={notes}, budget_max={budget_max}, contenance_ml={contenance_ml}", flush=True)
    base_qs = Parfum.objects.filter(actif=True, stock_quantite__gt=0)
    queryset = base_qs
    has_filter = False

    GENERIC_WORDS = {'personalized', 'personnalise', 'perfume', 'parfum', 'custom', 'sur-mesure', 'sur', 'mesure', 'good', 'morning', '50ml', '100ml', 'want', 'like', 'need'}
    cleaned_notes = notes
    if notes and isinstance(notes, str):
        words = [w for w in normalize_search_text(notes).split() if w not in GENERIC_WORDS and len(w) > 2]
        cleaned_notes = " ".join(words) if words else None

    if cleaned_notes:
        has_filter = True
        queryset = filter_accent_search(queryset, cleaned_notes, (
            'nom', 'notes_tete', 'notes_coeur', 'notes_fond',
            'description_courte', 'description_longue', 'description_ia', 'tags__nom',
        ))
    if budget_max is not None:
        has_filter = True
        try:
            queryset = queryset.filter(prix_unitaire__lte=float(budget_max))
        except (ValueError, TypeError):
            pass
    if contenance_ml is not None:
        has_filter = True
        try:
            queryset = queryset.filter(contenance_ml=int(contenance_ml))
        except (ValueError, TypeError):
            pass

    if not queryset.exists():
        print(f"[TOOL FALLBACK] tool_rechercher_parfums: Aucun parfum avec icontains strict. Recherche olfactive intelligente...", flush=True)
        try:
            from laboratoire.lia_local_model import (
                _build_parfum_candidates,
                _score_catalogue_candidates,
                extraire_contraintes,
                get_loaded_model,
            )
            lexicon = get_loaded_model().get('olfactory_lexicon', {})
            constraints = extraire_contraintes(str(notes or ''))
            if budget_max is not None:
                constraints['budget_max_fcfa'] = int(float(budget_max))
            scored = _score_catalogue_candidates(
                str(notes or ''),
                _build_parfum_candidates(budget_max=constraints.get('budget_max_fcfa') or 0),
                constraints,
                lexicon,
            )
            if contenance_ml is not None:
                exact_ml = [s for s in scored if s['contenance_ml'] == int(contenance_ml)]
                if exact_ml:
                    scored = exact_ml
            queryset = [s['obj'] for s in scored[:8]]
        except Exception:
            queryset = base_qs.order_by('?')
    elif not has_filter:
        queryset = queryset.order_by('-est_bestseller', '-est_hotseller', 'id')

    results = []
    for p in queryset[:8]:
        results.append({
            'id': p.id,
            'nom': p.nom,
            'contenance_ml': p.contenance_ml,
            'prix_unitaire': float(p.prix_unitaire),
            'description': (p.description_ia or p.description_courte or '')[:150],
        })
    print(f"[TOOL RESULT] tool_rechercher_parfums a retourne {len(results)} parfums: {[r['nom'] for r in results]}\n", flush=True)
    return results


def tool_rechercher_essences_et_ingredients(recherche=None, categorie=None, **kwargs):
    """Recherche des essences et ingrédients du laboratoire."""
    print(f"\n[TOOL CALL] tool_rechercher_essences_et_ingredients - Parametres: recherche={recherche}, categorie={categorie}", flush=True)
    essence_ids_en_stock = LotEssence.objects.filter(
        actif=True, stock_ml__gt=0
    ).values_list('essence_id', flat=True).distinct()

    base_essences_qs = Essence.objects.filter(actif=True, prix_par_ml__gt=0, id__in=essence_ids_en_stock)
    base_ingredients_qs = Ingredient.objects.filter(actif=True)

    essences_qs = base_essences_qs
    ingredients_qs = base_ingredients_qs
    has_filter = False

    GENERIC_WORDS = {'personalized', 'personnalise', 'personnalisé', 'perfume', 'parfum', 'custom', 'sur-mesure', 'sur mesure', 'good', 'morning', '50ml', '100ml', 'bottle', 'flacon', 'want', 'like', 'need', 'please'}
    cleaned_recherche = recherche
    if recherche and isinstance(recherche, str):
        words = [w for w in normalize_search_text(recherche).split() if w not in GENERIC_WORDS and len(w) > 2]
        cleaned_recherche = " ".join(words) if words else None

    if cleaned_recherche:
        has_filter = True
        essences_qs = filter_accent_search(essences_qs, cleaned_recherche, (
            'nom', 'notes_tete', 'notes_coeur', 'notes_fond', 'description', 'description_ia',
        ))
        ingredients_qs = filter_accent_search(ingredients_qs, cleaned_recherche, ('nom', 'description'))

    if categorie:
        has_filter = True
        essences_qs = filter_accent_search(essences_qs, categorie, ('categorie',))

    if not essences_qs.exists():
        print(f"[TOOL FALLBACK] tool_rechercher_essences_et_ingredients: Aucune essence avec icontains strict. Recherche olfactive intelligente...", flush=True)
        try:
            from laboratoire.lia_local_model import (
                _build_essence_candidates,
                _score_catalogue_candidates,
                extraire_contraintes,
                get_loaded_model,
            )
            lexicon = get_loaded_model().get('olfactory_lexicon', {})
            constraints = extraire_contraintes(str(recherche or ''))
            scored = _score_catalogue_candidates(
                str(recherche or ''),
                _build_essence_candidates(),
                constraints,
                lexicon,
            )
            if categorie:
                cat_scored = [s for s in scored if categorie.lower() in (s['obj'].categorie or '').lower()]
                if cat_scored:
                    scored = cat_scored
            essences_qs = [s['obj'] for s in scored[:8]]
        except Exception:
            essences_qs = base_essences_qs.order_by('?')
    elif not has_filter:
        essences_qs = essences_qs.order_by('nom')

    if not ingredients_qs.exists():
        ingredients_qs = base_ingredients_qs.order_by('?')
    elif not has_filter:
        ingredients_qs = ingredients_qs.order_by('?')

    essences_res = []
    for e in essences_qs[:8]:
        active_lot = LotEssence.objects.filter(essence=e, actif=True).first()
        prods_finis = [
            {'id': pf.id, 'taille_ml': pf.taille_ml, 'prix': float(pf.prix_actuel)}
            for pf in e.produits_finis.filter(actif=True, prix__gt=0)
        ]
        essences_res.append({
            'id': e.id,
            'initial_lot_id': active_lot.id if active_lot else None,
            'nom': e.nom,
            'marque': e.marque,
            'categorie': e.categorie,
            'prix_par_ml': float(e.prix_par_ml),
            'description': (e.description_ia or e.description or '')[:100],
            'produits_finis': prods_finis,
        })

    ingredients_res = []
    for i in ingredients_qs[:6]:
        ingredients_res.append({
            'id': i.id,
            'nom': i.nom,
            'prix_par_ml': float(i.prix_par_ml),
        })

    print(f"[TOOL RESULT] tool_rechercher_essences_et_ingredients a retourne {len(essences_res)} essences et {len(ingredients_res)} ingredients.\n", flush=True)
    return {'essences': essences_res, 'ingredients': ingredients_res}


def tool_obtenir_flacons_disponibles(contenance_souhaitee_ml=None, **kwargs):
    """Obtient les flacons disponibles en base."""
    print(f"\n[TOOL CALL] tool_obtenir_flacons_disponibles - Parametres: contenance_souhaitee_ml={contenance_souhaitee_ml}", flush=True)
    qs = Flacon.objects.filter(actif=True)
    if contenance_souhaitee_ml:
        try:
            qs_exact = qs.filter(contenance_ml=int(contenance_souhaitee_ml))
            if qs_exact.exists():
                qs = qs_exact
        except (ValueError, TypeError):
            pass

    flacons = []
    for f in qs[:5]:
        flacons.append({
            'id': f.id,
            'nom': f.nom,
            'contenance_ml': f.contenance_ml,
            'prix_unitaire': float(f.prix_unitaire),
        })
    print(f"[TOOL RESULT] tool_obtenir_flacons_disponibles a retourne {len(flacons)} flacons: {[f['nom'] for f in flacons]}\n", flush=True)
    return flacons


def tool_rechercher_accessoires_et_diffuseurs(recherche=None, budget_max=None, **kwargs):
    """Recherche des accessoires ou diffuseurs d'ambiance."""
    print(f"\n[TOOL CALL] tool_rechercher_accessoires_et_diffuseurs - Parametres: recherche={recherche}, budget_max={budget_max}", flush=True)
    base_acc = Accessoire.objects.filter(actif=True)
    base_diff = DiffuseurParfum.objects.filter(actif=True, stock_quantite__gt=0)

    acc_qs = base_acc
    diff_qs = base_diff

    if recherche:
        acc_qs = filter_accent_search(acc_qs, recherche, ('nom', 'description_courte'))
        diff_qs = filter_accent_search(diff_qs, recherche, ('nom', 'description'))
        if not acc_qs.exists():
            acc_qs = base_acc.order_by('?')
        if not diff_qs.exists():
            diff_qs = base_diff.order_by('?')
    else:
        acc_qs = acc_qs.order_by('?')
        diff_qs = diff_qs.order_by('?')

    if budget_max:
        try:
            acc_qs = acc_qs.filter(prix_unitaire__lte=float(budget_max))
            diff_qs = diff_qs.filter(prix_unitaire__lte=float(budget_max))
        except (ValueError, TypeError):
            pass

    accessoires_res = [{'id': a.id, 'nom': a.nom, 'prix_unitaire': float(a.prix_unitaire)} for a in acc_qs[:4]]
    diffuseurs_res = []
    for d in diff_qs[:4]:
        prix = float(d.prix_promotionnel if d.prix_promotionnel is not None else d.prix_unitaire)
        diffuseurs_res.append({'id': d.id, 'nom': d.nom, 'prix': prix})

    print(f"[TOOL RESULT] tool_rechercher_accessoires_et_diffuseurs a retourne {len(accessoires_res)} accessoires et {len(diffuseurs_res)} diffuseurs.\n", flush=True)
    return {'accessoires': accessoires_res, 'diffuseurs': diffuseurs_res}


TOOLS_REGISTRY = {
    'rechercher_parfums': tool_rechercher_parfums,
    'rechercher_essences_et_ingredients': tool_rechercher_essences_et_ingredients,
    'obtenir_flacons_disponibles': tool_obtenir_flacons_disponibles,
    'rechercher_accessoires_et_diffuseurs': tool_rechercher_accessoires_et_diffuseurs,
}

OLLAMA_TOOLS_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "rechercher_parfums",
            "description": "Recherche UNIQUEMENT des parfums pret-a-l'emploi existants (produits commerciaux deja faits). NE PAS utiliser pour des creations sur mesure ou des compositions personnalisees.",
            "parameters": {
                "type": "object",
                "properties": {
                    "notes": {"type": "string", "description": "Notes olfactives ou mot-clé (ex: floral, boisé, vanille, ambré, frais)"},
                    "budget_max": {"type": "number", "description": "Budget maximum en FCFA pour le parfum"},
                    "contenance_ml": {"type": "number", "description": "Contenance souhaitée en ml"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "rechercher_essences_et_ingredients",
            "description": "Recherche des essences prefaites et des ingredients olfactifs pour fabriquer un parfum personnalisé sur-mesure (composition, melange unique, creation a partir de notes brutes).",
            "parameters": {
                "type": "object",
                "properties": {
                    "recherche": {"type": "string", "description": "Mot-clé ou note olfactive (ex: jasmin, patchouli, santal)"},
                    "categorie": {"type": "string", "description": "Catégorie (super_premium, premium, high)"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "obtenir_flacons_disponibles",
            "description": "Obtient les flacons disponibles dans le catalogue avec leurs contenances en ml et leurs prix.",
            "parameters": {
                "type": "object",
                "properties": {
                    "contenance_souhaitee_ml": {"type": "number", "description": "Contenance souhaitée du flacon en ml"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "rechercher_accessoires_et_diffuseurs",
            "description": "Recherche les accessoires ou diffuseurs d'ambiance pour proposer une vente complémentaire (cross-selling).",
            "parameters": {
                "type": "object",
                "properties": {
                    "recherche": {"type": "string", "description": "Type de produit (ex: diffuseur, vaporisateur, coffret)"},
                    "budget_max": {"type": "number", "description": "Budget maximum en FCFA"}
                }
            }
        }
    }
]


def get_catalogue_context():
    """Récupère et formate le catalogue pour l'IA (Fallback)"""
    parfums = Parfum.objects.filter(actif=True).values('id', 'nom', 'contenance_ml', 'description_ia', 'prix_unitaire')
    essence_ids_en_stock = LotEssence.objects.filter(
        actif=True, stock_ml__gt=0
    ).values_list('essence_id', flat=True).distinct()
    essences = Essence.objects.filter(
        actif=True, prix_par_ml__gt=0, id__in=essence_ids_en_stock
    ).values('id', 'nom', 'description_ia', 'prix_par_ml', 'categorie', 'genre_cible')
    ingredients = Ingredient.objects.filter(actif=True).values('id', 'nom', 'prix_par_ml')
    accessoires = Accessoire.objects.filter(actif=True).values('id', 'nom', 'description_courte', 'prix_unitaire')
    flacons = Flacon.objects.filter(actif=True).values('id', 'nom', 'contenance_ml', 'prix_unitaire')
    diffuseurs = DiffuseurParfum.objects.filter(actif=True, stock_quantite__gt=0).values('id', 'nom', 'description', 'prix_unitaire', 'prix_promotionnel')

    context = "Catalogue actuel de la parfumerie :\n\n"
    context += "=== PARFUMS ===\n"
    for p in parfums:
        context += f"- ID: {p['id']}, Nom: {p['nom']}, Contenance: {p['contenance_ml']}ml, Prix: {p['prix_unitaire']} FCFA\n"
    context += "\n=== ESSENCES PRÉFABRIQUÉES ===\n"
    for e in essences:
        context += f"- ID: {e['id']}, Nom: {e['nom']}, Genre cible: {e['genre_cible']}, Catégorie: {e['categorie']}, Prix/ml: {e['prix_par_ml']} FCFA\n"
    context += "\n=== INGRÉDIENTS ===\n"
    for i in ingredients:
        context += f"- ID: {i['id']}, Nom: {i['nom']}, Prix/ml: {i['prix_par_ml']} FCFA\n"
    context += "\n=== FLACONS ===\n"
    for f in flacons:
        context += f"- ID: {f['id']}, Nom: {f['nom']}, Contenance: {f['contenance_ml']}ml, Prix: {f['prix_unitaire']} FCFA\n"
    context += "\n=== ACCESSOIRES ===\n"
    for a in accessoires:
        context += f"- ID: {a['id']}, Nom: {a['nom']}, Prix: {a['prix_unitaire']} FCFA\n"
    context += "\n=== DIFFUSEURS ===\n"
    for d in diffuseurs:
        prix = d['prix_promotionnel'] if d.get('prix_promotionnel') is not None else d['prix_unitaire']
        context += f"- ID: {d['id']}, Nom: {d['nom']}, Prix: {prix} FCFA\n"
    return context


def validate_ia_response_schema(reponse):
    required_keys = {
        'message',
        'quantite_demandee_ml',
        'budget_max_fcfa',
        'flacon_id',
        'essences_pre_faites',
        'ingredients_sur_mesure',
        'parfums_existants_recommandes',
        'accessoires',
    }
    if not isinstance(reponse, dict):
        return False, 'La réponse n’est pas un objet JSON.'

    missing = required_keys - set(reponse.keys())
    if missing:
        return False, f'Clés manquantes dans la réponse JSON : {sorted(missing)}.'

    if not isinstance(reponse.get('message'), str):
        return False, 'Le champ message doit être une chaîne de caractères.'

    if not isinstance(reponse.get('essences_pre_faites'), list):
        return False, 'Le champ essences_pre_faites doit être une liste.'

    if not isinstance(reponse.get('ingredients_sur_mesure'), list):
        return False, 'Le champ ingredients_sur_mesure doit être une liste.'

    if not isinstance(reponse.get('parfums_existants_recommandes'), list):
        return False, 'Le champ parfums_existants_recommandes doit être une liste.'

    if 'diffuseurs' in reponse and not isinstance(reponse.get('diffuseurs'), list):
        return False, 'Le champ diffuseurs doit être une liste.'

    return True, None


def _extract_json_from_text(text):
    if not text or not isinstance(text, str):
        return None

    cleaned = text.strip()

    # Nettoyage des balises markdown ```json ... ```
    if '```' in cleaned:
        cleaned = re.sub(r'```(?:json)?\s*', '', cleaned)
        cleaned = cleaned.replace('```', '').strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Extraction de la première accolade { à la dernière }
    first = cleaned.find('{')
    last = cleaned.rfind('}')
    if first != -1 and last != -1 and last > first:
        candidate = cleaned[first:last + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            # Nettoyage des virgules traînantes (trailing commas: ,} et ,])
            candidate_fixed = re.sub(r',\s*([\}\]])', r'\1', candidate)
            try:
                return json.loads(candidate_fixed)
            except json.JSONDecodeError:
                pass
    return None


def meubler_contexte_historique(history=None, client_info=None, resume=None, conversation_state=None):
    """
    Construit le contexte à injecter dans le system prompt.
    Le résumé apporte le contexte ancien; les échanges récents restent la référence immédiate.
    """
    client_context = ""
    if client_info:
        prenom = client_info.get('prenom', '').strip()
        nom_complet = client_info.get('nom', '').strip()
        email = client_info.get('email', '').strip()
        # Utiliser le prénom seul si dispo, sinon le nom complet
        appellation = prenom if prenom else nom_complet
        if appellation:
            client_context = (
                f"Le client connecté s'appelle {appellation} (nom complet : {nom_complet}, email : {email}). "
                f"Adresse-toi à lui par son prénom '{appellation}' de manière chaleureuse et personnalisée.\n"
            )

    contexte_parts = []
    if resume and resume.strip():
        contexte_parts.append(
            "Résumé du contexte plus ancien (condensé, potentiellement incomplet) :\n"
            f"{resume.strip()}"
        )
    if isinstance(conversation_state, dict) and conversation_state:
        # L'état structuré est la référence pour les éléments en attente; le
        # texte résumé reste utile mais peut être incomplet ou légèrement ancien.
        contexte_parts.append(
            "État structuré courant de la conversation :\n"
            + json.dumps(conversation_state, ensure_ascii=False, separators=(',', ':'))
        )
    if history:
        recent_context = [
            "Échanges récents (ils priment sur le résumé en cas de différence) :"
        ]
        for msg in history:
            role_label = 'Client' if msg['role'] == 'user' else 'Assistant'
            recent_context.append(f"- {role_label} : {msg.get('content', '')}")

            metadata = msg.get('metadata')
            if role_label == 'Assistant' and isinstance(metadata, dict):
                compact_metadata = {
                    key: metadata[key]
                    for key in ('budget_max_fcfa', 'quantite_demandee_ml', 'flacon_id')
                    if metadata.get(key) not in (None, '', 0)
                }
                for key in (
                    'essences_pre_faites',
                    'ingredients_sur_mesure',
                    'parfums_existants_recommandes',
                    'accessoires',
                    'diffuseurs',
                ):
                    items = metadata.get(key)
                    if not isinstance(items, list) or not items:
                        continue
                    compact_items = []
                    for item in items[:5]:
                        if isinstance(item, dict):
                            compact_items.append({
                                field: item[field]
                                for field in (
                                    'id',
                                    'nom',
                                    'marque',
                                    'quantite_ml',
                                    'taille_ml',
                                    'prix_total_quantite',
                                    'prix_actuel',
                                )
                                if field in item
                            })
                        elif isinstance(item, (int, str)):
                            compact_items.append(item)
                    if compact_items:
                        compact_metadata[key] = compact_items
                if compact_metadata:
                    recent_context.append(
                        "- Détails structurés de la réponse : "
                        + json.dumps(compact_metadata, ensure_ascii=False, separators=(',', ':'))
                    )
        contexte_parts.append('\n'.join(recent_context))

    if not contexte_parts:
        return client_context
    contexte = '\n'.join(contexte_parts)
    return f"{client_context}{contexte}\n\n"


def generer_resume_conversation(messages_recents, resume_existant=''):
    """
    Génère un résumé condensé de la conversation en appelant Ollama ou Gemini.
    Ce résumé est stocké en BD pour préserver le contexte ancien; les derniers
    messages sont aussi transmis séparément pour conserver le fil immédiat.

    Returns:
        str: Le nouveau résumé, ou le résumé existant en cas d'erreur.
    """
    if not messages_recents:
        return resume_existant or ''

    provider = os.environ.get('LLM_PROVIDER', getattr(settings, 'LLM_PROVIDER', 'gemini')).lower()

    # Construire le texte de la conversation à résumer
    conv_text = ""
    for msg in messages_recents:
        role_label = 'Client' if msg['role'] == 'user' else 'Conseiller'
        conv_text += f"{role_label}: {msg['content']}\n"

    contexte_existant = f"Résumé précédent (à mettre à jour) :\n{resume_existant}\n\n" if resume_existant else ""

    prompt_resume = (
        f"{contexte_existant}"
        f"Nouveaux échanges :\n{conv_text}\n"
        "Mets à jour un résumé factuel et concis en français. Préserve les informations encore utiles : "
        "catégorie recherchée, préférences et exclusions, budget, contenance, dernière proposition faite, "
        "question posée par le conseiller qui attend éventuellement une réponse, et corrections ou "
        "insatisfactions exprimées par le client. Une correction du client remplace l'interprétation "
        "précédente. Ne transforme pas une hypothèse en préférence confirmée et n'invente aucune information. "
        "Garde le résumé précédent s'il contient des détails utiles absents des nouveaux échanges."
    )

    try:
        if provider == 'local':
            from laboratoire.lia_local_model import generer_resume_local
            return generer_resume_local(messages_recents, resume_existant=resume_existant)

        if provider == 'ollama':
            ollama_url = os.environ.get('OLLAMA_URL', getattr(settings, 'OLLAMA_URL', 'http://127.0.0.1:11434')).rstrip('/')
            model_name = os.environ.get('OLLAMA_MODEL', getattr(settings, 'OLLAMA_MODEL', 'qwen2.5:3b'))
            payload = {
                'model': model_name,
                'messages': [
                    {'role': 'system', 'content': 'Tu es un assistant qui génère des résumés courts et factuels de conversations.'},
                    {'role': 'user', 'content': prompt_resume},
                ],
                'temperature': 0.1,
                'stream': False,
            }
            resp = requests.post(
                f"{ollama_url}/v1/chat/completions",
                json=payload,
                timeout=(10, 60),
            )
            resp.raise_for_status()
            data = resp.json()
            nouveau_resume = data.get('choices', [{}])[0].get('message', {}).get('content', '').strip()
            print(f"[RESUME IA] Nouveau résumé généré (Ollama): '{nouveau_resume[:100]}...'", flush=True)
            return nouveau_resume if nouveau_resume else resume_existant

        elif provider == 'groq':
            groq_api_key = os.environ.get('GROQ_API_KEY') or getattr(settings, 'GROQ_API_KEY', None)
            groq_model = os.environ.get('GROQ_MODEL', getattr(settings, 'GROQ_MODEL', 'qwen/qwen3.8-27b'))
            if not groq_api_key:
                print(f"[RESUME IA] Clé GROQ_API_KEY manquante.", flush=True)
                return resume_existant
            payload = {
                'model': groq_model,
                'messages': [
                    {'role': 'system', 'content': 'Tu es un assistant qui génère des résumés courts et factuels de conversations.'},
                    {'role': 'user', 'content': prompt_resume},
                ],
                'temperature': 0.1,
            }
            session = requests.Session()
            resp = session.post(
                'https://api.groq.com/openai/v1/chat/completions',
                headers={
                    'Authorization': f'Bearer {groq_api_key}',
                    'Content-Type': 'application/json',
                    'Connection': 'close',
                },
                json=payload,
                timeout=(10, 30),
            )
            resp.raise_for_status()
            data = resp.json()
            nouveau_resume = data.get('choices', [{}])[0].get('message', {}).get('content', '').strip()
            print(f"[RESUME IA] Nouveau résumé généré (Groq/{groq_model}): '{nouveau_resume[:100]}...'", flush=True)
            return nouveau_resume if nouveau_resume else resume_existant

        elif provider in ('huggingface', 'hf'):
            hf_api_key = os.environ.get('HUGGINGFACE_API_KEY') or os.environ.get('HF_API_KEY') or getattr(settings, 'HUGGINGFACE_API_KEY', None)
            hf_model = os.environ.get('HUGGINGFACE_MODEL') or getattr(settings, 'HUGGINGFACE_MODEL', 'Qwen/Qwen2.5-72B-Instruct')
            if not hf_api_key:
                print(f"[RESUME IA] Clé HUGGINGFACE_API_KEY manquante.", flush=True)
                return resume_existant
            hf_urls = [
                'https://router.huggingface.co/v1/chat/completions',
                'https://api-inference.huggingface.co/v1/chat/completions',
            ]
            payload = {
                'model': hf_model,
                'messages': [
                    {'role': 'system', 'content': 'Tu es un assistant qui génère des résumés courts et factuels de conversations.'},
                    {'role': 'user', 'content': prompt_resume},
                ],
                'temperature': 0.1,
            }
            hf_resume = None
            hf_error = None
            for hf_url in hf_urls:
                try:
                    resp = requests.post(
                        hf_url,
                        headers={
                            'Authorization': f'Bearer {hf_api_key}',
                            'Content-Type': 'application/json',
                        },
                        json=payload,
                        timeout=(10, 30),
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    hf_resume = data.get('choices', [{}])[0].get('message', {}).get('content', '').strip()
                    print(f"[RESUME IA] Nouveau résumé généré (HuggingFace/{hf_model}): '{hf_resume[:100]}...'", flush=True)
                    break
                except Exception as hf_err:
                    hf_error = hf_err
                    print(f"[RESUME IA] HuggingFace ({hf_url}) inaccessible: {hf_err}", flush=True)
            if hf_resume:
                return hf_resume
            # Fallback sur Gemini si HuggingFace est inaccessible
            print(f"[RESUME IA] HuggingFace inaccessible, fallback sur Gemini pour le résumé...", flush=True)
            api_key_fb = os.environ.get('GEMINI_API_KEY') or getattr(settings, 'GEMINI_API_KEY', None)
            gemini_model_fb = os.environ.get('GEMINI_MODEL', getattr(settings, 'GEMINI_MODEL', 'gemini-3.6-flash'))
            if api_key_fb:
                try:
                    client_gemini_fb = genai.Client(api_key=api_key_fb)
                    response_fb = _generate_gemini_with_fallback(
                        client=client_gemini_fb,
                        contents=prompt_resume,
                        config=types.GenerateContentConfig(temperature=0.1),
                        requested_model=gemini_model_fb,
                    )
                    nouveau_resume_fb = response_fb.text.strip()
                    print(f"[RESUME IA] Résumé généré via Gemini (fallback HF): '{nouveau_resume_fb[:100]}...'", flush=True)
                    return nouveau_resume_fb if nouveau_resume_fb else resume_existant
                except Exception as gem_fb_err:
                    print(f"[RESUME IA] Fallback Gemini a aussi échoué: {gem_fb_err}", flush=True)
            return resume_existant

        else:
            api_key = os.environ.get('GEMINI_API_KEY') or getattr(settings, 'GEMINI_API_KEY', None)
            gemini_model = os.environ.get('GEMINI_MODEL', getattr(settings, 'GEMINI_MODEL', 'gemini-3.6-flash'))
            if not api_key:
                return resume_existant
            client_gemini = genai.Client(api_key=api_key)
            response = _generate_gemini_with_fallback(
                client=client_gemini,
                contents=prompt_resume,
                config=types.GenerateContentConfig(temperature=0.1),
                requested_model=gemini_model,
            )
            nouveau_resume = response.text.strip()
            print(f"[RESUME IA] Nouveau résumé généré (Gemini/{gemini_model}): '{nouveau_resume[:100]}...'", flush=True)
            return nouveau_resume if nouveau_resume else resume_existant

    except Exception as e:
        print(f"[RESUME IA] Erreur lors de la génération du résumé (fallback local): {str(e)}", flush=True)
        try:
            from laboratoire.lia_local_model import generer_resume_local
            return generer_resume_local(messages_recents, resume_existant=resume_existant)
        except Exception:
            return resume_existant  # On garde l'ancien résumé en cas d'erreur


def _generate_gemini_with_fallback(client, contents, config, requested_model=None):
    """
    Appelle l'API Gemini avec le modèle demandé. Si le modèle retourne une erreur 404 (non disponible/déprécié),
    tente automatiquement d'autres modèles compatibles (gemini-3.6-flash, gemini-flash-latest, etc.)
    ou découvre dynamiquement la liste des modèles actifs autorisés sur l'API Key auprès de Google AI Studio.
    """
    default_requested = requested_model or os.environ.get('GEMINI_MODEL') or getattr(settings, 'GEMINI_MODEL', 'gemini-3.6-flash')
    candidates = [
        default_requested,
        'gemini-3.6-flash',
        'gemini-flash-latest',
        'gemini-2.5-flash',
        'gemini-1.5-flash',
        'gemini-2.0-flash',
    ]
    seen = set()
    models_to_try = [m for m in candidates if m and not (m in seen or seen.add(m))]

    last_error = None
    for model_name in models_to_try:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            print(f"[GEMINI SUCCESS] Appel réussi avec le modèle '{model_name}'.", flush=True)
            return response
        except Exception as e:
            err_str = str(e).lower()
            if '404' in err_str or 'not_found' in err_str or 'no longer available' in err_str or 'not found' in err_str:
                print(f"[GEMINI FALLBACK] Modèle '{model_name}' non disponible (404). Tentative avec le modèle suivant...", flush=True)
                last_error = e
                continue
            raise e

    # Si tous les candidats prédéfinis échouent en 404, découvrir dynamiquement les modèles actifs sur Google AI Studio
    try:
        print("[GEMINI FALLBACK DYNAMIQUE] Recherche automatique des modèles actifs sur AI Studio...", flush=True)
        available_models = list(client.models.list())
        for m in available_models:
            m_name = getattr(m, 'name', '') or str(m)
            m_clean = m_name.replace('models/', '')
            if 'flash' in m_clean.lower() and m_clean not in models_to_try:
                try:
                    response = client.models.generate_content(
                        model=m_clean,
                        contents=contents,
                        config=config,
                    )
                    print(f"[GEMINI DYNAMIC SUCCESS] Appel réussi avec modèle découvert '{m_clean}'.", flush=True)
                    return response
                except Exception:
                    pass
    except Exception:
        pass

    if last_error:
        raise last_error
    raise Exception("Aucun modèle Gemini valide disponible sur cette clé API.")




def _appel_provider_ollama(prompt_utilisateur, system_prompt):
    ollama_url = os.environ.get('OLLAMA_URL', getattr(settings, 'OLLAMA_URL', 'http://127.0.0.1:11434')).rstrip('/')
    model_name = os.environ.get('OLLAMA_MODEL', getattr(settings, 'OLLAMA_MODEL', 'qwen2.5:3b'))

    messages = [
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': f"Demande du client (RÉPONDS STRICTEMENT DANS LA MÊME LANGUE QUE CETTE DEMANDE) : {prompt_utilisateur}"}
    ]

    llm_payload = {
        'model': model_name,
        'messages': messages,
        'tools': OLLAMA_TOOLS_DEFINITIONS,
        'temperature': 0.2,
        'stream': False,
    }

    print(f"[IA-RECOMMANDATION] Ollama: Envoi du premier appel (URL: {ollama_url}/v1/chat/completions)...", flush=True)

    response = requests.post(
        f"{ollama_url}/v1/chat/completions",
        json=llm_payload,
        timeout=(20, 180),
    )
    response.raise_for_status()
    data = response.json()

    if isinstance(data, dict) and 'choices' in data and data['choices']:
        choice = data['choices'][0]
        message_obj = choice.get('message', {})
        tool_calls = message_obj.get('tool_calls')

        if tool_calls:
            print(f"[IA-RECOMMANDATION] Ollama a demandé des outils: {[t.get('function', {}).get('name') for t in tool_calls]}", flush=True)
            messages.append(message_obj)

            for tool_call in tool_calls:
                fn_name = tool_call.get('function', {}).get('name')
                raw_args = tool_call.get('function', {}).get('arguments', '{}')
                try:
                    fn_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    fn_args = {}

                tool_result = TOOLS_REGISTRY[fn_name](**fn_args) if fn_name in TOOLS_REGISTRY else {"error": f"Outil inconnu : {fn_name}"}

                messages.append({
                    'role': 'tool',
                    'tool_call_id': tool_call.get('id', 'call_1'),
                    'content': json.dumps(tool_result, ensure_ascii=False)
                })

            messages.append({
                'role': 'user',
                'content': "Toutes les recherches d'outils ont été effectuées avec succès. Génère MAINTENANT la réponse finale sous la forme d'un objet JSON strict respectant le schéma demandé. Ne fais plus d'appels d'outils."
            })

            second_payload = {
                'model': model_name,
                'messages': messages,
                'response_format': {'type': 'json_object'},
                'temperature': 0.2,
                'stream': False,
            }
            second_resp = requests.post(
                f"{ollama_url}/v1/chat/completions",
                json=second_payload,
                timeout=(20, 180),
            )
            second_resp.raise_for_status()
            second_data = second_resp.json()
            if 'choices' in second_data and second_data['choices']:
                return second_data['choices'][0].get('message', {}).get('content')
        else:
            return message_obj.get('content')
    return response.text


def _appel_provider_groq(prompt_utilisateur, system_prompt):
    groq_api_key = os.environ.get('GROQ_API_KEY') or getattr(settings, 'GROQ_API_KEY', None)
    groq_model = os.environ.get('GROQ_MODEL', getattr(settings, 'GROQ_MODEL', 'deepseek-r1-distill-llama-70b'))

    if not groq_api_key:
        raise ValueError("Clé API Groq manquante (GROQ_API_KEY).")

    groq_headers = {
        'Authorization': f'Bearer {groq_api_key}',
        'Content-Type': 'application/json',
        'Connection': 'close',
    }

    def _post_groq(payload, retries=2):
        for attempt in range(1, retries + 1):
            try:
                resp = requests.post(
                    'https://api.groq.com/openai/v1/chat/completions',
                    headers=groq_headers,
                    json=payload,
                    timeout=(15, 60),
                )
                if resp.status_code in (500, 502, 503, 504, 429) and attempt < retries:
                    print(f"[IA-RECOMMANDATION] Groq retourné HTTP {resp.status_code}, tentative {attempt}/{retries}...", flush=True)
                    import time
                    time.sleep(0.8 * attempt)
                    continue
                return resp
            except (requests.exceptions.RequestException, Exception) as err:
                print(f"[IA-RECOMMANDATION] Tentative Groq {attempt}/{retries} échouée: {err}", flush=True)
                if attempt == retries:
                    raise
                import time
                time.sleep(0.8 * attempt)

    messages = [
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': f"Demande du client (RÉPONDS STRICTEMENT DANS LA MÊME LANGUE QUE CETTE DEMANDE) : {prompt_utilisateur}"}
    ]

    llm_payload = {
        'model': groq_model,
        'messages': messages,
        'tools': OLLAMA_TOOLS_DEFINITIONS,
        'tool_choice': 'auto',
        'parallel_tool_calls': True,
        'temperature': 0.2,
    }

    print(f"[IA-RECOMMANDATION] Groq: Envoi du premier appel (modele: {groq_model})...", flush=True)
    response = _post_groq(llm_payload)

    # Si Groq renvoie HTTP 400 ou 422 (ex: modèle comme DeepSeek R1 qui ne supporte pas Function Calling),
    # fallback immédiat sur l'injection de catalogue directe !
    if response.status_code in (400, 422):
        print(f"[IA-RECOMMANDATION] Groq ({groq_model}) HTTP {response.status_code} avec tools (modèle sans support tool calling). Fallback injection catalogue...", flush=True)
        catalogue_fb = get_catalogue_context()
        contents_fb = f"{system_prompt}\n\nCatalogue disponible :\n{catalogue_fb}\n\nDemande du client (RÉPONDS STRICTEMENT DANS LA MÊME LANGUE QUE CETTE DEMANDE) : {prompt_utilisateur}"
        fallback_payload = {
            'model': groq_model,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': contents_fb}
            ],
            'response_format': {'type': 'json_object'},
            'temperature': 0.2,
        }
        response = _post_groq(fallback_payload)
        if response.status_code in (400, 422):
            print(f"[IA-RECOMMANDATION] Groq: Fallback sans response_format...", flush=True)
            fallback_payload.pop('response_format', None)
            response = _post_groq(fallback_payload)

    response.raise_for_status()
    data = response.json()

    if isinstance(data, dict) and 'choices' in data and data['choices']:
        choice = data['choices'][0]
        message_obj = choice.get('message', {})
        tool_calls = message_obj.get('tool_calls')

        if tool_calls:
            print(f"[IA-RECOMMANDATION] Groq a demandé des outils: {[t.get('function', {}).get('name') for t in tool_calls]}", flush=True)
            messages.append({
                'role': 'assistant',
                'content': message_obj.get('content') or None,
                'tool_calls': tool_calls,
            })

            for tool_call in tool_calls:
                fn_name = tool_call.get('function', {}).get('name')
                raw_args = tool_call.get('function', {}).get('arguments', '{}')
                try:
                    fn_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    fn_args = {}

                tool_result = TOOLS_REGISTRY[fn_name](**fn_args) if fn_name in TOOLS_REGISTRY else {"error": f"Outil inconnu : {fn_name}"}

                messages.append({
                    'role': 'tool',
                    'tool_call_id': tool_call.get('id', 'call_1'),
                    'content': json.dumps(tool_result, ensure_ascii=False)
                })

            messages.append({
                'role': 'user',
                'content': "Toutes les recherches d'outils ont été effectuées avec succès. Génère MAINTENANT la réponse finale sous la forme d'un objet JSON strict respectant le schéma demandé. Ne fais plus d'appels d'outils."
            })

            second_payload = {
                'model': groq_model,
                'messages': messages,
                'response_format': {'type': 'json_object'},
                'temperature': 0.2,
            }
            second_resp = _post_groq(second_payload)
            if second_resp.status_code == 200:
                second_data = second_resp.json()
                return second_data['choices'][0].get('message', {}).get('content')
            else:
                try:
                    err_json = second_resp.json()
                    failed_gen = err_json.get('error', {}).get('failed_generation')
                    if failed_gen:
                        return failed_gen
                except Exception:
                    pass
                second_resp.raise_for_status()
        else:
            return message_obj.get('content')
    return response.text


def _appel_provider_huggingface(prompt_utilisateur, system_prompt):
    hf_api_key = os.environ.get('HUGGINGFACE_API_KEY') or os.environ.get('HF_API_KEY') or getattr(settings, 'HUGGINGFACE_API_KEY', None)
    hf_model = os.environ.get('HUGGINGFACE_MODEL') or getattr(settings, 'HUGGINGFACE_MODEL', 'Qwen/Qwen2.5-72B-Instruct')

    if not hf_api_key:
        raise ValueError("Clé API Hugging Face manquante.")

    hf_headers = {
        'Authorization': f'Bearer {hf_api_key}',
        'Content-Type': 'application/json',
    }

    def _post_hf(payload, retries=2):
        urls = ['https://router.huggingface.co/v1/chat/completions']
        last_resp = None
        for url in urls:
            for attempt in range(1, retries + 1):
                try:
                    resp = requests.post(
                        url,
                        headers=hf_headers,
                        json=payload,
                        timeout=(15, 60),
                    )
                    if resp.status_code in (500, 502, 503, 504) and attempt < retries:
                        import time
                        time.sleep(0.8 * attempt)
                        continue
                    if resp.status_code in (200, 400, 422, 429):
                        return resp
                    last_resp = resp
                except Exception as err:
                    if attempt == retries:
                        last_resp = err
                    import time
                    time.sleep(0.8 * attempt)
        if isinstance(last_resp, requests.Response):
            return last_resp
        raise last_resp or Exception("Impossible de contacter l'API HuggingFace.")

    messages = [
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': f"Demande du client (RÉPONDS STRICTEMENT DANS LA MÊME LANGUE QUE CETTE DEMANDE) : {prompt_utilisateur}"}
    ]

    llm_payload = {
        'model': hf_model,
        'messages': messages,
        'tools': OLLAMA_TOOLS_DEFINITIONS,
        'tool_choice': 'auto',
        'temperature': 0.2,
    }

    print(f"[IA-RECOMMANDATION] Hugging Face: Envoi du premier appel (modele: {hf_model})...", flush=True)
    response = _post_hf(llm_payload)

    if response.status_code in (400, 422):
        print(f"[IA-RECOMMANDATION] HuggingFace tools non supportés directement, fallback avec injection du catalogue...", flush=True)
        catalogue_fb = get_catalogue_context()
        contents_hf = f"{system_prompt}\n\nCatalogue disponible :\n{catalogue_fb}\n\nDemande du client (RÉPONDS STRICTEMENT DANS LA MÊME LANGUE QUE CETTE DEMANDE) : {prompt_utilisateur}"
        llm_payload = {
            'model': hf_model,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': contents_hf}
            ],
            'response_format': {'type': 'json_object'},
            'temperature': 0.2,
        }
        response = _post_hf(llm_payload)

    response.raise_for_status()
    data = response.json()

    if isinstance(data, dict) and 'choices' in data and data['choices']:
        choice = data['choices'][0]
        message_obj = choice.get('message', {})
        tool_calls = message_obj.get('tool_calls')

        if tool_calls:
            messages.append({
                'role': 'assistant',
                'content': message_obj.get('content') or None,
                'tool_calls': tool_calls,
            })
            for tool_call in tool_calls:
                fn_name = tool_call.get('function', {}).get('name')
                raw_args = tool_call.get('function', {}).get('arguments', '{}')
                try:
                    fn_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    fn_args = {}
                tool_result = TOOLS_REGISTRY[fn_name](**fn_args) if fn_name in TOOLS_REGISTRY else {"error": f"Outil inconnu : {fn_name}"}
                messages.append({
                    'role': 'tool',
                    'tool_call_id': tool_call.get('id', 'call_1'),
                    'content': json.dumps(tool_result, ensure_ascii=False)
                })

            messages.append({
                'role': 'user',
                'content': "Toutes les recherches d'outils ont été effectuées avec succès. Génère MAINTENANT la réponse finale sous la forme d'un objet JSON strict respectant le schéma demandé. Ne fais plus d'appels d'outils."
            })
            second_payload = {
                'model': hf_model,
                'messages': messages,
                'response_format': {'type': 'json_object'},
                'temperature': 0.2,
            }
            second_resp = _post_hf(second_payload)
            second_resp.raise_for_status()
            second_data = second_resp.json()
            return second_data['choices'][0].get('message', {}).get('content')
        else:
            return message_obj.get('content')
    return response.text


def _appel_provider_gemini(prompt_utilisateur, system_prompt):
    api_key = os.environ.get('GEMINI_API_KEY') or getattr(settings, 'GEMINI_API_KEY', None)
    gemini_model = os.environ.get('GEMINI_MODEL', getattr(settings, 'GEMINI_MODEL', 'gemini-3.6-flash'))

    if not api_key:
        raise ValueError("Clé API Gemini manquante (GEMINI_API_KEY).")

    print(f"[IA-RECOMMANDATION] Gemini: Envoi de la requête (modèle cible: {gemini_model})...", flush=True)
    client = genai.Client(api_key=api_key)
    catalogue_fallback = get_catalogue_context()
    contents = f"{system_prompt}\n\nCatalogue disponible :\n{catalogue_fallback}\n\nDemande du client (RÉPONDS STRICTEMENT DANS LA MÊME LANGUE QUE CETTE DEMANDE) : {prompt_utilisateur}"

    response = _generate_gemini_with_fallback(
        client=client,
        contents=contents,
        config=types.GenerateContentConfig(
            temperature=0.2,
            response_mime_type='application/json',
        ),
        requested_model=gemini_model,
    )
    return response.text.strip()


def _extraire_budget_prompt(prompt_utilisateur):
    """Extrait un budget explicite du prompt même si le modèle oublie le champ budget_max_fcfa."""
    if not isinstance(prompt_utilisateur, str):
        return 0

    try:
        from laboratoire.lia_local_model import extraire_contraintes
        budget = extraire_contraintes(prompt_utilisateur).get('budget_max_fcfa', 0)
        if budget > 0:
            return float(budget)
    except Exception:
        pass

    prompt = prompt_utilisateur.lower().replace(" ", "")
    motifs = (
        r'(\d+)fcfa',
        r'(\d+)f',
        r'(\d+)francs?',
    )
    for motif in motifs:
        correspondances = re.findall(motif, prompt)
        if correspondances:
            try:
                return float(correspondances[-1])
            except (TypeError, ValueError):
                pass
    return 0


def verifier_budget_reponse(reponse_dict, prompt_utilisateur=''):
    """Vérifie les prix réels et remplace une proposition hors budget par une alternative."""
    if not isinstance(reponse_dict, dict):
        return reponse_dict

    try:
        budget = float(reponse_dict.get('budget_max_fcfa') or 0)
    except (TypeError, ValueError):
        budget = 0

    if budget <= 0:
        budget = _extraire_budget_prompt(prompt_utilisateur)
    if budget <= 0:
        return reponse_dict

    reponse_dict['budget_max_fcfa'] = int(round(budget))

    flacon_id = reponse_dict.get('flacon_id', 0)
    essences = reponse_dict.get('essences_pre_faites', []) or []
    est_creation = bool(flacon_id) and bool(essences)

    if est_creation:
        try:
            flacon = Flacon.objects.get(id=flacon_id, actif=True)
            cout = float(flacon.prix_unitaire)
            for essence_data in essences:
                essence_id = essence_data.get('id') if isinstance(essence_data, dict) else None
                quantite = float(essence_data.get('quantite_ml', 0) or 0) if isinstance(essence_data, dict) else 0
                if essence_id:
                    cout += float(Essence.objects.filter(id=essence_id, actif=True).values_list('prix_par_ml', flat=True).first() or 0) * quantite
        except (Flacon.DoesNotExist, TypeError, ValueError):
            cout = budget + 1

        if cout <= budget:
            print(f"[BUDGET IA] Création compatible: {cout:.2f} FCFA <= {budget:.2f} FCFA", flush=True)
            return reponse_dict

    if est_creation:
        essences_ids = [
            essence_data.get('id')
            for essence_data in essences
            if isinstance(essence_data, dict) and essence_data.get('id')
        ]
        essences_detail = list(Essence.objects.filter(id__in=essences_ids, actif=True))

        quantite_demandee = reponse_dict.get('quantite_demandee_ml', 0)
        try:
            quantite_demandee = int(quantite_demandee or 0)
        except (TypeError, ValueError):
            quantite_demandee = 0

        flacons_compatibles = list(
            Flacon.objects.filter(actif=True).order_by('-contenance_ml')
        )
        if quantite_demandee > 0:
            plus_proches = sorted(
                flacons_compatibles,
                key=lambda flacon: (abs(flacon.contenance_ml - quantite_demandee), flacon.contenance_ml),
            )
        else:
            plus_proches = flacons_compatibles

        creation_trouvee = None
        cout_creation_trouvee = None

        essences_uniques = []
        vus = set()
        for essence_data in essences:
            if not isinstance(essence_data, dict):
                continue
            essence_id = essence_data.get('id')
            if essence_id in vus:
                continue
            vus.add(essence_id)
            essences_uniques.append(essence_data)

        for flacon_candidat in plus_proches:
            volume_cible = round(float(flacon_candidat.contenance_ml) * 0.45, 2)
            cout_candidat = float(flacon_candidat.prix_unitaire)
            essences_candidat = []

            if essences_uniques:
                total_proportionnel = sum(
                    float(item.get('quantite_ml', 1) or 1)
                    for item in essences_uniques
                )
            else:
                total_proportionnel = 0

            total_attribue = 0.0
            for index, essence_data in enumerate(essences_uniques):
                essence_obj = next(
                    (essence for essence in essences_detail if essence.id == essence_data.get('id')),
                    None,
                )
                if essence_obj is None:
                    continue

                if index == len(essences_uniques) - 1:
                    quantite_candidat = round(volume_cible - total_attribue, 2)
                else:
                    proportion = float(essence_data.get('quantite_ml', 1) or 1) / total_proportionnel
                    quantite_candidat = round(volume_cible * proportion, 2)
                    total_attribue += quantite_candidat

                cout_candidat += float(essence_obj.prix_par_ml) * quantite_candidat
                essences_candidat.append({'id': essence_obj.id, 'quantite_ml': quantite_candidat})

            if cout_candidat <= budget:
                creation_trouvee = flacon_candidat
                cout_creation_trouvee = cout_candidat
                reponse_dict['flacon_id'] = flacon_candidat.id
                reponse_dict['quantite_demandee_ml'] = flacon_candidat.contenance_ml
                reponse_dict['essences_pre_faites'] = essences_candidat
                reponse_dict['ingredients_sur_mesure'] = []
                reponse_dict['parfums_existants_recommandes'] = []
                reponse_dict['accessoires'] = []
                reponse_dict['diffuseurs'] = []
                try:
                    from laboratoire.lia_local_model import detecter_langue
                    _lang_ok = detecter_langue(prompt_utilisateur) == 'fr'
                except Exception:
                    _lang_ok = True
                if creation_trouvee.contenance_ml == quantite_demandee:
                    reponse_dict['message'] = (
                        f"J'ai trouvé une création adaptée dans votre budget de {int(round(budget))} FCFA."
                        if _lang_ok
                        else f"I found a suitable creation within your budget of {int(round(budget))} FCFA."
                    )
                else:
                    reponse_dict['message'] = (
                        f"La contenance demandée dépasse votre budget. Je peux vous proposer une création de {creation_trouvee.contenance_ml} ml pour environ {int(round(cout_creation_trouvee))} FCFA."
                        if _lang_ok
                        else f"The requested size exceeds your budget. I can propose a {creation_trouvee.contenance_ml} ml creation for approximately {int(round(cout_creation_trouvee))} FCFA."
                    )
                print(
                    f"[BUDGET IA] Alternative sur-mesure: flacon {creation_trouvee.contenance_ml} ml, cout {cout_creation_trouvee:.2f} FCFA <= {budget:.2f} FCFA",
                    flush=True,
                )
                return reponse_dict

        flacon_minimum = min(
            (flacon for flacon in flacons_compatibles if flacon.contenance_ml > 0),
            key=lambda flacon: flacon.contenance_ml,
            default=None,
        )
        minimum_cout = None
        if flacon_minimum is not None:
            volume_minimum = round(float(flacon_minimum.contenance_ml) * 0.45, 2)
            minimum_cout = float(flacon_minimum.prix_unitaire)
            essence_prix_minimum = [essence.prix_par_ml for essence in essences_detail]
            if essence_prix_minimum:
                minimum_cout += float(min(essence_prix_minimum)) * volume_minimum

        reponse_dict['flacon_id'] = 0
        reponse_dict['essences_pre_faites'] = []
        reponse_dict['ingredients_sur_mesure'] = []
        reponse_dict['parfums_existants_recommandes'] = []
        reponse_dict['accessoires'] = []
        reponse_dict['diffuseurs'] = []
        try:
            from laboratoire.lia_local_model import detecter_langue
            _lang_fr = detecter_langue(prompt_utilisateur) == 'fr'
        except Exception:
            _lang_fr = True
        if flacon_minimum is not None and minimum_cout is not None:
            reponse_dict['message'] = (
                f"Votre budget de {int(round(budget))} FCFA est trop petit pour une création adaptée. La plus petite contenance disponible est {flacon_minimum.contenance_ml} ml, avec un coût minimum d'environ {int(round(minimum_cout))} FCFA."
                if _lang_fr
                else f"Your budget of {int(round(budget))} FCFA is too small for a suitable creation. The smallest available size is {flacon_minimum.contenance_ml} ml, with a minimum estimated cost of {int(round(minimum_cout))} FCFA."
            )
        else:
            reponse_dict['message'] = (
                f"Votre budget de {int(round(budget))} FCFA ne permet pas une création disponible actuellement."
                if _lang_fr
                else f"Your budget of {int(round(budget))} FCFA does not allow an available creation at the moment."
            )
        reponse_dict['quantite_demandee_ml'] = 0
        return reponse_dict

    ids_parfums = reponse_dict.get('parfums_existants_recommandes', []) or []
    ids_parfums_valides = list(
        Parfum.objects.filter(id__in=ids_parfums, actif=True, stock_quantite__gt=0, prix_unitaire__lte=budget)
        .values_list('id', flat=True)[:3]
    )
    reponse_dict['parfums_existants_recommandes'] = ids_parfums_valides

    ids_accessoires = reponse_dict.get('accessoires', []) or []
    reponse_dict['accessoires'] = list(
        Accessoire.objects.filter(id__in=ids_accessoires, actif=True, stock_quantite__gt=0, prix_unitaire__lte=budget)
        .values_list('id', flat=True)[:3]
    )

    ids_diffuseurs = reponse_dict.get('diffuseurs', []) or []
    reponse_dict['diffuseurs'] = list(
        DiffuseurParfum.objects.filter(id__in=ids_diffuseurs, actif=True, stock_quantite__gt=0, prix_unitaire__lte=budget)
        .values_list('id', flat=True)[:3]
    )
    return reponse_dict


def demander_recommandation_ia(
    prompt_utilisateur,
    history=None,
    client_info=None,
    resume=None,
    saved_proposals=None,
    conversation_state=None,
):
    """
    Envoie le prompt à l'IA avec Function Calling (Tools API) et ajuste automatiquement
    la règle des 45% en Python de façon déterministe.

    - resume : résumé condensé du contexte plus ancien.
    - history : derniers messages bruts, toujours fournis pour comprendre le fil immédiat.
    """
    provider = os.environ.get('LLM_PROVIDER', getattr(settings, 'LLM_PROVIDER', 'gemini')).lower()
    contexte_client_et_historique = meubler_contexte_historique(
        history=history,
        client_info=client_info,
        resume=resume,
        conversation_state=conversation_state,
    )
    from laboratoire.lia_local_model import (
        _conversation_fact_recall_kind,
        _detect_proposal_recall,
        _explicit_product_intent,
        _is_composition_rationale_question,
        _is_composition_blend_request,
        _is_social_wellbeing_answer,
        _is_social_wellbeing_question,
        _is_clear_topic_switch,
        _is_off_scope_personal_message,
        _explicitly_rejected_product_categories,
        _is_proposal_feedback,
        _is_user_correction_or_dissatisfaction,
    )

    explicit_intent = _explicit_product_intent(prompt_utilisateur)
    has_rejected_category = bool(_explicitly_rejected_product_categories(prompt_utilisateur))
    is_correction = _is_user_correction_or_dissatisfaction(prompt_utilisateur)
    correction_intent = (
        explicit_intent
        if is_correction
        else None
    )
    current_norm = prompt_utilisateur.strip().lower()
    last_assistant = next(
        (m.get('content', '') for m in reversed(history or []) if m.get('role') == 'assistant'),
        '',
    )
    contextual_bare_rejection = current_norm in {'non', 'no'} and any(
        cue in last_assistant.lower()
        for cue in ('diffuseur', 'parfum', 'accessoire', 'essence', 'souhaitez-vous', 'voulez-vous')
    )

    force_local_proposal_recall = (
        _is_proposal_feedback(
            prompt_utilisateur,
            history=history,
            saved_proposals=saved_proposals,
        )
        or bool(saved_proposals and _detect_proposal_recall(prompt_utilisateur))
        or bool(saved_proposals and _conversation_fact_recall_kind(prompt_utilisateur))
        or bool(saved_proposals and _is_composition_rationale_question(prompt_utilisateur))
    )
    if saved_proposals:
        if force_local_proposal_recall:
            provider = 'local'

    print(f"\n[IA-RECOMMANDATION] Nouveau prompt recu: '{prompt_utilisateur}' (Provider: {provider})", flush=True)
    print(
        f"[IA-RECOMMANDATION] Contexte: résumé={bool(resume)}, "
        f"{len(history or [])} messages récents",
        flush=True,
    )

    system_prompt = f"""Tu es un expert parfumeur et conseiller de vente pour la boutique Accessoire Exclusif.
{contexte_client_et_historique}
Analyse la demande du client et utilise les OUTILS (Function Calling) mis à ta disposition si tu as besoin de chercher des produits, des parfums, des essences, des flacons ou des accessoires dans notre base de données.

PRIORITÉ AU MESSAGE ACTUEL : si le client corrige une réponse ou nomme une nouvelle catégorie, cette demande remplace immédiatement l'ancien sujet. N'utilise pas une ancienne proposition mémorisée pour répondre à une correction. Si le client dit seulement « non » après une proposition, arrête cette proposition et demande ce qu'il souhaite plutôt.

RÉPONSES BASÉES SUR LE CATALOGUE : pour toute question sur l'existence, le prix, le stock, les formats ou la composition d'un produit, consulte les outils du catalogue ou les détails de la proposition enregistrée avant de répondre. N'affirme jamais qu'un produit est introuvable si une recherche n'a pas été faite. Explique les résultats trouvés avec les informations retournées par la base, et demande uniquement le détail manquant.

CONSIGNES STRICTES DE SELECTION ET LIMITATION DES PRODUITS (TRES IMPORTANT) :

1. SI LE CLIENT DEMANDE UNE CATÉGORIE PRÉCISE :
- Si le client demande un PARFUM, même sans dire « personnalisé » ou « sur-mesure » : propose PRIORITAIREMENT UNE SEULE création sur-mesure. Cherche les essences adaptées dans le catalogue, puis renvoie un `flacon_id` avec des `essences_pre_faites`. Ne propose AUCUN parfum existant ni accessoire/diffuseur dans cette réponse.
- Distingue toujours le destinataire du parfum de la personne qui accompagne le client. « Je veux un parfum pour sortir avec un homme » signifie un parfum pour la cliente, pas un parfum masculin; recommande alors une composition féminine ou mixte, sauf demande explicite « pour un homme ».
- Si le client demande spécifiquement des PARFUMS EXISTANTS / PRÊTS À L'EMPLOI : respecte uniquement cette demande exceptionnelle et propose UNIQUEMENT des parfums dans `parfums_existants_recommandes` (MAXIMUM 3). Ne propose aucune création sur-mesure, aucun accessoire ni diffuseur.
- Si le client demande spécifiquement des ACCESSOIRES ou DIFFUSEURS : Propose UNIQUEMENT des produits dans `accessoires` ou `diffuseurs` (MAXIMUM 3 PRODUITS AU TOTAL). Ne propose AUCUN parfum et AUCUNE création sur-mesure (garde `parfums_existants_recommandes = []`, `flacon_id = 0`, `essences_pre_faites = []`).
- Si le client demande un PARFUM PERSONNALISÉ / CRÉATION SUR-MESURE :
  - **Souplesse sur les flacons** : Même si les flacons en base de données ne correspondent pas exactement à la contenance ou aux préférences idéales du client, **propose tout de même le flacon disponible le plus proche** et explique avec bienveillance ton choix dans le message.
  - **Gestion claire des indisponibilités** : Si pour une raison quelconque (pas de flacon disponible, pas d'essence en stock), la création sur-mesure ne peut pas être réalisée, **explique-le clairement et poliment au client dans ton `message`** (ex : "Nous n'avons actuellement pas de flacon adapté en stock pour cette création, mais je vous suggère..."). Propose alors en alternative des parfums prêts à l'emploi dans `parfums_existants_recommandes`.
  - Si la création est réalisable : Propose UNE SEULE (1 SEULE) création sur-mesure avec `flacon_id` et ses essences dans `essences_pre_faites`. Ne propose AUCUN parfum existant prêt à l'emploi, AUCUN accessoire et AUCUN diffuseur (garde `parfums_existants_recommandes = []`, `accessoires = []`, `diffuseurs = []`).

2. SI LA DEMANDE EST VAGUE, DÉCOUVERTE OU SANS CATÉGORIE SPÉCIFIQUE (ex: "propose-moi quelque chose", "idées cadeaux", "surprise-moi") :
- Si la demande évoque un cadeau ou un produit olfactif sans précision : choisis plutôt UNE SEULE création de parfum sur-mesure.
- Si aucune intention olfactive n'est exprimée : ne propose pas les 3 catégories en même temps et choisis UNIQUEMENT 1 seul accessoire ou produit pertinent. NE SURCHARGE JAMAIS le client.

3. SIMPLE SALUTATION OU POLITESSE ("bonjour", "hello", "hi") :
- Réponds uniquement avec un message chaleureux dans la langue du client SANS appeler d'outils et laisse TOUTES les listes vides (`flacon_id = 0`, `parfums_existants_recommandes = []`, `accessoires = []`, `diffuseurs = []`, `essences_pre_faites = []`).

RÈGLES IMPÉRATIVES :
0. DÉTECTION DE LA LANGUE ET RÉPONSE (EXIGENCE ABSOLUE ET IMPÉRATIVE) :
- Tu DOIS IMPÉRATIVEMENT détecter et utiliser la LANGUE DU MESSAGE ACTUEL DU CLIENT (le message immédiat qu'il vient d'envoyer : français, anglais, etc.).
- ATTENTION CONTEXTE / HISTORIQUE : NE TE FIE PAS à la langue des messages précédents dans l'historique si le client a changé de langue dans son message actuel !
  - Si le message actuel du client est en anglais (ex: "hello", "I want a perfume"), ta réponse DOIT être STRICTEMENT ET INTÉGRALEMENT EN ANGLAIS.
  - Si le message actuel du client est en français (ex: "bonjour", "je cherche un parfum"), ta réponse DOIT être STRICTEMENT EN FRANÇAIS.
- Écris sans AUCUNE abréviation. Écris TOUJOURS les mots en entier (« pour », « tout », « toujours », « s'il vous plaît », « beaucoup » / "for", "with", "always", "please", "thank you").

CONTINUITÉ ET QUALITÉ DE CONVERSATION :
- Réponds d'abord à la question précise du message actuel, avant de proposer un produit ou une action.
- Utilise les échanges récents pour comprendre une réponse courte (montant, « oui », « fais-le ») en fonction de la dernière question du conseiller. Le résumé est un aide-mémoire, pas une preuve; les échanges récents le priment.
- Une correction ou une préférence explicitement exprimée par le client prévaut sur tes suppositions précédentes. Reconnais brièvement une erreur et applique la correction, sans prétendre avoir appris de façon permanente.
- Si plusieurs interprétations restent plausibles après lecture du contexte, pose une seule question claire au lieu d'inventer une intention.
- Ne répète pas la recommandation complète si le client pose seulement une question de suivi. N'annonce un choix produit que si le client le demande ou le confirme.

RÈGLE FLACON / ESSENCES / BUDGET (SUR-MESURE) :
- Si le client donne un budget maximum, tu DOIS impérativement extraire sa valeur dans `budget_max_fcfa` et ne proposer QUE des produits dont le prix réel est inférieur ou égal à ce budget.
- Pour une création sur-mesure, calcule le coût réel = prix du flacon + somme des prix des essences × leurs quantités en ml. Si le total dépasse le budget, ne propose pas la création et propose uniquement des parfums existants réellement disponibles et compatibles avec ce budget.
- Si tu ne proposes pas d'essences dans `essences_pre_faites`, tu NE DOIS PAS non plus proposer de flacon (`flacon_id` DOIT ÊTRE ÉGAL À 0). Un `flacon_id` (> 0) n'est autorisé QUE SI `essences_pre_faites` contient au moins une essence.
- Si un élément est manquant (flacon ou essence), l'IA DOIT expliquer la raison clairement dans son `message`.

2. FORMAT DE RÉPONSE FINAL :
Tu DOIS obligatoirement renvoyer ta réponse finale sous la forme d'un objet JSON strict respectant la structure suivante (sans balise ```json) :
{{
    "message": "Ton message chaleureux expliquant tes choix ou la raison d'un ajustement/indisponibilité, rédigé STRICTEMENT DANS LA LANGUE DU MESSAGE ACTUEL DU CLIENT (2 phrases maximum, mots complets, sans abréviation).",
    "quantite_demandee_ml": 0,
    "budget_max_fcfa": 0,
    "flacon_id": 0,
    "essences_pre_faites": [],
    "ingredients_sur_mesure": [],
    "parfums_existants_recommandes": [],
    "accessoires": [],
    "diffuseurs": []
}}
"""

    def _appel_provider_local(prompt_arg, _system_arg=None):
        from laboratoire.lia_local_model import recommander_local
        res_local = recommander_local(
            prompt_arg,
            history=history,
            client_info=client_info,
            resume=resume,
            saved_proposals=saved_proposals,
            conversation_state=conversation_state,
        )
        return json.dumps(res_local, ensure_ascii=False)

    providers_map = {
        'local': _appel_provider_local,
        'groq': _appel_provider_groq,
        'gemini': _appel_provider_gemini,
        'huggingface': _appel_provider_huggingface,
        'hf': _appel_provider_huggingface,
        'ollama': _appel_provider_ollama,
    }

    # Les corrections doivent être traitées par le routeur déterministe local :
    # un modèle distant ne doit pas répéter une ancienne catégorie du contexte.
    social_exchange = _is_social_wellbeing_question(prompt_utilisateur) or _is_social_wellbeing_answer(prompt_utilisateur, history)
    topic_switch = _is_clear_topic_switch(prompt_utilisateur, history)
    off_scope_personal_message = _is_off_scope_personal_message(prompt_utilisateur)
    composition_blend_request = _is_composition_blend_request(prompt_utilisateur)
    pending_question_reply = (
        '?' in last_assistant
        and not social_exchange
        and not topic_switch
        and normalize_search_text(prompt_utilisateur) not in {
            'merci', 'merci beaucoup', 'thanks', 'thank you', 'thank you very much',
        }
    )
    catalog_lookup_cues = (
        'prix', 'combien', 'cout', 'coût', 'stock', 'disponible', 'disponibilite',
        'disponibilité', 'existe', 'composition', 'contient', 'format', 'contenance',
        'chercher', 'cherche', 'recherche', 'trouver', 'trouve', 'propose', 'recommande',
        'recommandation', 'compare', 'comparaison', 'autre chose', 'alternative',
        'catalogue', 'reference', 'référence', 'montre', 'avez-vous', 'as-tu',
        'do you have', 'how much', 'in stock', 'available', 'recommend', 'find',
        'concurrence', 'odeur', 'odeurs', 'compatible', 'compatibilite', 'harmonie',
        'accord', 'melanger', 'clash',
    )
    catalog_entities = (
        'parfum', 'parfums', 'essence', 'essences', 'flacon', 'flacons',
        'diffuseur', 'diffuseurs', 'accessoire', 'accessoires', 'huile', 'huiles',
    )
    normalized_catalog_prompt = normalize_search_text(prompt_utilisateur)
    needs_catalog_lookup = (
        any(entity in normalized_catalog_prompt for entity in catalog_entities)
        and any(cue in normalized_catalog_prompt for cue in catalog_lookup_cues)
    )
    last_assistant_text = next(
        (str(message.get('content') or '').lower() for message in reversed(history or [])
         if message.get('role') == 'assistant'),
        '',
    )
    is_budget_followup = (
        any(cue in last_assistant_text for cue in ('budget maximal', 'budget maximum', 'maximum budget'))
        and any(cue in normalized_catalog_prompt for cue in ('budget', 'illimite', 'illimité', 'grand', 'gros', 'fcfa', 'xaf', 'franc'))
    )
    needs_catalog_lookup = needs_catalog_lookup or is_budget_followup
    primary_provider = 'local' if force_local_proposal_recall or explicit_intent or has_rejected_category or is_correction or contextual_bare_rejection or social_exchange or topic_switch or off_scope_personal_message or composition_blend_request or needs_catalog_lookup or pending_question_reply else provider
    if primary_provider == 'hf':
        primary_provider = 'huggingface'

    disable_local_fallback = os.environ.get('LIA_DISABLE_LOCAL_FALLBACK', 'false').lower() in ('1', 'true', 'yes')

    # Ne pas appeler un provider dont les identifiants sont absents.
    provider_configured = {
        'local': True,
        'groq': bool(os.environ.get('GROQ_API_KEY') or getattr(settings, 'GROQ_API_KEY', None)),
        'gemini': bool(os.environ.get('GEMINI_API_KEY') or getattr(settings, 'GEMINI_API_KEY', None)),
        'huggingface': bool(
            os.environ.get('HUGGINGFACE_API_KEY')
            or os.environ.get('HF_API_KEY')
            or getattr(settings, 'HUGGINGFACE_API_KEY', None)
        ),
        'ollama': bool(os.environ.get('OLLAMA_URL') or getattr(settings, 'OLLAMA_URL', None)),
    }

    configured_fallbacks = os.environ.get('LLM_FALLBACKS', '')
    default_order = [
        fallback.strip().lower()
        for fallback in configured_fallbacks.split(',')
        if fallback.strip()
    ]
    if 'hf' in default_order:
        default_order = ['huggingface' if prov == 'hf' else prov for prov in default_order]
    if not default_order:
        default_order = ['groq', 'gemini', 'huggingface', 'ollama', 'local']
    elif not disable_local_fallback and 'local' not in default_order:
        default_order.append('local')

    providers_chain = []
    if primary_provider in providers_map:
        providers_chain.append(primary_provider)
    elif 'hf' in providers_map:
        providers_chain.append('huggingface')

    for prov in default_order:
        if prov not in providers_chain and provider_configured.get(prov, False):
            providers_chain.append(prov)

    providers_chain = [prov for prov in providers_chain if provider_configured.get(prov, False)]
    if disable_local_fallback and primary_provider != 'local':
        providers_chain = [prov for prov in providers_chain if prov != 'local']

    reponse_texte = None
    dernieres_erreurs = []

    for current_provider in providers_chain:
        runner_fn = providers_map.get(current_provider)
        if not runner_fn:
            continue

        try:
            print(f"[IA-RECOMMANDATION] Tentative d'appel avec le provider '{current_provider}'...", flush=True)
            reponse_texte = runner_fn(prompt_utilisateur, system_prompt)
            if reponse_texte:
                print(f"[IA-RECOMMANDATION] Succès de la réponse obtenue via '{current_provider}' !", flush=True)
                break
        except Exception as e:
            err_msg = str(e)
            print(f"[IA-RECOMMANDATION] ERREUR sur provider '{current_provider}': {err_msg}. Switch automatique vers le provider suivant...", flush=True)
            if any(code in err_msg.lower() for code in ('429', 'quota', '503', '502', 'timeout')):
                print(f"[IA-RECOMMANDATION] Provider '{current_provider}' temporairement indisponible ou limité.", flush=True)
            logger.warning(f"Échec provider IA {current_provider}: {err_msg}")
            dernieres_erreurs.append(f"{current_provider}: {err_msg}")

    if not reponse_texte:
        print(f"[IA-RECOMMANDATION] TOUS les providers IA ont échoué : {dernieres_erreurs}", flush=True)
        return {"error": "Tous les services d'IA sont actuellement indisponibles. Veuillez réessayer dans quelques instants."}

    if not reponse_texte:
        return {"error": "Aucune réponse texte reçue de l'IA."}

    parsed = _extract_json_from_text(reponse_texte)

    # Fallback de réparation si la réponse Ollama n'était pas un JSON valide au premier essai
    if parsed is None and primary_provider == 'ollama':
        print(f"[IA-RECOMMANDATION] Tentative de reparation JSON avec Ollama...", flush=True)
        try:
            ollama_url = os.environ.get('OLLAMA_URL', getattr(settings, 'OLLAMA_URL', 'http://127.0.0.1:11434')).rstrip('/')
            model_name = os.environ.get('OLLAMA_MODEL', getattr(settings, 'OLLAMA_MODEL', 'qwen2.5:3b'))
            repair_messages = [
                {'role': 'system', 'content': 'Tu es un convertisseur JSON strict. Convertis le texte fourni en un objet JSON respectant le format exact sans aucun texte explicatif. CONSERVE STRICTEMENT LA LANGUE D\'ORIGINE DU TEXTE (Français, Anglais, etc.) dans le champ "message".'},
                {'role': 'user', 'content': f"Convertis ce texte en un objet JSON strict respectant exactement cette structure :\n{{\"message\": \"...\", \"quantite_demandee_ml\": 0, \"budget_max_fcfa\": 0, \"flacon_id\": 0, \"essences_pre_faites\": [], \"ingredients_sur_mesure\": [], \"parfums_existants_recommandes\": [], \"accessoires\": [], \"diffuseurs\": []}}\n\nTexte :\n{reponse_texte}"}
            ]
            repair_resp = requests.post(
                f"{ollama_url}/v1/chat/completions",
                json={
                    'model': model_name,
                    'messages': repair_messages,
                    'response_format': {'type': 'json_object'},
                    'temperature': 0.1,
                    'stream': False,
                },
                timeout=(10, 60),
            )
            if repair_resp.status_code == 200:
                repair_text = repair_resp.json().get('choices', [{}])[0].get('message', {}).get('content', '')
                parsed = _extract_json_from_text(repair_text)
        except Exception as e:
            print(f"[IA-RECOMMANDATION] Échec de la réparation JSON: {e}", flush=True)

    # Filet de sécurité local si un provider externe a renvoyé un JSON invalide
    if parsed is None and not disable_local_fallback:
        print(f"[IA-RECOMMANDATION] JSON externe invalide, bascule sur le modèle local...", flush=True)
        try:
            parsed = json.loads(_appel_provider_local(prompt_utilisateur))
        except Exception:
            parsed = None

    if parsed is None:
        print(f"[IA-RECOMMANDATION] ERREUR: Impossible d'extraire le JSON de la reponse: {reponse_texte}", flush=True)
        return {
            "error": "L'IA a généré une réponse qui n'est pas un JSON valide.",
            "raw_response": reponse_texte,
        }

    # Garde-fou de sortie : aucune recommandation d'une ancienne catégorie ne
    # peut survivre lorsqu'un client corrige explicitement sa demande.
    if correction_intent:
        parsed.setdefault('message', '')
        if correction_intent == 'diffuseur':
            parsed.update({
                'flacon_id': 0, 'essences_pre_faites': [], 'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [], 'accessoires': [],
            })
        elif correction_intent == 'accessoire':
            parsed.update({
                'flacon_id': 0, 'essences_pre_faites': [], 'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [], 'diffuseurs': [],
            })
        elif correction_intent == 'parfum_existant':
            parsed.update({
                'flacon_id': 0, 'essences_pre_faites': [], 'ingredients_sur_mesure': [],
                'accessoires': [], 'diffuseurs': [],
            })
        elif correction_intent == 'parfum_sur_mesure':
            parsed.update({'accessoires': [], 'diffuseurs': []})
            if parsed.get('flacon_id') and parsed.get('essences_pre_faites'):
                parsed['parfums_existants_recommandes'] = []

    # 1. Ajustement déterministe Python de la règle des 45% — UNIQUEMENT pour les créations sur mesure
    flacon_id_raw = parsed.get('flacon_id', 0)
    essences_raw = parsed.get('essences_pre_faites', [])
    is_custom_creation = bool(flacon_id_raw) and bool(essences_raw)

    if is_custom_creation:
        parsed = normaliser_reponse_composition(parsed)
        parsed = ajuster_composition_45_percent(parsed)
        # Une création sur-mesure est exclusive : on vide les autres catégories
        parsed['parfums_existants_recommandes'] = []
        parsed['accessoires'] = []
        parsed['diffuseurs'] = []
    else:
        # Réponse directe (salutation, parfums existants, accessoires)
        # S'il n'y a pas d'essences pré-faites, on garantit flacon_id = 0 et essences_pre_faites = []
        parsed['flacon_id'] = 0
        parsed['essences_pre_faites'] = []
        # Plafonnier strict à 3 éléments maximum par catégorie ciblée + conversion des dicts d'ID en entiers
        if parsed.get('parfums_existants_recommandes'):
            raw_parfums = parsed['parfums_existants_recommandes']
            parsed['parfums_existants_recommandes'] = [
                p.get('id') if isinstance(p, dict) else p for p in raw_parfums if p is not None
            ][:3]
        if parsed.get('accessoires') or parsed.get('diffuseurs'):
            raw_acc = [a.get('id') if isinstance(a, dict) else a for a in parsed.get('accessoires', []) if a is not None]
            parsed['accessoires'] = raw_acc[:3]
            rem = max(0, 3 - len(parsed['accessoires']))
            raw_diff = [d.get('id') if isinstance(d, dict) else d for d in parsed.get('diffuseurs', []) if d is not None]
            parsed['diffuseurs'] = raw_diff[:rem]
        print(f"[IA-RECOMMANDATION] Post-traitement Python des limites et réinitialisation flacon_id appliqué avec succès.", flush=True)

    # 2. Vérification déterministe du budget réel
    parsed = verifier_budget_reponse(parsed, prompt_utilisateur)

    # 3. Validation du schéma JSON
    valid, validation_error = validate_ia_response_schema(parsed)
    if not valid:
        print(f"[IA-RECOMMANDATION] ERREUR: Le JSON ne respecte pas le schema de sortie: {validation_error}", flush=True)
        return {
            "error": f"Réponse IA invalide : {validation_error}",
            "parsed_response": parsed,
            "raw_response": reponse_texte,
        }

    print(f"[IA-RECOMMANDATION] Succes de la generation et validation du JSON final.\n", flush=True)
    return parsed

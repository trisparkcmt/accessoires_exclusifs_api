"""
Moteur IA local et entraînable pour Lia (Accessoires Exclusifs).

Conçu pour tourner sans GPU ni appel API externe sur un VPS standard (< 50 Mo RAM, < 30 ms/requête) :
1. Classifieur d'intention supervisé (Naive Bayes Multinomial + TF-IDF unigrammes/bigrammes/n-grammes caractères)
   entraîné uniquement à partir de `laboratoire/lia_training_data.json`.
2. Extracteur de contraintes (langue FR/EN du message courant, budget, contenance ml, genre, intensité, exclusions).
3. Moteur de recherche & scoring olfactif multi-critères sur le catalogue réel en base
   (Parfum, Essence + LotEssence en stock, Flacon, Accessoire, DiffuseurParfum).
4. Compositeur sur-mesure respectant strictement la règle des 45 % et les vérifications de stock/budget.
5. Générateur de réponses naturelles bilingues et résumeur local de conversation.
"""

from __future__ import annotations

import json
import itertools
import logging
import math
import os
import random
import re
import threading
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone as dt_timezone
from difflib import SequenceMatcher
from pathlib import Path

from django.db import models

logger = logging.getLogger(__name__)

BASE_DIR_LAB = Path(__file__).resolve().parent
TRAINING_DATA_PATH = BASE_DIR_LAB / 'lia_training_data.json'
MODEL_PATH = BASE_DIR_LAB / 'lia_model.json'

_CACHED_MODEL = None
_CACHED_MODEL_MTIME = None
_MODEL_LOCK = threading.Lock()
_CATALOG_CACHE: dict[str, tuple[tuple, list[dict]]] = {}
_CATALOG_LOCK = threading.Lock()

STOPWORDS_FR_EN = {
    'le', 'la', 'les', 'un', 'une', 'des', 'du', 'de', 'd', 'l', 'et', 'ou', 'a', 'au', 'aux',
    'en', 'dans', 'pour', 'par', 'avec', 'sans', 'sur', 'sous', 'ce', 'cet', 'cette', 'ces',
    'mon', 'ma', 'mes', 'ton', 'ta', 'tes', 'son', 'sa', 'ses', 'notre', 'votre', 'leur',
    'je', 'tu', 'il', 'elle', 'on', 'nous', 'vous', 'ils', 'elles', 'me', 'te', 'se', 'moi', 'toi',
    'qui', 'que', 'quoi', 'quel', 'quelle', 'quels', 'quelles', 'est', 'sont', 'etre', 'avoir',
    'veux', 'voudrais', 'cherche', 'souhaite', 'aimerais', 'besoin', 'peux', 'puis', 'fait', 'faire',
    'pas', 'plus', 'moins', 'tres', 'trop', 'bien', 'bon', 'bonne', 'svp', 'plait', 'sil',
    'the', 'a', 'an', 'and', 'or', 'of', 'in', 'to', 'for', 'with', 'without', 'on', 'at', 'is',
    'are', 'am', 'i', 'you', 'he', 'she', 'it', 'we', 'they', 'my', 'your', 'me', 'want', 'need',
    'looking', 'like', 'would', 'could', 'please', 'some', 'any', 'something', 'that', 'this',
}

FRENCH_CUES = {
    'bonjour', 'bonsoir', 'salut', 'coucou', 'merci', 'je', 'veux', 'voudrais', 'cherche',
    'faim', 'soif',
    'souhaite', 'parfum', 'parfums', 'flacon', 'diffuseur', 'diffuseurs', 'accessoire',
    'accessoires', 'pour', 'avec', 'sans', 'femme', 'homme', 'mixte', 'doux', 'douce',
    'sucre', 'sucree', 'boise', 'boisee', 'frais', 'fraiche', 'floral', 'florale',
    'soir', 'soiree', 'bureau', 'cadeau', 'offrir', 'budget', 'francs', 'moins', 'plus',
    'cher', 'chere', 'plutot', 'autre', 'existant', 'existants', 'pret', 'prets', 'deja',
    'comment', 'combien', 'livraison', 'paiement', 'inspire', 'tenace', 'voiture', 'maison',
    'salon', 'sil', 'plait', 'madame', 'monsieur', 'copine', 'copain', 'mari',
    'vas', 'voir', 'perso', 'mesure', 'valider', 'valide', 'propose', 'proposer',
    'grand', 'petit', 'petite', 'stp', 'oui', 'non', 'accord', 'moi', 'fais', 'faire',
    'yo', 'wesh', 'cc', 'slt', 'bjr', 'bsr',
    'fait', 'alors', 'mavait', 'mavais', 'celui', 'celle', 'redonne', 'reprends', 'remets', 'avant', 'dernier',
}

ENGLISH_CUES = {
    'hello', 'hi', 'hey', 'morning', 'evening', 'afternoon', 'thanks', 'thank', 'bye',
    'goodbye', 'i', 'want', 'need', 'looking', 'would', 'perfume', 'perfumes', 'fragrance',
    'fragrances', 'scent', 'scents', 'bottle', 'custom', 'bespoke', 'sweet', 'woody',
    'fresh', 'floral', 'spicy', 'fruity', 'strong', 'light', 'soft', 'long', 'lasting',
    'men', 'man', 'women', 'woman', 'unisex', 'gift', 'diffuser', 'diffusers', 'accessory',
    'accessories', 'existing', 'ready', 'made', 'under', 'budget', 'cheaper', 'instead',
    'without', 'recommend', 'suggest', 'surprise', 'please', 'how', 'what', 'which',
    'inspired', 'car', 'room', 'home', 'office', 'evening',
}


def strip_accents(text: str) -> str:
    if not text:
        return ''
    normalized = unicodedata.normalize('NFKD', str(text))
    return ''.join(ch for ch in normalized if not unicodedata.combining(ch))


def normalize_text(text: str) -> str:
    if not text:
        return ''
    cleaned = strip_accents(text.lower())
    cleaned = (
        cleaned.replace('parfumperso', 'parfum perso')
        .replace('surmesure', 'sur mesure')
        .replace('ducoup', 'du coup')
        .replace('vasy', 'vas y')
        .replace('dejafaits', 'deja fait')
        .replace('dejafait', 'deja fait')
        .replace('toutfaits', 'tout fait')
        .replace('toutfait', 'tout fait')
    )
    cleaned = re.sub(r'\b(prets?)\s+aq\b', r'\1 a', cleaned)
    cleaned = re.sub(r'\b(prets?)\s+a\s+lemploi\b', r'\1 a l emploi', cleaned)
    cleaned = re.sub(r"['’`]", ' ', cleaned)
    cleaned = re.sub(r'[^a-z0-9\s]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def stem_token(token: str) -> str:
    """Racine légère bilingue FR/EN sans dépendance externe."""
    if len(token) <= 3:
        return token
    for suffix in (
        'issements', 'issement', 'ations', 'ation', 'ements', 'ement',
        'euses', 'euse', 'eux', 'aises', 'aise', 'iennes', 'ienne',
        'ables', 'able', 'ities', 'ity', 'ings', 'ing', 'ness',
        'es', 's', 'ee', 'e', 'ed', 'er', 'ly',
    ):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return token


def tokenize(text: str, remove_stopwords: bool = False) -> list[str]:
    norm = normalize_text(text)
    if not norm:
        return []
    tokens = norm.split()
    if remove_stopwords:
        tokens = [t for t in tokens if t not in STOPWORDS_FR_EN]
    return [stem_token(t) for t in tokens if t]


def extract_features(text: str) -> Counter:
    """Extrait unigrammes, bigrammes et n-grammes de caractères pour tolérer les fautes."""
    norm = normalize_text(text)
    feats: Counter = Counter()
    if not norm:
        return feats

    raw_words = norm.split()
    stemmed_words = [stem_token(w) for w in raw_words]

    for w, sw in zip(raw_words, stemmed_words):
        feats[f'w:{sw}'] += 2.2
        if w != sw:
            feats[f'w:{w}'] += 1.2
        if len(w) >= 4:
            padded = f'^{w}$'
            for i in range(len(padded) - 3):
                feats[f'c4:{padded[i:i + 4]}'] += 0.25

    for i in range(len(stemmed_words) - 1):
        feats[f'b:{stemmed_words[i]}_{stemmed_words[i + 1]}'] += 2.5

    return feats


def detecter_langue(prompt: str) -> str:
    """Détecte strictement la langue du message actuel ('fr' ou 'en')."""
    if not prompt or not isinstance(prompt, str):
        return 'fr'

    # Accents français explicites
    if re.search(r'[éèêëàâäîïôöùûüçœæ]', prompt.lower()):
        return 'fr'

    raw_words = normalize_text(prompt).split()
    if not raw_words:
        return 'fr'

    fr_score = sum(1 for w in raw_words if w in FRENCH_CUES)
    en_score = sum(1 for w in raw_words if w in ENGLISH_CUES)

    # Marqueurs grammaticaux très forts
    joined = f" {' '.join(raw_words)} "
    if any(p in joined for p in (' i want ', ' i am ', ' i need ', ' good morning ', ' thank you ', ' looking for ', ' how do ')):
        en_score += 2
    if any(p in joined for p in (' je veux ', ' je cherche ', ' s il ', ' bonjour ', ' merci ', ' pour femme ', ' pour homme ')):
        fr_score += 2

    if en_score > fr_score:
        return 'en'
    return 'fr'


def _parse_number(num_str: str, multiplier: str = '') -> float:
    cleaned = num_str.strip().replace(' ', '')
    # Gérer format 15.000 ou 15,000 comme séparateur de milliers
    if re.match(r'^\d{1,3}([.,]\d{3})+$', cleaned):
        cleaned = cleaned.replace('.', '').replace(',', '')
    else:
        cleaned = cleaned.replace(',', '.')
    try:
        val = float(cleaned)
    except ValueError:
        return 0.0
    mult = (multiplier or '').lower()
    if mult in ('k', 'mille', 'mil'):
        val *= 1000.0
    elif val < 1000 and not mult:
        # Un montant < 1000 sans k/mille est rarement un budget en FCFA (sauf erreur)
        pass
    return val


def extraire_contraintes(prompt: str) -> dict:
    """Extrait budget, contenance ml, genre, intensité et exclusions olfactives."""
    norm = normalize_text(prompt)
    raw_lower = strip_accents((prompt or '').lower())

    # 1. Contenance ml
    quantite_demandee_ml = 0
    ml_matches = re.findall(r'(\d+)\s*ml\b', raw_lower)
    if ml_matches:
        try:
            quantite_demandee_ml = int(ml_matches[-1])
        except ValueError:
            quantite_demandee_ml = 0
    elif any(k in norm for k in ('petit flacon', 'petite taille', 'small bottle', 'pocket')):
        quantite_demandee_ml = 30
    elif not any(
        phrase in norm
        for phrase in ('plus gros', 'plus grand', 'plus grande contenance', 'plus volumineux', 'biggest', 'largest')
    ) and any(k in norm for k in ('grand flacon', 'grande taille', 'large bottle', 'big bottle')):
        quantite_demandee_ml = 100

    # 2. Budget max FCFA (en excluant les valeurs liées à "ml" et les montants annulés)
    raw_sans_ml = re.sub(r'\d+\s*ml\b', ' ', raw_lower)
    # Neutraliser les montants explicitement écartés ("pas 50000", "au lieu de 50000", "plutôt que 50000", "not 50000")
    raw_sans_ml = re.sub(
        r'\b(?:pas|non|plus|au\s+lieu\s+de|plutot\s+que|instead\s+of|not)\s+(?:de\s+)?\d[\d\s.,]*(?:\s*(?:k|mille|mil))?(?:\s*(?:fcfa|xaf|francs?|f\b))?',
        ' ',
        raw_sans_ml,
    )
    budget_max_fcfa = 0

    budget_patterns = [
        r'(?:budgetr?(?:\s+max(?:imum)?)?|moins\s+de|maximum|max|under|below|around|environ|pour|jusqu\s*a|finalement|disons|seulement|du\s*coup|ducoup|plutot|actually|instead|only)\s*(?:est\s+|de\s+|est\s+de\s+|a\s+|:\s*)?(\d[\d\s.,]*)\s*(k|mille|mil)?\s*(?:fcfa|francs?|xaf|f\b)?',
        r'(\d[\d\s.,]*)\s*(k|mille|mil)?\s*(?:fcfa|xaf|francs?)\b',
        r'(\d[\d\s.,]*)\s*(k|mille)\b',
        r'(\d{4,})\s*f\b',
    ]
    budget_candidates: list[tuple[int, int]] = []
    for pattern in budget_patterns:
        for match in re.finditer(pattern, raw_sans_ml):
            num_str, mult = match.group(1), match.group(2)
            parsed_budget = _parse_number(num_str, mult)
            if parsed_budget >= 500:
                budget_candidates.append((match.end(), int(round(parsed_budget))))

    if budget_candidates:
        # En cas de révision dans la même phrase ("javais 50000 ... pour 20000"),
        # on retient le montant valide mentionné le plus tardivement dans la phrase.
        budget_candidates.sort(key=lambda item: item[0])
        budget_max_fcfa = budget_candidates[-1][1]

    # 3. Genre cible: le genre d'un accompagnateur ne désigne pas le porteur du parfum.
    genre = None
    words = set(norm.split())
    male_recipients = (
        'pour homme', 'pour un homme', 'pour mon mari', 'pour mon copain',
        'for men', 'for a man', 'for my husband', 'for my boyfriend',
    )
    female_recipients = (
        'pour femme', 'pour une femme', 'pour ma femme', 'pour ma copine',
        'for women', 'for a woman', 'for my wife', 'for my girlfriend',
    )
    dating_a_man = (
        'sortir avec un homme', 'sortie avec un homme', 'rendez vous avec un homme',
        'date avec un homme', 'diner avec un homme', 'sortir avec mon copain',
        'going out with a man', 'going on a date with a man', 'date with a man',
        'dinner with a man', 'going out with my boyfriend',
    )
    if words & {'mixte', 'unisexe', 'unisex'}:
        genre = 'mixte'
    elif any(cue in norm for cue in female_recipients):
        genre = 'femme'
    elif any(cue in norm for cue in male_recipients):
        genre = 'homme'
    elif any(cue in norm for cue in dating_a_man):
        genre = 'femme'
    elif words & {'homme', 'hommes', 'masculin', 'masculine', 'monsieur', 'mari', 'copain', 'papa', 'pere', 'garcon', 'men', 'man', 'male', 'husband', 'boyfriend'}:
        genre = 'homme'
    elif words & {'femme', 'femmes', 'feminin', 'feminine', 'madame', 'mademoiselle', 'copine', 'epouse', 'maman', 'mere', 'fille', 'women', 'woman', 'female', 'wife', 'girlfriend'}:
        genre = 'femme'

    # 4. Intensité
    intensite = None
    if any(p in norm for p in ('tres fort', 'tres forte', 'tres intense', 'extreme', 'very strong')):
        intensite = 'très forte'
    elif words & {'fort', 'forte', 'intense', 'intenses', 'tenace', 'tenaces', 'puissant', 'puissante', 'strong', 'powerful'} or 'longue tenue' in norm or 'long lasting' in norm:
        intensite = 'forte'
    elif words & {'leger', 'legere', 'discret', 'discrete', 'subtil', 'subtile', 'light', 'subtle'}:
        intensite = 'légère'
    elif words & {'moyen', 'moyenne', 'equilibre', 'equilibree', 'moderate', 'medium'}:
        intensite = 'moyenne'

    nombre_essences = None
    count_match = re.search(r'\b(\d+|une?|deux|trois)\s+essences?\b', norm)
    if count_match:
        raw_count = count_match.group(1)
        nombre_essences = {'un': 1, 'une': 1, 'deux': 2, 'trois': 3}.get(raw_count)
        if nombre_essences is None:
            nombre_essences = int(raw_count)
        if not 1 <= nombre_essences <= 3:
            nombre_essences = None

    # 5. Exclusions ("sans vanille", "pas trop sucré", "without oud")
    exclusions = []
    for match in re.findall(r'(?:sans|pas de|pas trop|eviter|without|no)\s+([a-z0-9]+(?:\s+[a-z0-9]+)?)', norm):
        for tok in tokenize(match, remove_stopwords=True):
            if tok in {'budget', 'limit', 'limite', 'illimite', 'fcfa', 'xaf'}:
                continue
            if tok not in exclusions:
                exclusions.append(tok)

    reset_budget = any(
        p in norm
        for p in (
            'peu importe le budget', 'pas de limite de budget', 'pas de budget limite',
            'sans limite de budget', 'sans budget limite', 'aucune limite',
            'aucun budget limite', 'budget sans limite', 'budget illimite',
            'no budget limit', 'any budget', 'illimite', 'illimitee', 'sans limite',
            'pas de limite', 'aucune limite de prix', 'no limit', 'unlimited',
        )
    )
    low_budget = not reset_budget and any(
        p in norm
        for p in (
            'pas un grand budget', 'petit budget', 'budget limite', 'budget serre',
            'budget bas', 'pas cher', 'moins cher', 'le moins cher',
            'le moins couteux', 'economique', 'abordable',
            'small budget', 'low budget', 'tight budget', 'cheapest', 'affordable',
        )
    )
    premium_cue = bool(
        re.search(r'\bplus\s+cher(?:e|es|s)?\b|\bplus\s+couteu(?:x|se|ses)\b', norm)
    ) or any(
        phrase in norm
        for phrase in (
            'plus cher', 'le plus cher', 'plus couteux', 'le plus couteux',
            'haut de gamme', 'premium', 'most expensive', 'high end',
        )
    )
    high_budget_cue = any(
        phrase in norm
        for phrase in (
            'grand budget', 'tres grand budget', 'gros budget', 'budget eleve',
            'budget confortable', 'budget genereux', 'budget important',
            'large budget', 'big budget', 'generous budget', 'budget is no problem',
            'je peux mettre le prix', 'peu importe le prix',
        )
    )
    # À partir de 50 000 FCFA, traiter le budget comme confortable pour
    # une création sur mesure et chercher le meilleur accord qui y tient.
    high_numeric_budget = budget_max_fcfa >= 50000
    price_limit_cue = bool(
        re.search(
            r'\b(?:prix|price)\s+(?:maximum|maximal|max|limite)\b'
            r'|\b(?:maximum|maximal|max)\s+(?:prix|price)\b',
            norm,
        )
    )
    budget_non_precise = bool(
        (re.search(r'\bbudget\b|\bbudgets\b', norm) or price_limit_cue)
        and not budget_max_fcfa
        and not reset_budget
    )
    wants_largest_flacon = reset_budget or premium_cue or any(
        phrase in norm
        for phrase in (
            'plus gros', 'plus grand', 'plus grande contenance',
            'plus volumineux', 'biggest', 'largest',
        )
    )

    return {
        'budget_max_fcfa': budget_max_fcfa,
        'quantite_demandee_ml': quantite_demandee_ml,
        'genre': genre,
        'intensite': intensite,
        'exclusions': exclusions,
        'low_budget': low_budget,
        'budget_non_precise': budget_non_precise,
        'reset_budget': reset_budget,
        'prefer_largest_flacon': wants_largest_flacon,
        'prefer_expensive_essences': not low_budget and (
            reset_budget or wants_largest_flacon or premium_cue
            or high_budget_cue or high_numeric_budget
        ),
        'nombre_essences': nombre_essences,
    }


class LiaNaiveBayesIntentClassifier:
    """
    Classifieur d'intention par Régression Logistique Multinomiale (Softmax + régularisation L2)
    sur vecteurs TF-IDF (unigrammes, bigrammes et n-grammes de caractères), 100 % sérialisable en JSON.
    """

    def __init__(self, alpha: float = 0.05, epochs: int = 120, lr: float = 0.45, l2: float = 1e-4):
        self.alpha = alpha
        self.epochs = epochs
        self.lr = lr
        self.l2 = l2
        self.weights: dict[str, dict[str, float]] = {}
        self.biases: dict[str, float] = {}
        self.idf: dict[str, float] = {}
        self.classes: list[str] = []

    def _vectorize(self, text: str) -> dict[str, float]:
        feats = extract_features(text)
        vec = {f: tf * self.idf[f] for f, tf in feats.items() if f in self.idf}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {f: v / norm for f, v in vec.items()}

    def fit(self, samples: list[tuple[str, str]]) -> dict:
        if not samples:
            return {'num_samples': 0, 'num_classes': 0}

        doc_features: list[tuple[Counter, str]] = []
        df: Counter = Counter()
        class_counts: Counter = Counter()

        for text, label in samples:
            feats = extract_features(text)
            if not feats:
                continue
            doc_features.append((feats, label))
            class_counts[label] += 1
            for f in feats.keys():
                df[f] += 1

        n_docs = len(doc_features)
        self.classes = sorted(class_counts.keys())
        self.idf = {
            f: math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0
            for f, freq in df.items()
        }
        vocab_size = max(1, len(self.idf))

        train_vecs: list[tuple[dict[str, float], str]] = []
        for feats, label in doc_features:
            vec = {f: tf * self.idf[f] for f, tf in feats.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            train_vecs.append(({f: v / norm for f, v in vec.items()}, label))

        self.weights = {c: defaultdict(float) for c in self.classes}
        self.biases = {c: 0.0 for c in self.classes}

        rng = random.Random(42)
        for ep in range(self.epochs):
            rng.shuffle(train_vecs)
            step = self.lr / (1.0 + 0.02 * ep)
            for vec, y in train_vecs:
                logits = {
                    c: self.biases[c] + sum(self.weights[c].get(f, 0.0) * val for f, val in vec.items())
                    for c in self.classes
                }
                max_l = max(logits.values())
                exps = {c: math.exp(logits[c] - max_l) for c in self.classes}
                tot = sum(exps.values()) or 1.0
                for c in self.classes:
                    err = (exps[c] / tot) - (1.0 if c == y else 0.0)
                    self.biases[c] -= step * err
                    w_c = self.weights[c]
                    for f, val in vec.items():
                        w_c[f] = w_c[f] * (1.0 - step * self.l2) - step * err * val

        # Nettoyer les poids quasi-nuls pour alléger lia_model.json
        self.weights = {
            c: {f: round(w, 6) for f, w in w_dict.items() if abs(w) > 1e-4}
            for c, w_dict in self.weights.items()
        }
        self.biases = {c: round(b, 6) for c, b in self.biases.items()}

        return {
            'num_samples': n_docs,
            'num_classes': len(self.classes),
            'vocab_size': vocab_size,
        }

    def predict(self, text: str) -> tuple[str, float, dict[str, float]]:
        if not self.classes:
            return 'parfum_sur_mesure', 0.0, {}

        vec = self._vectorize(text)
        logits = {
            c: self.biases.get(c, 0.0) + sum(self.weights.get(c, {}).get(f, 0.0) * val for f, val in vec.items())
            for c in self.classes
        }

        max_log = max(logits.values())
        exp_scores = {c: math.exp(s - max_log) for c, s in logits.items()}
        total_exp = sum(exp_scores.values()) or 1.0
        probs = {c: v / total_exp for c, v in exp_scores.items()}

        best_class = max(probs.items(), key=lambda item: item[1])[0]
        return best_class, probs[best_class], probs

    def to_dict(self) -> dict:
        return {
            'alpha': self.alpha,
            'epochs': self.epochs,
            'lr': self.lr,
            'l2': self.l2,
            'classes': self.classes,
            'biases': self.biases,
            'weights': self.weights,
            'idf': self.idf,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'LiaNaiveBayesIntentClassifier':
        obj = cls(
            alpha=float(data.get('alpha', 0.05)),
            epochs=int(data.get('epochs', 120)),
            lr=float(data.get('lr', 0.45)),
            l2=float(data.get('l2', 1e-4)),
        )
        obj.classes = list(data.get('classes', []))
        obj.biases = dict(data.get('biases', {}))
        obj.weights = dict(data.get('weights', {}))
        obj.idf = dict(data.get('idf', {}))
        return obj


def load_training_data(data_path: Path | None = None) -> dict:
    path = Path(data_path) if data_path else TRAINING_DATA_PATH
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def _is_pure_greeting_message(text: str) -> bool:
    norm = normalize_text(text)
    words = set(norm.split())
    if not words or len(words) > 4:
        return False
    greeting_tokens = {
        'bonjour', 'bonsoir', 'salut', 'coucou', 'yo', 'wesh', 'cc', 'slt', 'bjr', 'bsr',
        'hello', 'hi', 'hey', 'hola', 'morning', 'evening', 'afternoon', 'good',
    }
    if not (words & greeting_tokens):
        return False
    non_greeting = words - greeting_tokens - {'a', 'tous', 'tout', 'le', 'monde', 'bro', 'frere', 'mec', 'numba', 'lia', 'ia', 'ai', 'there', 'guys'}
    return not non_greeting


def _is_user_correction_or_dissatisfaction(text: str) -> bool:
    """Détecte si le client corrige Numba AI ou exprime son insatisfaction au tour suivant."""
    norm = normalize_text(text)
    if not norm:
        return False
    if norm in ('non merci', 'no thanks', 'no thank you'):
        return False
    correction_cues = (
        'pas ca', 'c est pas ca', 'ce n est pas ca', 'pas ce que',
        'tu ne comprends pas', 'tu comprends pas', 'tu n as pas bien compris',
        'tu as mal compris', 'tu as pas compris', 'tu m as pas compris', 'tu ma pas compris',
        'tu te trompes', 'tu t es trompe', 'je t ai dit', 'je tai dit',
        'tu m as propose', 'tu ma proposer', 'pourquoi tu', 'n importe quoi',
        'pas demande', 'pas dit', 'je voulais pas', 'je ne voulais pas', 'mais je veux',
        'je nai pas demande', 'je n ai pas demande', 'j ai pas demande',
        'je n ai jamais demande', 'je n ai pas demande ca', 'pas ce que j ai demande',
        'pas ca', 'c est pas ca', 'ce n est pas ca', 'pas ce que je voulais',
        'je ne veux pas ca', 'je veux pas ca', 'je ne veux pas de ca',
        'je veux pas de ca', 'ce n est pas ce que je voulais',
        'i didnt ask', 'i didn t ask', 'i did not ask', 'i never asked',
        'i didnt request', 'i didn t request', 'i did not request',
        'not what i asked', 'not what i requested', 'thats not what i asked',
        'i dont want that', 'i don t want that', 'i do not want that',
        'je veux pas de', 'je ne veux pas de', 'i do not want', 'i dont want',
        'rien a voir', 'mauvaise reponse', 'pas du tout', 'javais demande', 'j avais demande',
        'hors budget', 'pas un grand budget', 'trop cher', 'il ya pas', 'il y a pas',
        'non je veux', 'non je voulais', 'non plutot', 'non un ', 'non une ', 'non des ',
        'not what i', 'you misunderstood', 'you did not understand', 'wrong', 'i asked for', 'no i want', 'no i meant',
    )
    if any(p in norm for p in correction_cues):
        return True
    words = norm.split()
    # Un refus seul est ambigu (« non » à une question), mais une correction
    # suivie d'une catégorie explicite doit toujours remplacer l'ancien sujet.
    if words and words[0] in ('non', 'no') and len(words) >= 2:
        return True
    return False


def _category_mention_is_negated(text: str, cue: str) -> bool:
    norm = normalize_text(text)
    cue_norm = normalize_text(cue)
    if not cue_norm:
        return False
    matches = list(re.finditer(rf'\b{re.escape(cue_norm)}\b', norm))
    if not matches:
        return False
    prefix = norm[:matches[-1].start()].rstrip()
    return any(prefix.endswith(ending) for ending in (
        'ne veux pas', 'ne veux pas de', 'ne veux pas d',
        'veux pas', 'veux pas de', 'veux pas d',
        'ne veut pas', 'ne veut pas de', 'ne veut pas d',
        'pas de', 'pas d', 'pas des', 'sans',
        'n aime pas', 'ne aime pas', 'aime pas',
        'pas demande', 'pas demande de', 'pas demande d',
        'pas demander', 'pas demander de', 'pas demander d',
        'pas commande', 'pas commande de', 'pas commande d',
        'laisse tomber', 'oublie', 'arrete',
        'did not ask for', 'didnt ask for', 'didn t ask for',
        'never asked for', 'not ask for', 'did not request',
        'didn t request', 'never requested', 'not what i asked for',
        'do not want', 'dont want', 'don t want', 'not want',
        'do not like', 'dont like', 'don t like', 'dislike', 'no',
        'forget', 'drop', 'stop',
    ))


def _explicitly_rejected_product_categories(text: str) -> set[str]:
    categories = {
        'diffuseur': ('diffuseur', 'diffuseurs', 'diffuser', 'diffusers'),
        'accessoire': (
            'accessoire', 'accessoires', 'accessory', 'accessories',
            'vaporisateur', 'coffret', 'montre', 'montres', 'watch', 'watches',
        ),
        'parfum': ('parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'fragrances'),
    }
    return {
        category
        for category, cues in categories.items()
        if any(_category_mention_is_negated(text, cue) for cue in cues)
    }


def _is_cancel_or_change_subject_request(text: str) -> bool:
    norm = normalize_text(text)
    exact_cancel_phrases = {
        'rien', 'non rien', 'rien merci', 'non merci', 'rien de plus',
        'rien d autre', 'rien d autre merci', 'c est bon', 'ca ira',
        'c est bon merci', 'non c est bon', 'non c est bon merci',
        'c est tout', 'c est tout merci', 'finalement non',
        'non merci finalement', 'on verra plus tard', 'pas maintenant',
        'non pas maintenant', 'pas pour le moment', 'ca ira comme ca',
        'ca suffit', 'pas besoin', 'je ne veux rien', 'je veux rien',
        'je n en veux pas', 'j en veux pas', 'je n en ai pas besoin',
        'j en ai pas besoin', 'j ai besoin de rien', 'laisse',
        'laisse faire', 'laisse tomber', 'oublie', 'annule',
        'never mind', 'nevermind', 'forget it', 'drop it', 'cancel it',
        'nothing', 'nothing else', 'no thanks', 'no thank you',
        'that is all', 'thats all', 'i am good', 'im good',
        'i do not need anything', 'i dont need anything',
        'i don t need anything', 'do nothing',
    }
    if norm in exact_cancel_phrases and '?' not in text:
        return True
    cues = (
        'laisse tomber', 'laissons tomber', 'laisse ca', 'non rien laisse',
        'rien laisse', 'non rien', 'rien finalement', 'ne fais rien',
        'fais rien', 'rien ne m interesse', 'rien ne m interesse',
        'je ne veux rien', 'je veux rien', 'je n en veux pas', 'j en veux pas',
        'j ai besoin de rien', 'je n en ai pas besoin', 'j en ai pas besoin',
        'c est bon laisse', 'c est bon on arrete', 'on arrete',
        'on laisse', 'on en reste la', 'pas la peine', 'pas besoin',
        'finalement non', 'non merci finalement', 'on verra plus tard',
        'pas maintenant', 'pas pour le moment', 'ca ira comme ca',
        'not necessary', 'nothing else', 'nothing more', 'no need',
        'not now', 'not right now', 'maybe later', 'we can leave it',
        'i do not need anything', 'i dont need anything', 'i don t need anything',
        'that is all', 'thats all', 'i am good', 'im good',
        'oublie ca', 'oublions ca', 'arrete la', 'arretons la', 'stop', 'annule',
        'never mind', 'nevermind', 'forget it', 'drop it', 'cancel it',
        'forget accessories', 'forget the accessories', 'drop accessories',
        'stop accessories', 'forget that',
        'changeons de sujet', 'change de sujet', 'passons a autre chose',
        'parlons d autre chose', 'switch topics', 'change the subject',
    )
    if not any(cue in norm for cue in cues) or '?' in text:
        return False
    # Une nouvelle demande explicite prend le dessus sur l'annulation de l'ancien fil.
    if _explicit_product_intent(text) or _is_alternative_proposal_request(text):
        return False
    # Une phrase peut arrêter l'ancienne proposition tout en donnant la
    # nouvelle demande (« pas ça, mais plutôt une senteur vanillée »).
    # Le segment positif après le marqueur de contraste doit être conservé.
    if _has_positive_request_after_correction(norm):
        return False
    return not any(
        cue in norm for cue in ('livraison', 'paiement', 'commande', 'panier', 'adresse')
    )


def _has_positive_request_after_correction(text: str) -> bool:
    norm = normalize_text(text)
    contrast_markers = (
        ' mais ', ' plutot ', ' a la place ', ' par contre ',
        ' instead ', ' rather ', ' but ', ' je veux ', ' je cherche ',
        ' propose moi ', ' donne moi ', ' j aimerais ', ' je voudrais ',
    )
    padded = f" {norm} "
    for marker in contrast_markers:
        if marker in padded:
            positive_part = padded.rsplit(marker, 1)[-1].strip()
            if positive_part and _has_current_product_signal(positive_part):
                return True
    return False


def _is_unrequested_proposal_correction(text: str) -> bool:
    norm = normalize_text(text)
    return any(cue in norm for cue in (
        'pas ca', 'c est pas ca', 'ce n est pas ca',
        'pas demande', 'pas demander', 'je voulais pas ca',
        'je ne voulais pas ca', 'je n ai pas demande',
        'je ne veux pas ca', 'je veux pas ca', 'je ne veux pas de ca',
        'je veux pas de ca',
        'je nai pas demande', 'j ai pas demande',
        'pas ce que j ai demande', 'pas ce que je voulais',
        'i didnt ask', 'i didn t ask', 'i did not ask', 'i never asked',
        'i didnt request', 'i didn t request', 'i did not request',
        'not what i asked', 'not what i requested',
        'i dont want that', 'i don t want that', 'i do not want that',
    ))


def _cancel_proposal_response(lang: str) -> dict:
    message = (
        "D’accord, j’arrête cette proposition. Je n’ajoute rien et j’attends ta prochaine demande."
        if lang == 'fr'
        else "All right, I will stop this suggestion. I will not add anything and will wait for your next request."
    )
    return _build_empty_response(message)


def _rejected_proposal_direction_response(
    rejected_categories: set[str],
    lang: str,
    rejected_label: str = '',
) -> dict:
    available = []
    if 'parfum' not in rejected_categories:
        available.append('un parfum')
    if 'diffuseur' not in rejected_categories:
        available.append('un diffuseur')
    if 'accessoire' not in rejected_categories:
        available.append('un accessoire')
    if lang == 'fr':
        choices = ', '.join(available[:-1])
        if len(available) > 1:
            choices += f" ou {available[-1]}"
        elif available:
            choices = available[0]
        rejected = rejected_label or 'cette proposition'
        message = (
            f"Tu as raison, tu ne m’avais pas demandé {rejected}. Je retire cette proposition. "
            f"Que recherches-tu plutôt : {choices or 'autre chose'} ?"
        )
    else:
        choices = ', '.join(available[:-1])
        if len(available) > 1:
            choices += f" or {available[-1]}"
        elif available:
            choices = available[0]
        rejected = rejected_label or 'that suggestion'
        message = (
            f"You are right; you did not ask me for {rejected}. I am withdrawing that suggestion. "
            f"What would you like instead: {choices or 'something else'}?"
        )
    response = _build_empty_response(message)
    response['_lia_pending_question'] = {
        'type': 'rejected_proposal_waiting_direction',
        'question': message,
        'rejected_categories': sorted(rejected_categories),
    }
    return response


def _explicit_product_intent(text: str) -> str | None:
    """Retourne la catégorie explicitement demandée dans le message courant."""
    norm = normalize_text(text)
    asks_for_available_perfumes = any(cue in norm for cue in (
        'avez vous', 'as tu', 'quels parfums', 'quelles parfums',
        'montre moi', 'in stock', 'available perfumes',
        'what perfumes do you have', 'which perfumes do you have',
    ))
    if (
        any(cue in norm for cue in (
            'pret a l emploi', 'pret a porter', 'tout fait', 'deja prepare',
            'deja fait', 'existant', 'ready made', 'ready to wear',
        ))
        and not _category_mention_is_negated(norm, 'parfum')
    ):
        return 'parfum_existant'
    if (
        any(cue in norm for cue in (
        'sur mesure', 'personnalise', 'composer un parfum', 'compose moi',
        'creation', 'cree moi un parfum', 'custom', 'bespoke',
        ))
        and not _category_mention_is_negated(norm, 'parfum')
    ):
        return 'parfum_sur_mesure'
    category_cues = {
        'diffuseur': ('diffuseur', 'diffuseurs', 'diffuser', 'diffusers'),
        'accessoire': (
            'accessoire', 'accessoires', 'accessory', 'accessories',
            'vaporisateur', 'coffret', 'montre', 'montres', 'watch', 'watches',
        ),
        'parfum': ('parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'fragrances'),
    }
    mentions = [
        (norm.rfind(cue), category)
        for category, cues in category_cues.items()
        for cue in cues
        if norm.rfind(cue) >= 0 and not _category_mention_is_negated(norm, cue)
    ]
    if not mentions:
        return None
    category = max(mentions)[1]
    if category == 'parfum':
        if asks_for_available_perfumes:
            return 'parfum_existant'
        if any(cue in norm for cue in ('deja fait', 'pret a l emploi', 'tout fait', 'en rayon', 'existant', 'ready made', 'ready to wear')):
            return 'parfum_existant'
        return 'parfum_sur_mesure'
    return category


def _is_composition_blend_request(text: str) -> bool:
    norm = normalize_text(text)
    return bool(
        extraire_contraintes(text).get('nombre_essences')
        and any(cue in norm for cue in ('melanger', 'mixer', 'combiner', 'blend', 'accord'))
    )


def evaluate_classifier(samples: list[tuple[str, str]], folds: int = 5) -> dict:
    """Évalue la précision du classifieur par validation croisée stratifiée."""
    if len(samples) < folds:
        clf = LiaNaiveBayesIntentClassifier()
        clf.fit(samples)
        correct = sum(1 for text, label in samples if clf.predict(text)[0] == label)
        return {
            'accuracy': round(correct / max(1, len(samples)), 4),
            'correct': correct,
            'total': len(samples),
            'per_class': {},
        }

    by_class: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for text, label in samples:
        by_class[label].append((text, label))

    fold_buckets: list[list[tuple[str, str]]] = [[] for _ in range(folds)]
    for label in sorted(by_class.keys()):
        for idx, item in enumerate(by_class[label]):
            fold_buckets[idx % folds].append(item)

    total = 0
    correct = 0
    per_class_total: Counter = Counter()
    per_class_correct: Counter = Counter()

    for i in range(folds):
        test_set = fold_buckets[i]
        train_set = [item for j in range(folds) if j != i for item in fold_buckets[j]]
        clf = LiaNaiveBayesIntentClassifier()
        clf.fit(train_set)
        for text, expected in test_set:
            pred, _, _ = clf.predict(text)
            total += 1
            per_class_total[expected] += 1
            if pred == expected:
                correct += 1
                per_class_correct[expected] += 1

    per_class = {
        label: round(per_class_correct[label] / max(1, cnt), 4)
        for label, cnt in sorted(per_class_total.items())
    }
    return {
        'accuracy': round(correct / max(1, total), 4),
        'correct': correct,
        'total': total,
        'per_class': per_class,
    }


def build_model_payload(
    data_path: Path | None = None,
) -> dict:
    """Construit un modèle en mémoire sans remplacer le modèle actuellement servi."""
    training_data = load_training_data(data_path)
    samples: list[tuple[str, str]] = []
    for intent_name, examples in (training_data.get('intents') or {}).items():
        for ex in examples or []:
            if isinstance(ex, str) and ex.strip():
                samples.append((ex.strip(), intent_name))

    clf = LiaNaiveBayesIntentClassifier(alpha=0.05)
    fit_stats = clf.fit(samples)

    model_payload = {
        'version': training_data.get('version', '1.0.0'),
        'trained_at': datetime.now(dt_timezone.utc).isoformat(),
        'training_stats': {
            **fit_stats,
            'conversation_samples_added': 0,
        },
        'classifier': clf.to_dict(),
        'olfactory_lexicon': training_data.get('olfactory_lexicon', {}),
        'faq_responses': training_data.get('faq_responses', []),
    }
    return {
        'model_payload': model_payload,
        'training_stats': model_payload['training_stats'],
        'evaluation': evaluate_classifier(samples),
    }


def train_and_save_model(
    data_path: Path | None = None,
    model_path: Path | None = None,
    evaluate: bool = False,
) -> dict:
    """Entraîne le modèle local Lia et sauvegarde `laboratoire/lia_model.json`."""
    global _CACHED_MODEL, _CACHED_MODEL_MTIME

    built = build_model_payload(data_path=data_path)
    model_payload = built['model_payload']
    eval_stats = built['evaluation'] if evaluate else None

    target_path = Path(model_path) if model_path else MODEL_PATH
    with _MODEL_LOCK:
        with open(target_path, 'w', encoding='utf-8') as fh:
            json.dump(model_payload, fh, ensure_ascii=False, indent=2)

        _CACHED_MODEL = model_payload
        try:
            _CACHED_MODEL_MTIME = target_path.stat().st_mtime
        except OSError:
            _CACHED_MODEL_MTIME = None

    return {
        'model_path': str(target_path),
        'training_stats': model_payload['training_stats'],
        'evaluation': eval_stats,
    }


def get_loaded_model() -> dict:
    """Charge le modèle entraîné en mémoire (thread-safe) avec rechargement si `lia_model.json` change."""
    global _CACHED_MODEL, _CACHED_MODEL_MTIME

    with _MODEL_LOCK:
        if MODEL_PATH.exists():
            mtime = MODEL_PATH.stat().st_mtime
            if _CACHED_MODEL is not None and _CACHED_MODEL_MTIME == mtime:
                return _CACHED_MODEL
            with open(MODEL_PATH, 'r', encoding='utf-8') as fh:
                _CACHED_MODEL = json.load(fh)
            _CACHED_MODEL_MTIME = mtime
            return _CACHED_MODEL

    # Entraînement initial à la volée si le fichier n'a pas encore été généré
    train_and_save_model()
    return _CACHED_MODEL


def _expand_query_tokens(prompt: str, lexicon: dict[str, list[str]]) -> tuple[Counter, str]:
    """
    Transforme la requête client en vecteur de termes pondérés en utilisant le lexique olfactif.
    Retourne (query_weights, normalized_prompt).
    """
    norm = normalize_text(prompt)
    raw_words = norm.split()
    weights: Counter = Counter()

    for w in raw_words:
        if w in STOPWORDS_FR_EN:
            continue
        sw = stem_token(w)
        weights[sw] += 2.0
        if w != sw:
            weights[w] += 1.0

        # Expansion olfactive directe et racinisée
        for lex_key in (w, sw):
            if lex_key in lexicon:
                for syn in lexicon[lex_key]:
                    syn_tok = stem_token(normalize_text(syn))
                    if syn_tok:
                        weights[syn_tok] += 1.0

    # Expansion sur clés multi-mots ou préfixes du lexique
    for lex_key, synonyms in lexicon.items():
        if lex_key in norm and lex_key not in raw_words:
            for syn in synonyms:
                syn_tok = stem_token(normalize_text(syn))
                if syn_tok:
                    weights[syn_tok] += 0.9

    return weights, norm


def _score_catalogue_candidates(
    prompt: str,
    candidates: list[dict],
    constraints: dict,
    lexicon: dict[str, list[str]],
) -> list[dict]:
    """
    Calcule un score de pertinence TF-IDF + attributs métier + correspondance floue
    pour chaque item du catalogue (`doc_tokens`, `title_text`, `notes_text`, etc.).
    """
    if not candidates:
        return []

    query_weights, norm_prompt = _expand_query_tokens(prompt, lexicon)
    exclusions = set(constraints.get('exclusions') or [])
    wanted_genre = constraints.get('genre')
    wanted_intensite = constraints.get('intensite')

    # Calcul IDF local sur les candidats actifs
    n_docs = len(candidates)
    df: Counter = Counter()
    for item in candidates:
        for tok in set(item['tokens'].keys()):
            df[tok] += 1

    idf = {tok: math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0 for tok, freq in df.items()}

    scored = []
    for item in candidates:
        doc_tokens: Counter = item['tokens']
        dot = 0.0
        doc_norm_sq = 0.0
        for tok, tf_weight in doc_tokens.items():
            w = tf_weight * idf.get(tok, 1.0)
            doc_norm_sq += w * w
            if tok in query_weights:
                dot += w * query_weights[tok] * idf.get(tok, 1.0)

        q_norm_sq = sum((qw * idf.get(tok, 1.0)) ** 2 for tok, qw in query_weights.items())
        cosine = dot / (math.sqrt(doc_norm_sq) * math.sqrt(q_norm_sq)) if (doc_norm_sq > 0 and q_norm_sq > 0) else 0.0

        score = cosine * 3.0

        # Correspondance exacte ou floue sur nom / marque / inspiré_de (ex: "sauvage dior", "baccarat")
        title_norm = item.get('title_norm', '')
        inspire_norm = item.get('inspire_norm', '')
        if inspire_norm and (inspire_norm in norm_prompt or any(part in norm_prompt for part in inspire_norm.split() if len(part) >= 4)):
            score += 2.5
        if title_norm and any(part in norm_prompt for part in title_norm.split() if len(part) >= 4):
            score += 1.6

        # Tolérance fautes de frappe sur le nom / marque / inspiré_de (cible courte = ultra rapide)
        meaningful_words = [w for w in norm_prompt.split() if len(w) >= 4 and w not in STOPWORDS_FR_EN]
        title_words = [iw for iw in (title_norm + ' ' + inspire_norm).split() if len(iw) >= 4]
        if title_words:
            title_word_set = set(title_words)
            for qw in meaningful_words:
                if qw in title_word_set:
                    continue
                best_ratio = 0.0
                for iw in title_words:
                    if abs(len(qw) - len(iw)) <= 2:
                        r = SequenceMatcher(None, qw, iw).ratio()
                        if r > best_ratio:
                            best_ratio = r
                if best_ratio >= 0.82:
                    score += best_ratio * 0.8

        # Alignement genre
        item_genre = item.get('genre_cible')
        if wanted_genre and item_genre:
            if item_genre == wanted_genre:
                score += 0.55
            elif item_genre == 'mixte':
                score += 0.20
            else:
                score -= 0.45

        # Alignement intensité
        item_intensite = item.get('intensite')
        if wanted_intensite and item_intensite:
            if item_intensite == wanted_intensite:
                score += 0.45
            elif wanted_intensite == 'forte' and item_intensite == 'très forte':
                score += 0.35

        # Pénalité exclusions ("sans vanille")
        if exclusions:
            full_stemmed = set(doc_tokens.keys())
            if exclusions & full_stemmed:
                score -= 2.0

        # Léger tie-breaker popularité
        if item.get('is_featured'):
            score += 0.08

        scored.append({**item, 'score': score})

    scored.sort(key=lambda x: x['score'], reverse=True)
    return scored


def _build_parfum_candidates(budget_max: int = 0) -> list[dict]:
    from django.db import connection
    from django.db.models import Count, Max
    from catalogue.models import Parfum

    base_qs = Parfum.objects.filter(actif=True, stock_quantite__gt=0)
    agg = base_qs.aggregate(c=Count('id'), m=Max('date_modification'))
    sig = (connection.alias, agg['c'] or 0, str(agg['m'] or ''))

    with _CATALOG_LOCK:
        cached = _CATALOG_CACHE.get('parfum')
        if cached and cached[0] == sig:
            candidates = cached[1]
        else:
            candidates = None

    if candidates is None:
        qs = base_qs.select_related('categorie').prefetch_related('tags_associes__tag')
        candidates = []
        for p in qs:
            tags_text = ' '.join(f"{ta.tag.nom} {ta.valeur}" for ta in p.tags_associes.all() if ta.valeur)
            title_str = f"{p.nom} {p.marque}"
            notes_str = f"{p.notes_tete} {p.notes_coeur} {p.notes_fond} {tags_text}"
            desc_str = f"{p.description_courte} {p.description_longue} {p.description_ia} {p.categorie.nom if p.categorie else ''}"

            tokens = Counter()
            for tok in tokenize(title_str, remove_stopwords=True):
                tokens[tok] += 3.0
            for tok in tokenize(p.inspire_de or '', remove_stopwords=True):
                tokens[tok] += 3.2
            for tok in tokenize(notes_str, remove_stopwords=True):
                tokens[tok] += 2.5
            for tok in tokenize(f"{p.genre_cible} {p.intensite}", remove_stopwords=True):
                tokens[tok] += 2.0
            for tok in tokenize(desc_str, remove_stopwords=True):
                tokens[tok] += 1.2

            candidates.append({
                'obj': p,
                'id': p.id,
                'nom': p.nom,
                'prix': float(p.prix_actuel),
                'prix_unitaire': float(p.prix_unitaire),
                'contenance_ml': p.contenance_ml,
                'genre_cible': p.genre_cible,
                'intensite': p.intensite,
                'title_norm': normalize_text(title_str),
                'inspire_norm': normalize_text(p.inspire_de or ''),
                'notes_norm': normalize_text(notes_str),
                'is_featured': bool(p.est_bestseller or p.est_hotseller),
                'tokens': tokens,
            })
        with _CATALOG_LOCK:
            _CATALOG_CACHE['parfum'] = (sig, candidates)

    if budget_max > 0:
        return [c for c in candidates if c['prix_unitaire'] <= budget_max]
    return candidates


def _build_essence_candidates() -> list[dict]:
    from django.db import connection
    from django.db.models import Count, Max, Sum
    from catalogue.models import Essence, LotEssence

    lots_qs = LotEssence.objects.filter(actif=True, stock_ml__gt=0)
    lot_agg = lots_qs.aggregate(c=Count('id'), s=Sum('stock_ml'))
    ess_agg = Essence.objects.filter(actif=True, prix_par_ml__gt=0).aggregate(c=Count('id'), m=Max('date_modification'))
    sig = (
        connection.alias,
        ess_agg['c'] or 0,
        str(ess_agg['m'] or ''),
        lot_agg['c'] or 0,
        str(lot_agg['s'] or ''),
    )

    with _CATALOG_LOCK:
        cached = _CATALOG_CACHE.get('essence')
        if cached and cached[0] == sig:
            return cached[1]

    stock_by_essence: dict[int, float] = defaultdict(float)
    for row in lots_qs.values('essence_id', 'stock_ml'):
        stock_by_essence[row['essence_id']] += float(row['stock_ml'])

    essences = (
        Essence.objects
        .filter(actif=True, prix_par_ml__gt=0, id__in=list(stock_by_essence.keys()))
        .prefetch_related('tags_associes__tag')
    )

    candidates = []
    for e in essences:
        tags_text = ' '.join(f"{ta.tag.nom} {ta.valeur}" for ta in e.tags_associes.all() if ta.valeur)
        title_str = f"{e.nom} {e.marque}"
        notes_str = f"{e.notes_tete} {e.notes_coeur} {e.notes_fond} {tags_text}"
        desc_str = f"{e.description} {e.description_ia} {e.categorie}"

        tokens = Counter()
        for tok in tokenize(title_str, remove_stopwords=True):
            tokens[tok] += 3.0
        for tok in tokenize(notes_str, remove_stopwords=True):
            tokens[tok] += 2.6
        for tok in tokenize(f"{e.genre_cible} {e.intensite}", remove_stopwords=True):
            tokens[tok] += 2.0
        for tok in tokenize(desc_str, remove_stopwords=True):
            tokens[tok] += 1.2

        candidates.append({
            'obj': e,
            'id': e.id,
            'nom': e.nom,
            'marque': e.marque,
            'prix_par_ml': float(e.prix_par_ml),
            'stock_ml': stock_by_essence.get(e.id, 0.0),
            'genre_cible': e.genre_cible,
            'intensite': e.intensite,
            'notes_resume': ', '.join(x for x in [e.notes_tete, e.notes_coeur, e.notes_fond] if x),
            'title_norm': normalize_text(title_str),
            'inspire_norm': '',
            'notes_norm': normalize_text(notes_str),
            'is_featured': e.categorie == 'super_premium',
            'tokens': tokens,
        })

    with _CATALOG_LOCK:
        _CATALOG_CACHE['essence'] = (sig, candidates)
    return candidates


def _build_accessory_and_diffuser_candidates(budget_max: int = 0) -> tuple[list[dict], list[dict]]:
    from catalogue.models import Accessoire, DiffuseurParfum

    acc_qs = Accessoire.objects.filter(actif=True, stock_quantite__gt=0).prefetch_related('tags_associes__tag')
    diff_qs = DiffuseurParfum.objects.filter(actif=True, stock_quantite__gt=0)

    if budget_max > 0:
        acc_qs = acc_qs.filter(prix_unitaire__lte=budget_max)
        diff_qs = diff_qs.filter(prix_unitaire__lte=budget_max)

    acc_candidates = []
    for a in acc_qs:
        tags_text = ' '.join(f"{ta.tag.nom} {ta.valeur}" for ta in a.tags_associes.all() if ta.valeur)
        type_nom = a.type_accessoire.nom if a.type_accessoire else ''
        title_str = f"{a.nom} {a.marque} {type_nom}"
        desc_str = f"{a.description_courte} {a.description_longue} {a.matiere} {a.couleur} {tags_text}"

        tokens = Counter()
        for tok in tokenize(title_str, remove_stopwords=True):
            tokens[tok] += 3.0
        for tok in tokenize(desc_str, remove_stopwords=True):
            tokens[tok] += 1.5

        acc_candidates.append({
            'obj': a,
            'id': a.id,
            'nom': a.nom,
            'prix': float(a.prix_actuel),
            'genre_cible': None,
            'intensite': None,
            'title_norm': normalize_text(title_str),
            'inspire_norm': '',
            'notes_norm': normalize_text(desc_str),
            'is_featured': bool(a.est_bestseller or a.est_hotseller),
            'tokens': tokens,
        })

    diff_candidates = []
    for d in diff_qs:
        title_str = f"{d.nom} {d.marque} diffuseur ambiance"
        desc_str = f"{d.description} {d.materiau} {d.couleur}"

        tokens = Counter()
        for tok in tokenize(title_str, remove_stopwords=True):
            tokens[tok] += 3.0
        for tok in tokenize(desc_str, remove_stopwords=True):
            tokens[tok] += 1.5

        prix = float(d.prix_promotionnel if d.prix_promotionnel is not None else d.prix_unitaire)
        diff_candidates.append({
            'obj': d,
            'id': d.id,
            'nom': d.nom,
            'prix': prix,
            'genre_cible': None,
            'intensite': None,
            'title_norm': normalize_text(title_str),
            'inspire_norm': '',
            'notes_norm': normalize_text(desc_str),
            'is_featured': bool(d.est_bestseller or d.est_hotseller),
            'tokens': tokens,
        })

    return acc_candidates, diff_candidates


def _select_best_flacon(
    quantite_demandee_ml: int = 0,
    budget_max: int = 0,
    low_budget: bool = False,
    prefer_largest: bool = False,
):
    from catalogue.models import Flacon

    flacons = list(Flacon.objects.filter(actif=True))
    if not flacons:
        return None

    # Préférer les flacons en stock s'il y en a
    in_stock = [f for f in flacons if (f.stock_quantite or 0) > 0]
    pool = in_stock if in_stock else flacons

    if quantite_demandee_ml > 0:
        pool.sort(key=lambda f: (abs(f.contenance_ml - quantite_demandee_ml), f.contenance_ml))
        return pool[0]

    if prefer_largest:
        pool.sort(key=lambda f: (-f.contenance_ml, float(f.prix_unitaire)))
        return pool[0]

    # Petit budget : choisir le flacon le plus accessible (moins cher / plus petite contenance)
    if low_budget or (0 < budget_max < 15000):
        pool.sort(key=lambda f: (float(f.prix_unitaire), f.contenance_ml))
        return pool[0]

    # Sinon privilégier la contenance la plus proche de 50 ml.
    pool.sort(key=lambda f: (abs(f.contenance_ml - 50), float(f.prix_unitaire)))
    return pool[0]


def _select_essence_blend(
    candidates: list[dict],
    required_ml: float,
    budget_max: float = 0,
    prefer_expensive: bool = False,
    prefer_cheap: bool = False,
    required_count: int | None = None,
) -> tuple[list[dict], float] | None:
    if not candidates or required_ml <= 0:
        return None

    best_score = candidates[0]['score']
    maximize_price = prefer_expensive or (budget_max > 0 and not prefer_cheap)
    relevance_ratio = 0.65 if maximize_price else 0.20
    relevant = [
        candidate for candidate in candidates
        if best_score <= 0.3 or candidate['score'] >= best_score * relevance_ratio
    ]
    by_relevance = relevant[:8]
    # Les budgets testent les références les plus chères sur tout le catalogue
    # pertinent; limiter la combinaison à 48 éléments quand 3 essences sont
    # demandées évite une explosion du nombre de permutations.
    by_price_limit = 48 if required_count == 3 else 128
    by_price = sorted(
        relevant,
        key=lambda item: (
            -item['prix_par_ml'] if maximize_price else item['prix_par_ml'],
            -item['score'],
        ),
    )[:by_price_limit]
    pool_by_id = {candidate['id']: candidate for candidate in (*by_relevance, *by_price)}
    pool = list(pool_by_id.values())

    best_choice = None
    best_key = None
    ratios_by_size = {
        1: (1.0,),
        2: (0.6, 0.4),
        3: (0.5, 0.3, 0.2),
    }
    for size, ratios in ratios_by_size.items():
        if required_count and size != required_count:
            continue
        for blend in itertools.permutations(pool, size):
            quantities = [round(required_ml * ratio, 2) for ratio in ratios[:-1]]
            quantities.append(round(required_ml - sum(quantities), 2))
            if any(candidate['stock_ml'] < amount for candidate, amount in zip(blend, quantities)):
                continue

            total_cost = sum(
                candidate['prix_par_ml'] * amount
                for candidate, amount in zip(blend, quantities)
            )
            if budget_max > 0 and total_cost > budget_max:
                continue

            average_score = sum(
                candidate['score'] * ratio
                for candidate, ratio in zip(blend, ratios)
            )
            average_price = sum(
                candidate['prix_par_ml'] * ratio
                for candidate, ratio in zip(blend, ratios)
            )
            if prefer_cheap:
                key = (average_price, -average_score, total_cost)
            elif maximize_price:
                key = (-average_price, -average_score, total_cost)
            else:
                key = (-average_score, total_cost, -size)

            if best_key is None or key < best_key:
                best_key = key
                best_choice = (
                    [
                        {
                            'id': candidate['id'],
                            'quantite_ml': amount,
                            'meta': candidate,
                        }
                        for candidate, amount in zip(blend, quantities)
                    ],
                    total_cost,
                )

    return best_choice


def _compose_custom_perfume(
    prompt: str,
    constraints: dict,
    lexicon: dict[str, list[str]],
    lang: str,
    prenom: str = '',
) -> dict:
    """
    Sélectionne le meilleur flacon et un accord de 1 à 3 essences en stock suffisant,
    puis applique la règle des 45 % et le contrôle budgétaire.
    """
    from catalogue.models import Flacon
    from laboratoire.utils_ia import ajuster_composition_45_percent, verifier_budget_reponse

    budget = constraints.get('budget_max_fcfa') or 0
    wanted_ml = constraints.get('quantite_demandee_ml') or 0
    low_budget = bool(constraints.get('low_budget'))
    prefer_largest = bool(constraints.get('prefer_largest_flacon'))
    prefer_expensive = bool(constraints.get('prefer_expensive_essences')) and not low_budget
    prompt_norm = normalize_text(prompt)
    prefer_cheap_essences = any(
        cue in prompt_norm
        for cue in (
            'le moins cher', 'la moins chere', 'le moins couteux', 'la moins couteuse',
            'moins cher possible', 'prix le plus bas', 'les moins chers',
            'pas cher', 'moins cher', 'economique', 'abordable',
            'cheapest', 'least expensive', 'lowest price', 'as cheap as possible', 'affordable',
        )
    )
    required_essences = constraints.get('nombre_essences')

    def choisir_accord(candidates, volume, budget_essences=0):
        # Deux essences donnent une formule plus équilibrée par défaut. Si le
        # client en demande un nombre précis, on respecte ce nombre strictement.
        blend = _select_essence_blend(
            candidates, volume, budget_max=budget_essences,
            prefer_expensive=prefer_expensive, prefer_cheap=prefer_cheap_essences,
            required_count=required_essences or 2,
        )
        if blend is None and required_essences is None:
            blend = _select_essence_blend(
                candidates, volume, budget_max=budget_essences,
                prefer_expensive=prefer_expensive, prefer_cheap=prefer_cheap_essences,
                required_count=1,
            )
        return blend

    flacon = _select_best_flacon(
        quantite_demandee_ml=wanted_ml,
        budget_max=budget,
        low_budget=low_budget,
        prefer_largest=prefer_largest,
    )
    essence_candidates = _build_essence_candidates()
    excluded_essence_ids = {str(item) for item in constraints.get('excluded_essence_ids', [])}
    if excluded_essence_ids:
        essence_candidates = [
            candidate for candidate in essence_candidates
            if str(candidate['id']) not in excluded_essence_ids
        ]
    ranked_essences = _score_catalogue_candidates(prompt, essence_candidates, constraints, lexicon)
    budget_choice = None
    if budget > 0 and ranked_essences:
        available_flacons = list(Flacon.objects.filter(actif=True))
        in_stock_flacons = [f for f in available_flacons if (f.stock_quantite or 0) > 0]
        if in_stock_flacons:
            available_flacons = in_stock_flacons
        if (prefer_largest or low_budget) and not wanted_ml:
            available_flacons.sort(key=lambda f: (-f.contenance_ml, float(f.prix_unitaire)))
        elif wanted_ml:
            available_flacons.sort(
                key=lambda f: (abs(f.contenance_ml - wanted_ml), f.contenance_ml)
            )
        else:
            available_flacons.sort(
                key=lambda f: (abs(f.contenance_ml - 50), float(f.prix_unitaire))
            )

        for candidate_flacon in available_flacons:
            required_ml = round(float(candidate_flacon.contenance_ml) * 0.45, 2)
            essence_budget = budget - float(candidate_flacon.prix_unitaire)
            if essence_budget <= 0:
                continue
            blend_choice = choisir_accord(ranked_essences, required_ml, essence_budget)
            if blend_choice:
                budget_choice = (candidate_flacon, blend_choice[0], required_ml)
                break

    if budget_choice:
        flacon, chosen, required_ml = budget_choice
    else:
        chosen = []
        if ranked_essences and budget <= 0:
            available_flacons = list(Flacon.objects.filter(actif=True))
            in_stock_flacons = [f for f in available_flacons if (f.stock_quantite or 0) > 0]
            if in_stock_flacons:
                available_flacons = in_stock_flacons
            if wanted_ml:
                available_flacons.sort(
                    key=lambda f: (abs(f.contenance_ml - wanted_ml), f.contenance_ml)
                )
            elif prefer_largest:
                available_flacons.sort(
                    key=lambda f: (-f.contenance_ml, float(f.prix_unitaire))
                )
            elif low_budget:
                available_flacons.sort(
                    key=lambda f: (float(f.prix_unitaire), f.contenance_ml)
                )
            else:
                available_flacons.sort(
                    key=lambda f: (abs(f.contenance_ml - 50), float(f.prix_unitaire))
                )

            for candidate_flacon in available_flacons:
                required_ml = round(float(candidate_flacon.contenance_ml) * 0.45, 2)
                blend_choice = choisir_accord(ranked_essences, required_ml)
                if blend_choice:
                    flacon = candidate_flacon
                    chosen = blend_choice[0]
                    break

            if not chosen:
                flacon = None

    if required_essences and (not flacon or not chosen or len(chosen) != required_essences):
        message = (
            f"Je peux composer avec {required_essences} essences, mais je n’ai pas trouvé d’accord correspondant avec les stocks et le budget disponibles. Veux-tu que je cherche avec un autre nombre d’essences ou un autre budget ?"
            if lang == 'fr'
            else f"I can blend {required_essences} essences, but I could not find a suitable combination within current stock and budget. Would you like me to try another number of essences or a different budget?"
        )
        return {
            'message': message, 'quantite_demandee_ml': wanted_ml, 'budget_max_fcfa': budget,
            'flacon_id': 0, 'essences_pre_faites': [], 'ingredients_sur_mesure': [],
            'parfums_existants_recommandes': [], 'accessoires': [], 'diffuseurs': [],
        }

    if not flacon or not ranked_essences:
        if constraints.get('avoid_category_fallback'):
            msg = (
                "J’ai vérifié les autres essences en stock, mais je ne peux pas composer une nouvelle formule avec les critères conservés. Veux-tu que j’élargisse la recherche ?"
                if lang == 'fr'
                else "I checked the other essences in stock, but cannot make a new blend while keeping these preferences. Would you like me to broaden the search?"
            )
            return {
                'message': msg, 'quantite_demandee_ml': wanted_ml, 'budget_max_fcfa': budget,
                'flacon_id': 0, 'essences_pre_faites': [], 'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [], 'accessoires': [], 'diffuseurs': [],
            }
        # Repli intelligent sur les parfums prêts à l'emploi en stock
        parfum_candidates = _build_parfum_candidates(budget_max=budget)
        ranked_parfums = _score_catalogue_candidates(prompt, parfum_candidates, constraints, lexicon)[:3]
        if ranked_parfums:
            noms = ', '.join(p['nom'] for p in ranked_parfums)
            msg = (
                f"{prenom + ', nous' if prenom else 'Nous'} n'avons pas les éléments pour une création sur-mesure en ce moment, mais je vous recommande ces parfums prêts à l'emploi : {noms}."
                if lang == 'fr'
                else f"{prenom + ', we' if prenom else 'We'} cannot build a custom bottle right now, so I recommend these ready-to-wear perfumes: {noms}."
            )
            return {
                'message': msg,
                'quantite_demandee_ml': wanted_ml,
                'budget_max_fcfa': budget,
                'flacon_id': 0,
                'essences_pre_faites': [],
                'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [p['id'] for p in ranked_parfums],
                'accessoires': [],
                'diffuseurs': [],
            }
        msg = (
            "Nous n'avons actuellement pas de flacon ou d'essence disponible en stock pour cette création sur-mesure."
            if lang == 'fr'
            else "We currently do not have an available bottle or essence in stock for this custom creation."
        )
        return {
            'message': msg,
            'quantite_demandee_ml': 0,
            'budget_max_fcfa': budget,
            'flacon_id': 0,
            'essences_pre_faites': [],
            'ingredients_sur_mesure': [],
            'parfums_existants_recommandes': [],
            'accessoires': [],
            'diffuseurs': [],
        }

    volume_45 = round(float(flacon.contenance_ml) * 0.45, 2)

    # Choisir 1 à 3 essences pertinentes & compatibles (score positif et stock suffisant)
    essences_suffisantes = [e for e in ranked_essences if e['stock_ml'] >= volume_45 * 0.25]
    if not essences_suffisantes:
        essences_suffisantes = ranked_essences

    top_score = essences_suffisantes[0]['score']
    compatibles = [essences_suffisantes[0]]
    for cand in essences_suffisantes[1:]:
        if cand['score'] > 0.05 and (top_score <= 0.3 or cand['score'] >= top_score * 0.20):
            compatibles.append(cand)
        if len(compatibles) >= 3:
            break

    if not chosen and len(compatibles) >= 3 and compatibles[0]['stock_ml'] >= volume_45 * 0.50:
        weights_ratio = [0.50, 0.30, 0.20]
        candidate_slice = compatibles[:3]
        if all(c['stock_ml'] >= volume_45 * r for c, r in zip(candidate_slice, weights_ratio)):
            chosen = [
                {'id': c['id'], 'quantite_ml': round(volume_45 * r, 2), 'meta': c}
                for c, r in zip(candidate_slice, weights_ratio)
            ]

    if not chosen and len(compatibles) >= 2:
        weights_ratio = [0.60, 0.40]
        candidate_slice = compatibles[:2]
        if all(c['stock_ml'] >= volume_45 * r for c, r in zip(candidate_slice, weights_ratio)):
            chosen = [
                {'id': c['id'], 'quantite_ml': round(volume_45 * r, 2), 'meta': c}
                for c, r in zip(candidate_slice, weights_ratio)
            ]

    if not chosen:
        top = max(essences_suffisantes, key=lambda x: (x['stock_ml'] >= volume_45, x['score']))
        chosen = [{'id': top['id'], 'quantite_ml': volume_45, 'meta': top}]

    essences_payload = [{'id': c['id'], 'quantite_ml': c['quantite_ml']} for c in chosen]
    noms_essences = ' et '.join(c['meta']['nom'] for c in chosen) if len(chosen) == 2 else (
        f"{chosen[0]['meta']['nom']}, {chosen[1]['meta']['nom']} et {chosen[2]['meta']['nom']}"
        if len(chosen) == 3
        else chosen[0]['meta']['nom']
    )

    prefix = f"{prenom}, " if prenom else ""
    if lang == 'fr':
        message = (
            f"{prefix}je vous ai composé une création sur-mesure en flacon de {flacon.contenance_ml} ml "
            f"alliant {noms_essences} pour correspondre exactement à votre envie."
        )
        if wanted_ml and flacon.contenance_ml != wanted_ml:
            message += (
                f" Le format demandé de {wanted_ml} ml n’est pas disponible parmi les flacons actifs; "
                f"j’ai retenu le format actif le plus proche, {flacon.contenance_ml} ml."
            )
        # Capitaliser proprement si pas de prénom
        if not prenom:
            message = message[0].upper() + message[1:]
    else:
        noms_en = ' and '.join(c['meta']['nom'] for c in chosen) if len(chosen) == 2 else (
            f"{chosen[0]['meta']['nom']}, {chosen[1]['meta']['nom']} and {chosen[2]['meta']['nom']}"
            if len(chosen) == 3
            else chosen[0]['meta']['nom']
        )
        message = (
            f"{prefix}I have crafted a bespoke {flacon.contenance_ml} ml fragrance blending {noms_en} "
            f"to match your preferences."
        )
        if wanted_ml and flacon.contenance_ml != wanted_ml:
            message += (
                f" The requested {wanted_ml} ml size is not available among active bottles; "
                f"I selected the closest active size, {flacon.contenance_ml} ml."
            )
        if not prenom:
            message = message[0].upper() + message[1:]

    raw_response = {
        'message': message,
        'quantite_demandee_ml': wanted_ml or flacon.contenance_ml,
        'budget_max_fcfa': budget,
        'flacon_id': flacon.id,
        'essences_pre_faites': essences_payload,
        'ingredients_sur_mesure': [],
        'parfums_existants_recommandes': [],
        'accessoires': [],
        'diffuseurs': [],
    }

    raw_response = ajuster_composition_45_percent(raw_response)
    raw_response = verifier_budget_reponse(raw_response, prompt)

    # Si le budget était trop petit même pour le plus petit flacon, regarder s'il existe un parfum prêt à l'emploi dans ce budget
    if raw_response.get('flacon_id') == 0 and budget > 0:
        parfums_budget = _score_catalogue_candidates(
            prompt, _build_parfum_candidates(budget_max=budget), constraints, lexicon
        )[:3]
        if parfums_budget:
            noms_p = ', '.join(p['nom'] for p in parfums_budget)
            raw_response['parfums_existants_recommandes'] = [p['id'] for p in parfums_budget]
            raw_response['message'] = (
                f"{prefix}le sur-mesure dépasse votre budget de {budget} FCFA, mais je vous recommande ces parfums prêts à l'emploi adaptés : {noms_p}."
                if lang == 'fr'
                else f"{prefix}a custom creation exceeds your {budget} FCFA budget, so I recommend these ready-to-wear perfumes instead: {noms_p}."
            )
            if not prenom:
                raw_response['message'] = raw_response['message'][0].upper() + raw_response['message'][1:]

    return raw_response


def _match_faq(prompt: str, faq_list: list[dict], lang: str) -> str | None:
    norm = normalize_text(prompt)
    q_tokens = set(tokenize(prompt, remove_stopwords=True))
    best_score = 0.0
    best_faq = None

    for faq in faq_list:
        for pat in faq.get('patterns', []):
            pat_norm = normalize_text(pat)
            if pat_norm and pat_norm in norm:
                return faq['answer_en'] if lang == 'en' else faq['answer_fr']
            pat_tokens = set(tokenize(pat, remove_stopwords=True))
            if pat_tokens and q_tokens:
                overlap = len(pat_tokens & q_tokens) / max(1, len(pat_tokens))
                if overlap > best_score:
                    best_score = overlap
                    best_faq = faq

    if best_faq and best_score >= 0.65:
        return best_faq['answer_en'] if lang == 'en' else best_faq['answer_fr']
    return None


def _build_empty_response(message: str, quantite_demandee_ml: int = 0, budget_max_fcfa: int = 0) -> dict:
    return {
        'message': message,
        'quantite_demandee_ml': quantite_demandee_ml,
        'budget_max_fcfa': budget_max_fcfa,
        'flacon_id': 0,
        'essences_pre_faites': [],
        'ingredients_sur_mesure': [],
        'parfums_existants_recommandes': [],
        'accessoires': [],
        'diffuseurs': [],
    }


def _generer_reponse_discussion(prompt: str, lang: str, prenom: str = '') -> str:
    """Génère une réponse conversationnelle naturelle sans forcer de vente."""
    norm = normalize_text(prompt)
    appel = f" {prenom}" if prenom else ""

    if any(k in norm for k in ('qui es tu', 'comment tu t appelles', 'tu es un robot', 'who are you', 'what is your name', 'are you an ai', 'human')):
        return (
            f"Je suis Numba AI{appel}, votre conseillère virtuelle chez Accessoires Exclusifs. Je suis toujours ravie de discuter avec vous ou de vous guider dans l'univers des parfums quand vous le souhaitez !"
            if lang == 'fr'
            else f"I am Numba AI{appel}, your virtual advisor at Accessoires Exclusifs. I am always happy to chat with you or guide you through our fragrances whenever you like!"
        )

    if _is_social_wellbeing_question(norm):
        return (
            f"Ça va très bien, merci de demander{appel} ! Et toi, comment ça va ?"
            if lang == 'fr'
            else f"I am doing well, thank you for asking{appel}! How are you?"
        )

    if any(cue in norm for cue in ('tu es la', 't es la', 'vous etes la', 'are you there', 'are you around')):
        return (
            f"Oui, je suis là{appel} ! Tu veux discuter de quoi ?"
            if lang == 'fr'
            else f"Yes, I am here{appel}! What would you like to talk about?"
        )

    if any(cue in norm for cue in ('discuter', 'parler', 'chat', 'talk')):
        return (
            f"Avec plaisir{appel}, je suis là pour discuter avec toi ! "
            "Tu veux parler de quoi ?"
            if lang == 'fr'
            else f"With pleasure{appel}, I am here to chat! What would you like to talk about?"
        )

    if any(k in norm for k in ('fatigue', 'ennuie', 'chaud', 'triste', 'tired', 'bored')):
        return (
            f"Cette remarque sort de mon domaine{appel} : je peux vous aider pour les parfums, les essences, les diffuseurs et les accessoires de la boutique."
            if lang == 'fr'
            else f"That is outside my area{appel}. I can help with the store's perfumes, essences, diffusers, and accessories."
        )

    if any(k in norm for k in ('faim', 'hungry', 'soif', 'thirsty')):
        return (
            f"C’est hors de mon contexte{appel} : je peux vous aider pour les parfums, les essences, les diffuseurs et les accessoires de la boutique."
            if lang == 'fr'
            else f"That is outside my area{appel}. I can help with the store's perfumes, essences, diffusers, and accessories."
        )

    if any(k in norm for k in ('gentille', 'intelligente', 'super', 'nice', 'smart')):
        return (
            f"Merci beaucoup pour ce gentil compliment{appel}, cela me fait vraiment plaisir ! Je reste à votre écoute dès que vous avez besoin."
            if lang == 'fr'
            else f"Thank you so much for the kind words{appel}, that really makes me happy! I am always here whenever you need me."
        )

    return (
        f"Je ne suis pas sûr d'avoir compris{appel}. Tu peux reformuler ou me dire ce que tu aimerais savoir ?"
        if lang == 'fr'
        else f"I am not sure I understood{appel}. Could you rephrase or tell me what you would like to know?"
    )


def _is_social_wellbeing_question(norm: str) -> bool:
    return bool(re.search(
        r'\b(?:'
        r'comment\s+(?:tu\s+)?vas(?:\s+tu)?'
        r'|(?:est\s+ce\s+que|esce\s+que|esce)\s+tu\s+vas?'
        r'|tu\s+vas\s+bien'
        r'|vas\s+tu\s+bien'
        r'|ca\s+va(?:\s+bien)?'
        r'|comment\s+se\s+passe\s+ta\s+journee'
        r'|how\s+are\s+you(?:\s+doing)?'
        r'|how\s+is\s+your\s+day(?:\s+going)?'
        r'|how\s+is\s+it\s+going'
        r')\b',
        norm,
    ))


def _is_social_wellbeing_answer(prompt: str, history: list[dict] | None) -> bool:
    """Évite de traiter une réponse à « comment vas-tu ? » comme une nouvelle question."""
    norm = normalize_text(prompt)
    answer_start = re.match(
        r'^(?:ca va(?: bien)?|tres bien|bien merci|je vais bien)(?:\s|$)',
        norm,
    )
    if not answer_start:
        return False
    remainder = norm[answer_start.end():].strip()
    answer_only = len(norm.split()) <= 7
    followup_question = any(cue in remainder for cue in (
        'et toi', 'et vous', 'tu fais quoi', 'que fais tu', 'tu fait quoi',
        'comment vas tu', 'comment va ta journee', 'what are you doing',
        'what do you do', 'how about you', 'how is your day',
    ))
    if remainder and not answer_only and not followup_question:
        return False

    last_assistant = next(
        (normalize_text(item.get('content', '')) for item in reversed(history or []) if item.get('role') == 'assistant'),
        '',
    )
    return any(cue in last_assistant for cue in ('et toi comment ca va', 'et vous comment allez vous', 'how are you'))


def _clean_comparison_fragment(fragment: str) -> str:
    norm = normalize_text(fragment)
    filler = {
        'l', 'la', 'le', 'les', 'un', 'une', 'des', 'de', 'du', 'd', 'ces', 'deux', 'two', 'these',
        'essence', 'essences', 'parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'fragrances',
        'lequel', 'laquelle', 'quel', 'quelle', 'est', 'meilleur', 'meilleure', 'mieux', 'choisir',
        'tient', 'plus', 'longtemps', 'sil', 'te', 'plait', 'vous', 'please', 'which', 'one', 'is',
        'better', 'between', 'lasts', 'longer', 'pour', 'moi', 'for', 'me',
    }
    words = [w for w in norm.split() if w not in filler]
    return ' '.join(words).strip()


def _extract_comparison_targets(prompt: str) -> tuple[str, str]:
    norm = normalize_text(prompt)
    patterns = (
        r'\bentre\s+(.+?)\s+(?:et|and)\s+(.+)$',
        r'\bbetween\s+(.+?)\s+(?:and|et)\s+(.+)$',
        r'\bcompar\w*\s+(?:entre\s+)?(.+?)\s+(?:et|avec|and|to|with)\s+(.+)$',
        r'^(.+?)\s+(?:vs|versus)\s+(.+)$',
    )
    for pat in patterns:
        m = re.search(pat, norm)
        if m:
            part_a = _clean_comparison_fragment(m.group(1))
            part_b = _clean_comparison_fragment(m.group(2))
            return part_a, part_b
    return '', ''


def _format_notes_label(obj, lang: str) -> str:
    notes = [n.strip() for n in (getattr(obj, 'notes_tete', ''), getattr(obj, 'notes_coeur', ''), getattr(obj, 'notes_fond', '')) if n and n.strip()]
    if notes:
        return ', '.join(notes)
    desc = (getattr(obj, 'description_ia', '') or getattr(obj, 'description_courte', '') or getattr(obj, 'description', '') or '').strip()
    if desc:
        return desc[:90]
    return 'notes équilibrées' if lang == 'fr' else 'balanced notes'


def _comparer_produits(prompt: str, lexicon: dict, lang: str, prenom: str = '') -> dict:
    """Compare objectivement 2 essences ou 2 parfums réels du catalogue sans forcer une vente."""
    part_a, part_b = _extract_comparison_targets(prompt)
    if not part_a or not part_b:
        msg = (
            f"{prenom + ', dites-moi' if prenom else 'Dites-moi'} simplement les noms des deux essences ou parfums que vous souhaitez comparer et je vous détaillerai leurs notes, leur intensité et leur prix."
            if lang == 'fr'
            else f"{prenom + ', simply' if prenom else 'Simply'} tell me the names of the two essences or perfumes you would like to compare and I will detail their notes, intensity, and prices."
        )
        return _build_empty_response(msg)

    norm = normalize_text(prompt)
    words = set(norm.split())
    mentions_essence = bool(words & {'essence', 'essences'})
    mentions_parfum = bool(words & {'parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'fragrances'})

    def _pick_pair(candidates: list[dict]) -> tuple[dict | None, dict | None, float]:
        if len(candidates) < 2:
            return None, None, -1.0
        scored_a = _score_catalogue_candidates(part_a, candidates, {}, lexicon)
        if not scored_a or scored_a[0]['score'] <= 0.15:
            return None, None, -1.0
        item_a = scored_a[0]
        remaining = [c for c in candidates if c['id'] != item_a['id']]
        scored_b = _score_catalogue_candidates(part_b, remaining, {}, lexicon)
        if not scored_b or scored_b[0]['score'] <= 0.15:
            return None, None, -1.0
        item_b = scored_b[0]
        return item_a, item_b, item_a['score'] + item_b['score']

    essences = _build_essence_candidates()
    parfums = _build_parfum_candidates(budget_max=0)

    ea, eb, e_score = _pick_pair(essences)
    pa, pb, p_score = _pick_pair(parfums)

    use_essence = False
    use_parfum = False
    if mentions_essence and ea and eb:
        use_essence = True
    elif mentions_parfum and not mentions_essence and pa and pb:
        use_parfum = True
    elif ea and eb and (not pa or e_score >= p_score):
        use_essence = True
    elif pa and pb:
        use_parfum = True

    if not use_essence and not use_parfum:
        msg = (
            f"{prenom + ', je' if prenom else 'Je'} n'ai pas retrouvé ces deux références exactes en stock pour les comparer. Pouvez-vous préciser leurs noms exacts ?"
            if lang == 'fr'
            else f"{prenom + ', I' if prenom else 'I'} could not find both exact items in stock to compare them. Could you please specify their exact names?"
        )
        return _build_empty_response(msg)

    prefix = f"{prenom}, " if prenom else ""
    if use_essence:
        obj_a, obj_b = ea['obj'], eb['obj']
        notes_a = _format_notes_label(obj_a, lang)
        notes_b = _format_notes_label(obj_b, lang)
        int_a = obj_a.intensite or 'moyenne'
        int_b = obj_b.intensite or 'moyenne'
        prix_a = int(round(float(obj_a.prix_par_ml)))
        prix_b = int(round(float(obj_b.prix_par_ml)))
        if lang == 'fr':
            msg = (
                f"{prefix}voici la différence entre ces deux essences : "
                f"{obj_a.nom} ({obj_a.get_categorie_display()}, {prix_a} FCFA/ml, intensité {int_a}, {obj_a.genre_cible}) révèle des notes de {notes_a}, "
                f"tandis que {obj_b.nom} ({obj_b.get_categorie_display()}, {prix_b} FCFA/ml, intensité {int_b}, {obj_b.genre_cible}) offre {notes_b}. "
                f"Vous pouvez choisir l'une selon votre style ou me demander de les marier dans une création sur-mesure."
            )
            if not prenom:
                msg = msg[0].upper() + msg[1:]
        else:
            msg = (
                f"{prefix}here is the comparison between those two essences: "
                f"{obj_a.nom} ({prix_a} FCFA/ml, {int_a} intensity, {obj_a.genre_cible}) highlights {notes_a}, "
                f"whereas {obj_b.nom} ({prix_b} FCFA/ml, {int_b} intensity, {obj_b.genre_cible}) features {notes_b}. "
                f"You can pick your favorite or ask me to blend both into a bespoke fragrance."
            )
            if not prenom:
                msg = msg[0].upper() + msg[1:]
        return _build_empty_response(msg)

    obj_a, obj_b = pa['obj'], pb['obj']
    notes_a = _format_notes_label(obj_a, lang)
    notes_b = _format_notes_label(obj_b, lang)
    int_a = obj_a.intensite or 'moyenne'
    int_b = obj_b.intensite or 'moyenne'
    prix_a = int(round(float(obj_a.prix_actuel)))
    prix_b = int(round(float(obj_b.prix_actuel)))
    if lang == 'fr':
        msg = (
            f"{prefix}comparatif entre ces deux parfums : "
            f"{obj_a.nom} ({obj_a.contenance_ml} ml, {prix_a} FCFA, intensité {int_a}, {obj_a.genre_cible}) mise sur {notes_a}, "
            f"alors que {obj_b.nom} ({obj_b.contenance_ml} ml, {prix_b} FCFA, intensité {int_b}, {obj_b.genre_cible}) propose {notes_b}."
        )
        if not prenom:
            msg = msg[0].upper() + msg[1:]
    else:
        msg = (
            f"{prefix}comparison between those two perfumes: "
            f"{obj_a.nom} ({obj_a.contenance_ml} ml, {prix_a} FCFA, {int_a} intensity, {obj_a.genre_cible}) features {notes_a}, "
            f"while {obj_b.nom} ({obj_b.contenance_ml} ml, {prix_b} FCFA, {int_b} intensity, {obj_b.genre_cible}) offers {notes_b}."
        )
        if not prenom:
            msg = msg[0].upper() + msg[1:]
    return _build_empty_response(msg)


def _clean_review_target(prompt: str) -> str:
    norm = normalize_text(prompt)
    filler = {
        'quel', 'quelle', 'est', 'ton', 'votre', 'avis', 'sur', 'que', 'penses', 'pensez', 'tu',
        'vous', 'de', 'du', 'des', 'd', 'l', 'la', 'le', 'les', 'ce', 'cet', 'cette', 'un', 'une',
        'parle', 'parler', 'moi', 'decris', 'decrire', 'vaut', 'coup', 'bien', 'tient', 'il', 'elle',
        'recommandes', 'recommander', 'adapte', 'essence', 'essences', 'parfum', 'parfums',
        'diffuseur', 'diffuseurs', 'accessoire', 'accessoires', 'perfume', 'perfumes', 'fragrance',
        'prix', 'cout', 'combien', 'stock', 'disponible', 'disponibles', 'disponibilite',
        'format', 'contenance', 'reference', 'ref', 'est', 'sont', 'avez', 'as',
        'cherche', 'chercher', 'veux', 'veut', 'cherche', 'have', 'looking', 'want',
        'composition', 'compose', 'contient',
        'what', 'do', 'you', 'think', 'of', 'about', 'your', 'opinion', 'review', 'on', 'tell', 'me',
        'is', 'it', 'good', 'does', 'last', 'long', 'how', 'would', 'recommend', 'this', 'the',
    }
    words = [w for w in norm.split() if w not in filler]
    return ' '.join(words).strip()


def _latest_custom_formula(
    history: list[dict] | None,
    saved_proposals: list[dict] | None = None,
) -> tuple[dict, dict] | None:
    for message in reversed([*(history or []), *(saved_proposals or [])]):
        if message.get('role') != 'assistant':
            continue
        kind, metadata = _extract_saved_proposal_from_assistant_msg(message)
        if kind == 'custom' and metadata:
            saved = metadata.get('_lia_saved_proposal')
            return message, {**(saved if isinstance(saved, dict) else {}), **metadata}
    return None


def _is_composition_rationale_question(prompt: str) -> bool:
    if _is_why_single_essence_question(prompt):
        return False
    norm = normalize_text(prompt)
    asks_why = any(cue in norm for cue in (
        'pourquoi', 'motif', 'motive', 'motiver', 'raison', 'raisons',
        'quest ce qui ta motive', 'quest ce qui t a motive',
        'quest ce qui ta pousse', 'quest ce qui t a pousse',
        'quest ce qui ta fait', 'quest ce qui t a fait',
        'what made you choose', 'why did you choose', 'why choose',
        'what led you to', 'what was the reason', 'why did you recommend',
    ))
    refers_to_proposal = any(cue in norm for cue in (
        'propose', 'proposer', 'proposition', 'choisi', 'selectionne',
        'recommande', 'recommandation', 'essence', 'composition', 'formule',
        'melange', 'ce parfum', 'cette creation', 'cette formule', 'ce melange',
        'ca', 'cela', 'that', 'this', 'ces parfums',
    ))
    return asks_why and refers_to_proposal


def _is_why_single_essence_question(prompt: str) -> bool:
    norm = normalize_text(prompt)
    return (
        'essence' in norm
        and any(cue in norm for cue in ('pourquoi', 'why'))
        and any(cue in norm for cue in (
            'seule', 'seul', 'unique', 'une essence', 'qu une',
            'only one', 'single',
        ))
    )


def _answer_composition_rationale(
    prompt: str,
    history: list[dict] | None,
    lang: str,
    prenom: str = '',
    saved_proposals: list[dict] | None = None,
) -> dict | None:
    if not _is_composition_rationale_question(prompt):
        return None
    latest = _latest_custom_formula(history, saved_proposals)
    if not latest:
        return _build_empty_response(
            "Je ne retrouve pas la composition concernée dans ce fil. Peux-tu me rappeler les essences proposées ?"
            if lang == 'fr'
            else "I cannot find the formula in this conversation. Could you remind me which essences I suggested?"
        )

    message, metadata = latest
    essence_lines = metadata.get('essences_pre_faites') or []
    essence_ids = [
        item.get('id') if isinstance(item, dict) else item
        for item in essence_lines
    ]
    essence_ids = [item for item in essence_ids if item]
    if not essence_ids:
        return _build_empty_response(
            "Je ne retrouve pas le détail des essences de cette formule."
            if lang == 'fr'
            else "I cannot retrieve the essence details for that formula."
        )

    from catalogue.models import Essence

    essences_by_id = {
        str(item.id): item
        for item in Essence.objects.filter(id__in=essence_ids, actif=True)
    }
    original_prompt = metadata.get('_lia_request_prompt')
    if not original_prompt:
        proposal_index = next(
            (index for index in range(len(history or []) - 1, -1, -1)
             if (history or [])[index].get('role') == 'assistant'
             and (history or [])[index].get('content') == message.get('content')),
            len(history or []),
        )
        original_prompt = next(
            (item.get('content') for item in reversed((history or [])[:proposal_index])
             if item.get('role') == 'user'),
            '',
        )
    names_and_notes = []
    for essence_id in essence_ids:
        essence = essences_by_id.get(str(essence_id))
        if not essence:
            continue
        notes = ', '.join(
            note.strip()
            for note in (essence.notes_tete, essence.notes_coeur, essence.notes_fond)
            if note and note.strip()
        )
        names_and_notes.append(
            f"{essence.nom}{': ' + notes if notes else ''}"
        )

    names_text = '; '.join(names_and_notes) or ', '.join(
        str(item.get('nom') or item.get('name'))
        for item in essence_lines if isinstance(item, dict)
        if item.get('nom') or item.get('name')
    )
    request_constraints = extraire_contraintes(original_prompt or '')
    wanted_profile_terms = [
        str(request_constraints[key])
        for key in ('genre', 'intensite')
        if request_constraints.get(key)
    ]
    if any(cue in normalize_text(original_prompt or '') for cue in ('boise', 'frais', 'floral', 'sucre')):
        wanted_profile_terms = [
            cue for cue in ('boisé', 'frais', 'floral', 'sucré')
            if normalize_text(cue) in normalize_text(original_prompt or '')
        ]
    wanted_profile = (
        ' et '.join(wanted_profile_terms)
        if len(wanted_profile_terms) == 2
        else ', '.join(wanted_profile_terms)
    )
    prefix = f"{prenom}, " if prenom else ''
    if lang == 'fr':
        profile_text = (
            f"un profil {wanted_profile}"
            if wanted_profile
            else f"tes critères ({original_prompt})" if original_prompt
            else "ta demande"
        )
        answer = (
            f"{prefix}je les ai retenues pour essayer de répondre à {profile_text}. "
            f"Les fiches du catalogue indiquent : {names_text}. "
            "C’est la logique de sélection, pas une garantie du résultat olfactif une fois mélangé."
        )
    else:
        answer = (
            f"{prefix}I selected them to try to match your request"
            f"{' for the ' + wanted_profile + ' profile' if wanted_profile else ''}. "
            f"The catalog records list: {names_text}. "
            "That explains the selection; it does not guarantee the final scent after blending."
        )
    if not prenom:
        answer = answer[0].upper() + answer[1:]
    return _build_empty_response(answer)


def _references_previous_perfume(prompt: str) -> bool:
    norm = normalize_text(prompt)
    return any(cue in norm for cue in (
        'premier parfum', 'premiere parfum', 'le premier', 'la premiere',
        'first perfume', 'the first', 'celui la', 'celui ci', 'ce parfum',
        'il tient', 'elle tient', 'tenir longtemps', 'tient longtemps',
        'tenue', 'je le trouve', 'je trouve que tu le presentes',
        'je trouve que tu le decris', 'il est plutot',
        'elle est plutot', 'rather fresh', 'more fresh', 'last long',
        'long lasting',
    ))


def _contextual_perfume_from_history(
    prompt: str,
    history: list[dict] | None,
    saved_proposals: list[dict] | None = None,
):
    if not _references_previous_perfume(prompt):
        return None
    norm = normalize_text(prompt)

    for message in reversed([*(history or []), *(saved_proposals or [])]):
        if message.get('role') != 'assistant':
            continue
        metadata = message.get('metadata') or {}
        saved = metadata.get('_lia_saved_proposal')
        if isinstance(saved, dict):
            proposal = {**saved, **metadata}
        else:
            proposal = metadata
        ids = proposal.get('parfums_existants_recommandes') or []
        snapshot = proposal.get('snapshot') or {}
        snapshot_items = snapshot.get('parfums_existants') or []
        if not ids and snapshot_items:
            ids = [item.get('id') for item in snapshot_items if isinstance(item, dict)]
        if not ids:
            continue

        first_requested = any(cue in norm for cue in (
            'premier parfum', 'premiere parfum', 'le premier', 'la premiere',
            'first perfume', 'the first',
        ))
        product_id = ids[0] if first_requested and ids else None
        if not product_id:
            last_assistant_text = normalize_text(next(
                (
                    item.get('content') or ''
                    for item in reversed(history or [])
                    if item.get('role') == 'assistant'
                ),
                '',
            ))
            matched_ids = [
                item.get('id')
                for item in snapshot_items
                if isinstance(item, dict)
                and item.get('id')
                and normalize_text(item.get('nom') or item.get('name') or '')
                and normalize_text(item.get('nom') or item.get('name') or '') in last_assistant_text
            ]
            if len(set(matched_ids)) == 1:
                product_id = matched_ids[0]
        if not product_id:
            product_id = ids[-1] if ids else None
        if isinstance(product_id, dict):
            product_id = product_id.get('id')
        if not product_id:
            continue
        from catalogue.models import Parfum
        return Parfum.objects.filter(id=product_id, actif=True).first()
    return None


def _is_custom_formula_intensity_question(prompt: str) -> bool:
    norm = normalize_text(prompt)
    return any(cue in norm for cue in (
        'sentir trop fort', 'sentir trop intense', 'trop fort ensemble',
        'trop forte ensemble', 'risque de sentir fort', 'pas trop fort',
        'trop puissant', 'too strong', 'too intense', 'overpower',
    ))


def _donner_avis_produit(
    prompt: str,
    lexicon: dict,
    lang: str,
    prenom: str = '',
    history: list[dict] | None = None,
    saved_proposals: list[dict] | None = None,
) -> dict:
    """Donne un avis argumenté sur un produit précis (Essence, Parfum, Accessoire, Diffuseur)."""
    target_query = _clean_review_target(prompt)
    contextual_perfume = _contextual_perfume_from_history(
        prompt, history, saved_proposals
    )
    if not target_query:
        msg = (
            f"{prenom + ', dites-moi' if prenom else 'Dites-moi'} le nom de l'essence, du parfum, du diffuseur ou de l'accessoire sur lequel vous souhaitez mon avis !"
            if lang == 'fr'
            else f"{prenom + ', tell me' if prenom else 'Tell me'} the name of the essence, perfume, diffuser, or accessory you would like my opinion on!"
        )
        return _build_empty_response(msg)

    norm = normalize_text(prompt)
    words = set(norm.split())
    asks_stock = bool(words & {'stock', 'disponible', 'disponibles', 'disponibilite', 'dispo', 'availability', 'available'})
    mentions_essence = bool(words & {'essence', 'essences'})
    mentions_parfum = bool(words & {'parfum', 'parfums', 'perfume', 'perfumes', 'fragrance'})
    mentions_diff = bool(words & {'diffuseur', 'diffuseurs', 'diffuser'})
    mentions_acc = bool(words & {'accessoire', 'accessoires', 'accessory', 'accessories'})

    pools = []
    if mentions_essence:
        pools.append(('essence', _build_essence_candidates()))
    if mentions_parfum:
        pools.append(('parfum', _build_parfum_candidates(budget_max=0)))
    if mentions_diff or mentions_acc:
        acc_c, diff_c = _build_accessory_and_diffuser_candidates(budget_max=0)
        if mentions_diff:
            pools.append(('diffuseur', diff_c))
        if mentions_acc:
            pools.append(('accessoire', acc_c))

    if not pools:
        acc_c, diff_c = _build_accessory_and_diffuser_candidates(budget_max=0)
        pools = [
            ('essence', _build_essence_candidates()),
            ('parfum', _build_parfum_candidates(budget_max=0)),
            ('diffuseur', diff_c),
            ('accessoire', acc_c),
        ]

    best_kind, best_item = None, None
    if contextual_perfume:
        best_kind = 'parfum'
        best_item = {'obj': contextual_perfume}
    for kind, candidates in pools:
        if best_item:
            break
        if not candidates:
            continue
        scored = _score_catalogue_candidates(target_query, candidates, {}, lexicon)
        if scored and scored[0]['score'] > 0.25:
            if best_item is None or scored[0]['score'] > best_item['score']:
                best_kind, best_item = kind, scored[0]

    if not best_item:
        msg = (
            f"{prenom + ', je' if prenom else 'Je'} ne retrouve pas cette référence parmi les produits actifs disponibles en stock. Pouvez-vous vérifier son nom ou son orthographe ?"
            if lang == 'fr'
            else f"{prenom + ', I' if prenom else 'I'} could not find this reference among active products currently in stock. Could you double-check its name or spelling?"
        )
        return _build_empty_response(msg)

    obj = best_item['obj']
    prefix = f"{prenom}, " if prenom else ""

    if best_kind == 'essence':
        notes = _format_notes_label(obj, lang)
        intensite = obj.intensite or ('équilibrée' if lang == 'fr' else 'balanced')
        prix = int(round(float(obj.prix_par_ml)))
        tenue_note = (
            "et offre une excellente tenue grâce à sa concentration à 45 % en création sur-mesure"
            if obj.intensite in ('forte', 'très forte')
            else "avec un sillage élégant et agréable au quotidien"
        )
        if lang == 'fr':
            msg = (
                f"{prefix}oui, l'essence {obj.nom} est disponible en stock au prix de {prix} FCFA/ml. Elle présente des notes de {notes}."
                if asks_stock
                else
                f"{prefix}mon avis sur l'essence {obj.nom} ({obj.get_categorie_display()}, {prix} FCFA/ml) : "
                f"c'est une fragrance {obj.genre_cible} d'intensité {intensite} aux notes de {notes}, {tenue_note}. "
                f"Souhaitez-vous que je vous compose un flacon avec cette essence ?"
            )
            if not prenom:
                msg = msg[0].upper() + msg[1:]
        else:
            msg = (
                f"{prefix}my review of {obj.nom} essence ({prix} FCFA/ml): "
                f"it is a {obj.genre_cible} scent with {intensite} intensity featuring {notes}, ideal for custom blending at 45% concentration. "
                f"Would you like me to create a bottle with it?"
            )
            if not prenom:
                msg = msg[0].upper() + msg[1:]
        return _build_empty_response(msg)

    if best_kind == 'parfum':
        notes = _format_notes_label(obj, lang)
        intensite = obj.intensite or ('équilibrée' if lang == 'fr' else 'balanced')
        prix = int(round(float(obj.prix_actuel)))
        inspire_txt = f" (inspiré de {obj.inspire_de})" if obj.inspire_de else ""
        norm_prompt = normalize_text(prompt)
        challenges_profile = any(cue in norm_prompt for cue in (
            'je trouve que', 'plutot frais', 'plutot boise', 'rather fresh',
            'je trouve que tu le presentes', 'more fresh', 'is it actually',
        ))
        asks_longevity = any(cue in norm_prompt for cue in (
            'tient longtemps', 'tenir longtemps', 'bonne tenue', 'longue tenue',
            'tenue du parfum', 'does it last', 'last long', 'long lasting',
        ))
        if lang == 'fr':
            if challenges_profile:
                note_text = normalize_text(notes)
                has_woody_notes = any(cue in note_text for cue in ('bois', 'boise', 'cedre', 'oud', 'santal', 'vetiver'))
                has_fresh_notes = any(cue in note_text for cue in ('frais', 'fraiche', 'citron', 'bergamote', 'menthe', 'aquatique', 'marine'))
                if has_woody_notes and has_fresh_notes:
                    profile = "la fiche présente à la fois des notes boisées et fraîches"
                elif has_fresh_notes:
                    profile = "les notes enregistrées évoquent surtout un profil frais"
                elif has_woody_notes:
                    profile = "les notes enregistrées évoquent surtout un profil boisé"
                else:
                    profile = f"la fiche indique les notes suivantes : {notes}"
                msg = (
                    f"{prefix}tu as raison de vérifier : pour {obj.nom}, {profile} "
                    f"({notes}). Je corrige ma description : je ne peux pas le résumer comme uniquement boisé."
                )
            elif asks_stock:
                msg = (
                    f"{prefix}oui, le parfum {obj.nom} est disponible en stock : "
                    f"{obj.contenance_ml} ml à {prix} FCFA. Ses notes principales sont {notes}."
                )
            else:
                msg = (
                    f"{prefix}le parfum {obj.nom}{inspire_txt} ({obj.contenance_ml} ml, {prix} FCFA) "
                    f"est une option {obj.genre_cible} d'intensité {intensite}, avec des notes de {notes}."
                )
            if asks_longevity:
                msg += (
                    " La fiche ne précise pas sa tenue réelle; son intensité ne suffit pas à garantir combien de temps il tient."
                )
            if not prenom:
                msg = msg[0].upper() + msg[1:]
        else:
            msg = (
                f"{prefix}{obj.nom} ({obj.contenance_ml} ml, {prix} FCFA) is a great {obj.genre_cible} perfume "
                f"with {intensite} intensity and notes of {notes}."
            )
            if asks_longevity:
                msg += " The catalog does not specify its actual longevity, and intensity alone cannot guarantee how long it lasts."
            if not prenom:
                msg = msg[0].upper() + msg[1:]
        return _build_empty_response(msg)

    prix = int(round(best_item['prix']))
    desc = (getattr(obj, 'description_courte', '') or getattr(obj, 'description', '') or '').strip()
    desc_txt = f" : {desc[:110]}" if desc else ""
    if lang == 'fr':
        if asks_stock:
            msg = f"{prefix}oui, {obj.nom} est disponible en stock actuellement à {prix} FCFA."
        else:
            msg = f"{prefix}{obj.nom} ({prix} FCFA) est un article fiable et très apprécié de notre boutique{desc_txt}."
        if not prenom:
            msg = msg[0].upper() + msg[1:]
    else:
        msg = f"{prefix}{obj.nom} ({prix} FCFA) is a very popular and reliable choice in our store{desc_txt}."
        if not prenom:
            msg = msg[0].upper() + msg[1:]
    return _build_empty_response(msg)


def _apply_intent_guardrails(
    prompt: str,
    predicted_intent: str,
    confidence: float,
    constraints: dict,
) -> str:
    """Sécurise la décision du classifieur avec les règles métier Accessoires Exclusifs."""
    norm = normalize_text(prompt)
    words = set(norm.split())

    # 0. Salutation courte pure ("yo", "salut", "bonjour", "hi", "hello"...) sans intention produit
    greeting_tokens = {
        'bonjour', 'bonsoir', 'salut', 'coucou', 'yo', 'wesh', 'cc', 'slt', 'bjr', 'bsr',
        'hello', 'hi', 'hey', 'hola', 'morning', 'evening', 'afternoon', 'good',
    }
    if (
        words
        and len(words) <= 4
        and bool(words & greeting_tokens)
        and not (words & {'parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'essence', 'essences', 'flacon', 'diffuseur', 'accessoire', 'budget', 'prix'})
        and not constraints.get('budget_max_fcfa')
        and not constraints.get('quantite_demandee_ml')
    ):
        # Laisser 'good morning' / 'yo' / 'salut' répondre chaleureusement sans recommander de produit
        non_greeting = words - greeting_tokens - {'a', 'tous', 'tout', 'le', 'monde', 'bro', 'frere', 'mec', 'numba', 'lia', 'ia', 'ai', 'there', 'guys'}
        if not non_greeting:
            return 'salutation'

    if _is_social_wellbeing_question(norm):
        return 'discussion_generale'

    # 1. Comparaison explicite prioritaire (même si le mot 'essence' ou 'parfum' est présent)
    has_comparaison = (
        bool(words & {'compare', 'comparer', 'comparaison', 'difference', 'versus', 'vs'})
        or bool(re.search(r'\b(?:entre|between)\s+.+?\s+(?:et|and)\s+', norm))
    )
    if has_comparaison:
        return 'comparaison'

    # 1bis. Demande d'avis explicite sur un produit
    wants_to_buy_or_create = any(
        p in norm for p in ('je veux', 'je cherche', 'fais moi', 'compose moi', 'cree moi', 'i want', 'looking for', 'create a', 'make me')
    ) or bool(constraints.get('budget_max_fcfa') or constraints.get('quantite_demandee_ml'))
    has_avis_cue = (
        any(p in norm for p in (
            'ton avis', 'votre avis', 'quel est ton avis', 'penses tu', 'tu penses',
            'que vaut', 'vaut le coup', 'parle moi de', 'decris moi', 'c est bien',
            'what do you think', 'your opinion', 'tell me about', 'your review',
            'prix', 'combien coute', 'combien ca coute', 'en stock', 'disponible',
            'disponibilite', 'dispo', 'available', 'in stock', 'contenance', 'format',
            'composition de', 'notes de', 'contient',
        ))
        or predicted_intent == 'avis_produit'
    )
    asks_specific_stock = any(
        phrase in norm for phrase in ('en stock', 'disponible', 'disponibilite', 'dispo', 'available', 'in stock')
    )
    has_named_stock_target = asks_specific_stock and bool(_clean_review_target(prompt))
    if (has_avis_cue and not wants_to_buy_or_create) or has_named_stock_target:
        return 'avis_produit'

    # 2. Mots-clés produits forts (évite qu'un "bonjour, je veux un parfum..." soit classé en salutation)
    has_diffuseur = bool(words & {'diffuseur', 'diffuseurs', 'ambiance', 'appartement', 'voiture', 'diffuser', 'diffusers', 'room'})
    has_accessoire = bool(words & {'accessoire', 'accessoires', 'vaporisateur', 'vaporisateurs', 'coffret', 'coffrets', 'pochette', 'bracelet', 'bijou', 'accessory', 'accessories', 'atomizer'})
    has_existant = (
        any(p in norm for p in ('deja fait', 'pret a l emploi', 'prets a l emploi', 'tout fait', 'en rayon', 'existant', 'existants', 'ready made', 'ready to wear', 'already made', 'existing perfume', 'existing perfumes'))
    )
    has_custom_explicit = (
        any(p in norm for p in (
            'sur mesure', 'personnalis', 'parfum perso', 'parfum person',
            'creation sur mesure', 'creer un parfum', 'creer mon parfum',
            'composer un parfum', 'compose moi', 'cree moi', 'fais moi un parfum',
            'custom', 'bespoke', 'plus gros', 'plus grand', 'plus grande',
            'plus grande contenance',
            'biggest', 'largest',
        ))
    )
    has_custom_perfume_cue = bool(words & {'parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'fragrances', 'essence', 'essences', 'flacon', 'vanille', 'vanilla', 'oud', 'musc', 'musk', 'ambre', 'amber', 'boise', 'woody', 'floral', 'frais', 'fresh', 'sucre', 'sweet', 'sauvage', 'baccarat', 'sent', 'senteur', 'senteurs', 'scent', 'scents', 'odeur', 'notes'})
    has_budget_or_ml = bool(
        constraints.get('budget_max_fcfa')
        or constraints.get('quantite_demandee_ml')
        or constraints.get('low_budget')
        or constraints.get('budget_non_precise')
        or constraints.get('reset_budget')
        or constraints.get('prefer_largest_flacon')
        or constraints.get('prefer_expensive_essences')
    )
    has_discovery_cue = any(
        p in norm for p in (
            'propose moi', 'suggere', 'idee cadeau', 'cadeau', 'offrir', 'surprise',
            'bestseller', 'best seller', 'recommande', 'recommender', 'recommend', 'suggest',
            'recommend me', 'gift',
        )
    )
    has_any_product_signal = bool(
        has_diffuseur
        or has_accessoire
        or has_existant
        or has_custom_explicit
        or has_custom_perfume_cue
        or has_budget_or_ml
        or has_discovery_cue
        or constraints.get('genre')
        or constraints.get('intensite')
        or constraints.get('exclusions')
    )

    if has_diffuseur and not has_custom_perfume_cue:
        return 'diffuseur'
    if has_accessoire and not has_custom_perfume_cue:
        return 'accessoire'
    if has_custom_explicit and not has_existant:
        return 'parfum_sur_mesure'
    if has_existant and not has_custom_explicit:
        return 'parfum_existant'
    if has_diffuseur and predicted_intent == 'diffuseur':
        return 'diffuseur'
    if has_accessoire and predicted_intent == 'accessoire':
        return 'accessoire'

    if predicted_intent == 'parfum_existant' and not has_existant and has_any_product_signal:
        return 'parfum_sur_mesure'

    # Remerciement court / accusé de réception ("merci", "ok merci", "super merci")
    if (words & {'merci', 'thanks', 'thank', 'au revoir', 'bye', 'goodbye', 'a bientot'}) and not has_any_product_signal:
        return 'remerciement'

    if predicted_intent in ('salutation', 'discussion_generale') and has_any_product_signal:
        if has_diffuseur:
            return 'diffuseur'
        if has_accessoire:
            return 'accessoire'
        return 'parfum_sur_mesure'

    if predicted_intent == 'aide_concept' and has_any_product_signal and 'comment' not in words and 'how' not in words and 'paiement' not in words and 'livraison' not in words:
        return 'parfum_sur_mesure'

    # Si aucune intention produit/budget/parfum n'est exprimée dans un message hors-contexte
    # (ex: "comment tu vas", "lol", "jai faim", "quoi de neuf"), ne pas forcer une vente depuis le tour précédent !
    if (
        predicted_intent in ('parfum_existant', 'parfum_sur_mesure', 'cadeau_decouverte', 'affinement')
        and not has_any_product_signal
        and not _is_affirmative_followup(norm)
        and not _detect_proposal_recall(prompt)
    ):
        if confidence < 0.45 or len(words) <= 6:
            return 'discussion_generale'

    if confidence < 0.25 and has_any_product_signal:
        return 'parfum_sur_mesure'

    return predicted_intent


def _detect_proposal_recall(prompt: str) -> bool:
    """Détecte si le client demande à reprendre une proposition précédente ('que tu m'avais proposé', 'avant-dernier', etc.)."""
    norm = normalize_text(prompt)
    if not norm:
        return False
    recall_cues = (
        'tu m as propose', 'tu ma propose', 'tu m as proposer', 'tu ma proposer',
        'mavait propose', 'm avait propose', 'mavais propose', 'm avais propose',
        'avait propose', 'avais propose', 'que mavait', 'que m avait', 'que tu mavais',
        'celui que', 'celle que', 'le parfum que', 'la creation que', 'la formule que',
        'avant dernier', 'avant derniere', 'precedent', 'precedente', 'plus haut',
        'tout a l heure', 'remets', 'redonne', 'reprends', 'recree',
        'as tu acces a la derniere composition', 'tu as acces a la derniere composition',
        'tu n as pas acces a la derniere composition', 'tu nas pas acces a la derniere composition',
        'composition que tu m as faite', 'composition que tu ma faite',
        'formule que tu m as faite', 'formule que tu ma faite',
        'derniere composition proposee', 'derniere formule proposee',
        'retrouver ma composition', 'retrouve la composition',
        'earlier proposal', 'what you suggested', 'previous recommendation', 'one you proposed',
    )
    if _is_proposal_feedback(prompt):
        return False
    if any(p in norm for p in recall_cues):
        return True
    if any(p in norm for p in ('jai valider', 'j ai valide', 'je valide')) and (
        'propos' in norm or 'perso' in norm or 'person' in norm or 'sur mesure' in norm or 'parfum' in norm
    ):
        return True
    return False


def _conversation_fact_recall_kind(prompt: str) -> str | None:
    norm = normalize_text(prompt)
    if not norm:
        return None

    if 'budget' in norm and any(cue in norm for cue in (
        'rappelle', 'avais donne', 'avais indique', 'ai donne', 'precedent',
        'previous', 'remember', 'what was',
    )):
        return 'budget'

    if (
        'essence' in norm
        and not _is_composition_rationale_question(prompt)
        and any(cue in norm for cue in (
            'avais choisi', 'avais selectionne', 'tu as choisi', 'tu as selectionne',
            'quelle essence', 'quelle essences', 'which essence', 'what essence',
        ))
    ):
        return 'essence'

    asks_about_composition = any(cue in norm for cue in (
        'composition', 'compo', 'compose', 'formule', 'ingredients',
        'essences', 'notes olfactives', 'notes', 'mis dans', 'dedans',
        'what was in', 'what did you put',
    ))
    refers_to_previous_recommendation = any(cue in norm for cue in (
        'dernier', 'derniere', 'precedent', 'precedente', 'plus recent',
        'plus recente', 'recommandation', 'recommande', 'proposition',
        'propose', 'tu ma', 'tu m as', 'que tu as fait', 'que tu as cree',
        'que tu as compose', 'recommandee', 'recommande', 'creation', 'parfum',
        'last recommendation', 'your last recommendation', 'the last',
        'previous', 'latest', 'recommended', 'suggested',
        'you made', 'you created', 'you recommended', 'your recommendation',
    ))
    if (
        asks_about_composition
        and refers_to_previous_recommendation
        and not _is_why_single_essence_question(prompt)
    ):
        return 'composition'

    asks_for_lowest_price = any(cue in norm for cue in (
        'moins cher', 'moins chere', 'moins couteux', 'moins couteuse',
        'cheapest', 'least expensive', 'lowest price',
    ))
    refers_to_previous_selection = any(cue in norm for cue in (
        'parmi ceux', 'parmi celles', 'parmi les parfums proposes',
        'dans ceux', 'dans celles', 'entre eux', 'de ta selection',
        'de votre selection', 'que tu as propose', 'que tu m as propose',
        'which one', 'among those', 'among them',
    ))
    if asks_for_lowest_price and refers_to_previous_selection:
        return 'cheapest'
    return None


def _answer_conversation_fact_recall(
    prompt: str,
    history: list[dict] | None,
    saved_proposals: list[dict] | None,
    lang: str,
) -> dict | None:
    recall_kind = _conversation_fact_recall_kind(prompt)
    if not recall_kind or not (history or saved_proposals):
        return None

    def proposal_metadata(message: dict) -> dict:
        metadata = message.get('metadata') or {}
        saved = metadata.get('_lia_saved_proposal')
        return {**(saved if isinstance(saved, dict) else {}), **metadata}

    messages = [*(history or []), *(saved_proposals or [])]
    latest_proposal = None
    for message in reversed(messages):
        if message.get('role') != 'assistant':
            continue
        kind, extracted = _extract_saved_proposal_from_assistant_msg(message)
        if kind and extracted:
            latest_proposal = (message, kind, proposal_metadata(message))
            break

    if recall_kind == 'budget':
        budget = 0
        if latest_proposal:
            metadata = latest_proposal[2]
            budget = int(metadata.get('budget_max_fcfa') or 0)
            if not budget:
                budget = int(extraire_contraintes(metadata.get('_lia_request_prompt') or '').get('budget_max_fcfa') or 0)
        if not budget:
            for message in reversed(messages):
                if message.get('role') == 'user':
                    budget = int(extraire_contraintes(message.get('content') or '').get('budget_max_fcfa') or 0)
                    if budget:
                        break
        if budget:
            answer = (
                f"Le budget que tu m’avais indiqué était de {budget:,} FCFA.".replace(',', ' ')
                if lang == 'fr'
                else f"The budget you gave me was {budget:,} FCFA."
            )
        else:
            answer = (
                "Je ne retrouve pas de montant de budget dans les échanges que j’ai conservés."
                if lang == 'fr'
                else "I cannot find a budget amount in the conversation history I have."
            )
        return _build_empty_response(answer)

    if recall_kind == 'essence':
        formula = _latest_custom_formula(history, saved_proposals)
        if not formula:
            answer = (
                "Je ne retrouve pas de création sur mesure précédente dans ce fil."
                if lang == 'fr'
                else "I cannot find an earlier custom formula in this conversation."
            )
            return _build_empty_response(answer)

        _, metadata = formula
        essence_lines = metadata.get('essences_pre_faites') or []
        names = [
            item.get('nom') or item.get('name')
            for item in essence_lines
            if isinstance(item, dict) and (item.get('nom') or item.get('name'))
        ]
        essence_ids = [
            item.get('id') if isinstance(item, dict) else item
            for item in essence_lines
        ]
        essence_ids = [item for item in essence_ids if item]
        if essence_ids:
            from catalogue.models import Essence

            catalog_names = dict(
                Essence.objects.filter(id__in=essence_ids).values_list('id', 'nom')
            )
            names.extend(catalog_names[item] for item in essence_ids if item in catalog_names)
        names = list(dict.fromkeys(names))
        if names and lang == 'fr':
            answer = f"Dans la dernière création sur mesure, j’avais choisi : {', '.join(names)}."
        elif names:
            answer = f"In the latest custom formula, I chose: {', '.join(names)}."
        elif lang == 'fr':
            answer = "Je retrouve la création, mais pas les noms de ses essences."
        else:
            answer = "I found the formula, but not the names of its essences."
        return _build_empty_response(answer)

    if recall_kind == 'composition':
        if latest_proposal and latest_proposal[1] == 'parfum_existant':
            metadata = latest_proposal[2]
            snapshot = metadata.get('snapshot') or {}
            snapshot_items = snapshot.get('parfums_existants') or []
            snapshots_by_id = {
                str(item.get('id')): item
                for item in snapshot_items
                if isinstance(item, dict) and item.get('id')
            }
            product_ids = metadata.get('parfums_existants_recommandes') or []
            product_ids = [
                item.get('id') if isinstance(item, dict) else item
                for item in product_ids
            ]
            product_ids = [item for item in product_ids if item]

            from catalogue.models import Parfum

            products_by_id = {
                item.id: item
                for item in Parfum.objects.filter(id__in=product_ids)
            }
            product_details = []
            for product_id in product_ids[:3]:
                product = products_by_id.get(product_id)
                saved = snapshots_by_id.get(str(product_id), {})
                name = saved.get('nom') or saved.get('name') or (
                    product.nom if product else ''
                )
                if not name:
                    continue
                notes = []
                if product:
                    for label, field_name in (
                        ('tête', 'notes_tete'),
                        ('cœur', 'notes_coeur'),
                        ('fond', 'notes_fond'),
                    ):
                        value = getattr(product, field_name, '')
                        if value:
                            notes.append(f"{label} : {value}")
                notes_text = '; '.join(notes)
                product_details.append(
                    f"{name}{' — ' + notes_text if notes_text else ''}"
                )

            if product_details:
                details = ' ; '.join(product_details)
                answer = (
                    f"Ta dernière recommandation était : {details}. Ce sont les notes enregistrées dans la fiche du parfum."
                    if lang == 'fr'
                    else f"Your latest recommendation was: {details}. These are the notes recorded in the perfume listing."
                )
                return _build_empty_response(answer)

        formula = _latest_custom_formula(history, saved_proposals)
        if not formula:
            answer = (
                "Je ne retrouve pas de composition sur mesure précédente dans ce fil."
                if lang == 'fr'
                else "I cannot find an earlier custom formula in this conversation."
            )
            return _build_empty_response(answer)

        _, metadata = formula
        essence_lines = metadata.get('essences_pre_faites') or []
        essence_ids = [
            item.get('id') if isinstance(item, dict) else item
            for item in essence_lines
        ]
        essence_ids = [item for item in essence_ids if item]
        catalog_names = {}
        if essence_ids:
            from catalogue.models import Essence

            catalog_names = dict(
                Essence.objects.filter(id__in=essence_ids).values_list('id', 'nom')
            )

        components = []
        for item in essence_lines:
            if isinstance(item, dict):
                essence_id = item.get('id')
                name = item.get('nom') or item.get('name') or catalog_names.get(essence_id)
                quantity = item.get('quantite_ml')
            else:
                essence_id = item
                name = catalog_names.get(essence_id)
                quantity = None
            if name:
                component = str(name)
                if quantity not in (None, ''):
                    component += f" ({quantity} ml)"
                components.append(component)

        bottle_volume = metadata.get('quantite_demandee_ml')
        if not bottle_volume and metadata.get('flacon_id'):
            from catalogue.models import Flacon

            bottle_volume = (
                Flacon.objects.filter(id=metadata['flacon_id'])
                .values_list('contenance_ml', flat=True)
                .first()
            )
        if components:
            if bottle_volume:
                answer = (
                    f"Le dernier parfum sur mesure que je t’ai composé était un flacon de "
                    f"{bottle_volume} ml avec {', '.join(components)}."
                    if lang == 'fr'
                    else f"The last custom perfume I composed for you was a {bottle_volume} ml bottle with {', '.join(components)}."
                )
            else:
                answer = (
                    f"Le dernier parfum sur mesure que je t’ai composé contenait : {', '.join(components)}."
                    if lang == 'fr'
                    else f"The last custom perfume I composed contained: {', '.join(components)}."
                )
        else:
            answer = (
                "Je retrouve la proposition, mais pas le détail de ses ingrédients."
                if lang == 'fr'
                else "I found the proposal, but not its ingredient details."
            )
        return _build_empty_response(answer)

    if latest_proposal and latest_proposal[1] == 'parfum_existant':
        metadata = latest_proposal[2]
        snapshot = metadata.get('snapshot') or {}
        snapshot_products = snapshot.get('parfums_existants') or []
        snapshots_by_id = {
            str(item.get('id')): item
            for item in snapshot_products
            if isinstance(item, dict) and item.get('id')
        }
        ids = metadata.get('parfums_existants_recommandes') or []
        ids = [item.get('id') if isinstance(item, dict) else item for item in ids]
        ids = [item for item in ids if item]

        from catalogue.models import Parfum

        products_by_id = {
            item.id: item
            for item in Parfum.objects.filter(id__in=ids)
        }
        priced_products = []
        for product_id in ids:
            product = products_by_id.get(product_id)
            saved_product = snapshots_by_id.get(str(product_id), {})
            name = saved_product.get('nom') or saved_product.get('name') or (
                product.nom if product else ''
            )
            price = saved_product.get('prix_actuel')
            if price is None:
                price = saved_product.get('prix_unitaire')
            if price is None and product:
                price = product.prix_actuel
            if name and price is not None:
                priced_products.append((float(price), name))
        if priced_products:
            cheapest_price = min(price for price, _ in priced_products)
            cheapest_names = list(dict.fromkeys(
                name for price, name in priced_products if price == cheapest_price
            ))
            names = ', '.join(cheapest_names)
            amount = f'{cheapest_price:,.0f}'.replace(',', ' ')
            answer = (
                f"Parmi les parfums proposés, le moins cher est {names} à {amount} FCFA."
                if lang == 'fr'
                else f"Among the suggested perfumes, the least expensive is {names} at {amount} FCFA."
            )
            return _build_empty_response(answer)

    answer = (
        "Je ne retrouve pas la sélection de parfums à comparer dans l’historique."
        if lang == 'fr'
        else "I cannot find the perfume selection to compare in the conversation history."
    )
    return _build_empty_response(answer)


def _is_proposal_feedback(
    prompt: str,
    history: list[dict] | None = None,
    saved_proposals: list[dict] | None = None,
) -> bool:
    """Détecte un refus de recommandation en tenant compte des formulations et du contexte."""
    norm = normalize_text(prompt)
    if not norm:
        return False

    negative_cues = (
        'j aime pas',
        'jaime pas',
        'je n aime pas',
        'je naime pas',
        'ne naime pas',
        'j aime plus',
        'jaime plus',
        'je n aime plus',
        'je naime plus',
        'ne me plait pas',
        'me plait pas',
        'ne me convient pas',
        'me convient pas',
        'ne me correspond pas',
        'me correspond pas',
        'pas mon style',
        'pas mon genre',
        'pas mon truc',
        'pas convaincu',
        'pas convaincue',
        'je prefere autre chose',
        'je veux autre chose',
        'je cherche autre chose',
        'je voudrais autre chose',
        'propose autre chose',
        'propose moi autre chose',
        'proposes autre chose',
        'autre proposition',
        'pas ce que je cherche',
        'pas ca',
        'c est pas ca',
        'ce n est pas ca',
        'pas demande',
        'pas demander',
        'je n ai pas demande',
        'j ai pas demande',
        'je ne veux pas ca',
        'je veux pas ca',
        'i dont want that',
        'i don t want that',
        'i do not want that',
        'i didnt ask',
        'i didn t ask',
        'i did not ask',
        'i never asked',
        'not what i asked',
        'ca ne me dit rien',
        'ca me dit rien',
        'change de proposition',
        'aucun ne me plait',
        'aucune ne me plait',
        'aucun de ces',
        'aucune de ces',
        'i do not like',
        'i dont like',
        'i dislike',
        'not what i want',
        'not my style',
        'suggest something else',
        'trop cher',
        'trop chere',
        'too expensive',
        'not worth the price',
    )
    if not any(cue in norm for cue in negative_cues):
        return False

    explicit_reference_cues = (
        'ce que tu m as propose',
        'ce que tu ma propose',
        'ce que tu m as proposer',
        'ce que tu ma proposer',
        'ce que tu m a propose',
        'ce que tu viens de proposer',
        'ceux que tu m as propose',
        'celle que tu m as propose',
        'ce parfum',
        'ces parfums',
        'cette essence',
        'ces essences',
        'ce produit',
        'ces produits',
        'cette proposition',
        'cette selection',
        'cette recommandation',
        'ce choix',
        'ces choix',
        'ce style',
        'cette odeur',
        'cette senteur',
        'celui la',
        'celle la',
        'ceux la',
        'celles la',
        'what you',
        'these perfumes',
        'these products',
        'this suggestion',
        'this recommendation',
        'that is not what i',
        'not for me',
    )
    if any(cue in norm for cue in explicit_reference_cues):
        return True

    return any(
        _extract_saved_proposal_from_assistant_msg(message)[0]
        for message in (saved_proposals or [])
    ) or any(
        message.get('role') == 'assistant'
        and _extract_saved_proposal_from_assistant_msg(message)[0]
        for message in (history or [])
    )


def _extract_saved_proposal_from_assistant_msg(msg: dict) -> tuple[str, dict | None]:
    """
    Analyse une réponse assistant issue de `history` (content + metadata) et retourne
    (kind, payload_or_None) où kind vaut 'custom', 'parfum_existant', 'accessoire', 'diffuseur', 'offer_custom' ou ''.
    """
    meta = msg.get('metadata') or {}
    if isinstance(meta, dict):
        stored_proposal = meta.get('_lia_saved_proposal')
        if isinstance(stored_proposal, dict):
            meta = {**stored_proposal, **meta}
        if (meta.get('flacon_id') or 0) > 0 and meta.get('essences_pre_faites'):
            return 'custom', meta
        if meta.get('parfums_existants_recommandes'):
            return 'parfum_existant', meta
        if meta.get('diffuseurs'):
            return 'diffuseur', meta
        if meta.get('accessoires'):
            return 'accessoire', meta

    content_norm = normalize_text(msg.get('content') or '')
    if any(p in content_norm for p in ('creation sur mesure', 'sur mesure', 'composer une creation', 'flacon avec cette essence', 'custom fragrance', 'bespoke')):
        if '?' in (msg.get('content') or '') or any(p in content_norm for p in ('souhaitez vous', 'voulez vous', 'would you like')):
            return 'offer_custom', None
    return '', None


def _is_alternative_proposal_request(prompt: str) -> bool:
    norm = normalize_text(prompt)
    return any(
        phrase in norm
        for phrase in (
            'propose autre chose',
            'propose moi autre chose',
            'proposes autre chose',
            'suggere autre chose',
            'suggere moi autre chose',
            'je veux autre chose',
            'je prefere autre chose',
            'je cherche autre chose',
            'je voudrais autre chose',
            'change de proposition',
            'une autre proposition',
            'une autre selection',
            'something else',
            'another option',
            'another suggestion',
            'suggest something else',
        )
    )


def _answer_proposal_feedback(
    prompt: str,
    history: list[dict] | None,
    saved_proposals: list[dict] | None,
    lang: str,
    prenom: str = '',
) -> dict | None:
    if (
        _is_alternative_proposal_request(prompt)
        or not _is_proposal_feedback(prompt, history=history, saved_proposals=saved_proposals)
    ):
        return None

    latest_proposal = None
    for msg in reversed(saved_proposals or []):
        kind, metadata = _extract_saved_proposal_from_assistant_msg(msg)
        if kind and metadata:
            latest_proposal = (msg, kind, metadata)
            break
    if latest_proposal is None:
        for msg in reversed(history or []):
            if msg.get('role') != 'assistant':
                continue
            kind, metadata = _extract_saved_proposal_from_assistant_msg(msg)
            if kind and metadata:
                latest_proposal = (msg, kind, metadata)
                break

    names = []
    if latest_proposal:
        msg, kind, metadata = latest_proposal
        saved = metadata.get('_lia_saved_proposal')
        snapshot = saved.get('snapshot') if isinstance(saved, dict) else None
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        product_keys = {
            'custom': ('essences_pre_faites', 'ingredients_sur_mesure'),
            'parfum_existant': ('parfums_existants',),
            'accessoire': ('accessoires',),
            'diffuseur': ('diffuseurs',),
        }.get(kind, ())
        for key in product_keys:
            for item in snapshot.get(key, []) or []:
                if isinstance(item, dict):
                    name = item.get('nom') or item.get('name')
                    if name and name not in names:
                        names.append(name)

        if not names:
            from catalogue.models import Accessoire, DiffuseurParfum, Essence, Ingredient, Parfum

            model_by_key = {
                'essences_pre_faites': Essence,
                'ingredients_sur_mesure': Ingredient,
                'parfums_existants_recommandes': Parfum,
                'accessoires': Accessoire,
                'diffuseurs': DiffuseurParfum,
            }
            for key in product_keys:
                meta_key = 'parfums_existants_recommandes' if key == 'parfums_existants' else key
                model = model_by_key.get(meta_key)
                if model is None:
                    continue
                proposal_metadata = {**(saved if isinstance(saved, dict) else {}), **metadata}
                ids = proposal_metadata.get(meta_key) or []
                ids = [item.get('id') if isinstance(item, dict) else item for item in ids]
                found_names = model.objects.filter(pk__in=ids).values_list('nom', flat=True)
                names.extend(name for name in found_names if name not in names)

        if not names and msg.get('content'):
            names.append(msg['content'].strip())

    prefix = f"{prenom}, " if prenom else ""
    if lang == 'fr':
        if names:
            listed_names = ', '.join(names[:5])
            message = (
                f"{prefix}je comprends, cette sélection ne te convient pas. "
                f"Je t'avais proposé : {listed_names}. Je ne vais pas te les reproposer. "
                "Qu'est-ce qui ne t'a pas plu : l'odeur, la marque, le prix ou le style ?"
            )
        else:
            message = (
                f"{prefix}je comprends que ma proposition ne te convienne pas, et je suis désolée. "
                "Je ne vais pas prétendre qu'un produit est introuvable. Qu'est-ce qui ne t'a pas plu : "
                "l'odeur, la marque, le prix ou le style ?"
            )
    else:
        if names:
            listed_names = ', '.join(names[:5])
            message = (
                f"{prefix}I understand that this selection is not right for you. "
                f"I suggested: {listed_names}. I will not suggest them again. "
                "What did you dislike: the scent, brand, price, or style?"
            )
        else:
            message = (
                f"{prefix}I understand that my suggestion was not right for you, and I am sorry. "
                "I will not claim a product is missing. What did you dislike: the scent, brand, price, or style?"
            )
    return _build_empty_response(message)


def _latest_saved_feedback_proposal(
    history: list[dict] | None,
    saved_proposals: list[dict] | None,
) -> tuple[dict, str, dict] | None:
    """Retourne la proposition catalogue la plus récente et ses métadonnées."""
    messages = list(history or []) + list(saved_proposals or [])
    for message in reversed(messages):
        if message.get('role') != 'assistant':
            continue
        kind, metadata = _extract_saved_proposal_from_assistant_msg(message)
        if kind and metadata:
            saved = metadata.get('_lia_saved_proposal')
            merged = {**(saved if isinstance(saved, dict) else {}), **metadata}
            return message, kind, merged
    return None


def _pending_product_question_context(
    history: list[dict] | None,
    current_prompt: str,
) -> tuple[str, list[str]] | None:
    """Relie une réponse client à la dernière question posée dans une demande produit."""
    messages = list(history or [])
    last_assistant_index = next(
        (
            index for index in range(len(messages) - 1, -1, -1)
            if messages[index].get('role') == 'assistant'
        ),
        None,
    )
    if last_assistant_index is None or '?' not in (messages[last_assistant_index].get('content') or ''):
        return None
    question_index = last_assistant_index

    previous_user_texts = []
    earlier_questions = 0
    for message in reversed(messages[:question_index]):
        role = message.get('role')
        content = (message.get('content') or '').strip()
        if role == 'user' and content:
            previous_user_texts.append(content)
            if len(previous_user_texts) >= 4:
                break
        elif role == 'assistant' and '?' in content:
            earlier_questions += 1
            # Garder le besoin initial et la dernière précision (ex. budget).
            if earlier_questions >= 2:
                break

    relevant = list(reversed(previous_user_texts))
    intent = next(
        (
            detected
            for text in reversed(relevant)
            if (detected := _explicit_product_intent(text))
        ),
        None,
    )
    if not intent:
        # Une question de suivi après une recommandation peut continuer cette
        # catégorie même si le besoin initial était formulé sans nom de produit.
        proposal = _latest_saved_feedback_proposal(messages, None)
        proposal_intents = {
            'custom': 'parfum_sur_mesure',
            'offer_custom': 'parfum_sur_mesure',
            'parfum_existant': 'parfum_existant',
            'accessoire': 'accessoire',
            'diffuseur': 'diffuseur',
        }
        intent = proposal_intents.get(proposal[1]) if proposal else None
    if not intent:
        return None

    return intent, relevant


def _resolve_recalled_proposal(
    prompt: str,
    history: list[dict] | None,
    constraints: dict,
    lexicon: dict,
    lang: str,
    prenom: str = '',
    saved_proposals: list[dict] | None = None,
) -> dict | None:
    """Retrouve une proposition archivée quand le client la réclame explicitement."""
    if not (history or saved_proposals) or not _detect_proposal_recall(prompt):
        return None

    proposal_history = list(history or [])
    for proposal in saved_proposals or []:
        proposal_history.append({
            'role': 'assistant',
            'content': proposal.get('content', ''),
            'metadata': proposal.get('metadata') or {},
        })

    norm = normalize_text(prompt)
    words = set(norm.split())
    wants_parfum = bool(words & {'parfum', 'parfums', 'perfume', 'perfumes', 'creation', 'formule'}) or 'sur mesure' in norm or 'perso' in norm
    wants_diff = bool(words & {'diffuseur', 'diffuseurs', 'diffuser'})
    wants_acc = bool(words & {'accessoire', 'accessoires', 'accessory'})
    prefers_second_to_last = any(p in norm for p in ('avant dernier', 'avant derniere'))

    # Les propositions archivées restent consultables même après de nombreux échanges.
    if saved_proposals:
        assistant_indices = list(range(len(history or []), len(proposal_history)))
    else:
        assistant_indices = [
            idx for idx, message in enumerate(proposal_history)
            if message.get('role') == 'assistant'
        ]
    proposal_indices = (
        list(reversed(assistant_indices))
        if saved_proposals
        else list(reversed(assistant_indices))[:3]
    )
    if not proposal_indices:
        return None

    def _matches_requested_kind(kind: str) -> bool:
        if not kind:
            return False
        if wants_parfum and not (wants_diff or wants_acc):
            return kind in ('custom', 'offer_custom', 'parfum_existant')
        if wants_diff and not wants_parfum:
            return kind == 'diffuseur'
        if wants_acc and not wants_parfum:
            return kind == 'accessoire'
        return True

    chosen_idx = None
    chosen_kind = ''
    chosen_meta = None
    candidates_found = []

    for pos, h_idx in enumerate(proposal_indices):
        kind, meta = _extract_saved_proposal_from_assistant_msg(proposal_history[h_idx])
        if _matches_requested_kind(kind):
            candidates_found.append((pos, h_idx, kind, meta))

    if not candidates_found:
        return None

    if prefers_second_to_last:
        # Prioriser une réponse d'index >= 1 (pas la toute dernière) si disponible dans les 3 dernières
        non_first = [c for c in candidates_found if c[0] >= 1]
        _, chosen_idx, chosen_kind, chosen_meta = non_first[0] if non_first else candidates_found[0]
    else:
        _, chosen_idx, chosen_kind, chosen_meta = candidates_found[0]

    # Retrouver les messages utilisateur juste avant cette réponse assistant (avant un éventuel break)
    associated_user_texts = []
    saved_prompt = (chosen_meta or {}).get('_lia_request_prompt')
    if saved_prompt:
        associated_user_texts.append(saved_prompt)
    for back_idx in range(min(chosen_idx, len(history or [])) - 1, -1, -1):
        m = (history or [])[back_idx]
        if m.get('role') != 'user':
            continue
        t_words = set(normalize_text(m.get('content') or '').split())
        if t_words <= {'bonjour', 'bonsoir', 'salut', 'coucou', 'yo', 'wesh', 'cc', 'slt', 'bjr', 'bsr', 'hello', 'hi', 'hey', 'merci', 'thanks', 'bye'}:
            if associated_user_texts:
                break
            continue
        associated_user_texts.append(m.get('content') or '')
        if len(associated_user_texts) >= 2:
            break

    merged_budget = constraints.get('budget_max_fcfa') or 0
    merged_ml = constraints.get('quantite_demandee_ml') or 0
    merged_genre = constraints.get('genre')
    merged_intensite = constraints.get('intensite')
    merged_low_budget = bool(constraints.get('low_budget'))
    merged_exclusions = list(constraints.get('exclusions') or [])

    merged_budget_non_precise = bool(constraints.get('budget_non_precise'))
    for ut in associated_user_texts:
        uc = extraire_contraintes(ut)
        if uc.get('budget_max_fcfa'):
            merged_budget = uc['budget_max_fcfa']
            merged_budget_non_precise = False
        elif uc.get('budget_non_precise'):
            merged_budget_non_precise = True
        if not merged_ml and uc.get('quantite_demandee_ml'):
            merged_ml = uc['quantite_demandee_ml']
        if not merged_genre and uc.get('genre'):
            merged_genre = uc['genre']
        if not merged_intensite and uc.get('intensite'):
            merged_intensite = uc['intensite']
        if not merged_low_budget and uc.get('low_budget'):
            merged_low_budget = True
        for ex in uc.get('exclusions') or []:
            if ex not in merged_exclusions:
                merged_exclusions.append(ex)

    recalled_constraints = {
        'budget_max_fcfa': merged_budget,
        'budget_non_precise': merged_budget_non_precise,
        'quantite_demandee_ml': merged_ml,
        'genre': merged_genre,
        'intensite': merged_intensite,
        'exclusions': merged_exclusions,
        'low_budget': merged_low_budget,
    }
    combined_prompt = ' '.join(reversed(associated_user_texts)) + f" {prompt}"

    prefix = f"{prenom}, " if prenom else ""

    if chosen_kind == 'custom' and chosen_meta:
        from catalogue.models import Flacon, Essence
        from laboratoire.utils_ia import ajuster_composition_45_percent, verifier_budget_reponse

        saved_flacon_id = chosen_meta.get('flacon_id') or 0
        saved_essences = [
            {'id': e['id'], 'quantite_ml': e.get('quantite_ml', 0)}
            for e in (chosen_meta.get('essences_pre_faites') or [])
            if isinstance(e, dict) and e.get('id')
        ]
        # Vérifier que le flacon et les essences sont toujours actifs/valides
        flacon = Flacon.objects.filter(id=saved_flacon_id, actif=True).first()
        ess_ids = [e['id'] for e in saved_essences]
        ess_objs = {e.id: e for e in Essence.objects.filter(id__in=ess_ids, actif=True)}
        if flacon and saved_essences and all(eid in ess_objs for eid in ess_ids):
            noms_ess = ', '.join(ess_objs[eid].nom for eid in ess_ids)
            if lang == 'fr':
                msg = (
                    f"{prefix}je reprends la création sur-mesure en flacon de {flacon.contenance_ml} ml "
                    f"alliant {noms_ess} que je vous avais proposée."
                )
                if not prenom:
                    msg = msg[0].upper() + msg[1:]
            else:
                msg = (
                    f"{prefix}here is the {flacon.contenance_ml} ml custom creation blending {noms_ess} "
                    f"that I proposed earlier."
                )
                if not prenom:
                    msg = msg[0].upper() + msg[1:]

            recalled_budget = merged_budget or int(chosen_meta.get('budget_max_fcfa') or 0)
            recalled_ml = merged_ml or int(chosen_meta.get('quantite_demandee_ml') or flacon.contenance_ml)
            payload = {
                'message': msg,
                'quantite_demandee_ml': recalled_ml,
                'budget_max_fcfa': recalled_budget,
                'flacon_id': flacon.id,
                'essences_pre_faites': saved_essences,
                'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [],
                'accessoires': [],
                'diffuseurs': [],
            }
            payload = ajuster_composition_45_percent(payload)
            payload = verifier_budget_reponse(payload, combined_prompt)
            return payload

    if chosen_kind == 'offer_custom':
        return _compose_custom_perfume(
            prompt=combined_prompt.strip(),
            constraints=recalled_constraints,
            lexicon=lexicon,
            lang=lang,
            prenom=prenom,
        )

    if chosen_kind == 'parfum_existant' and chosen_meta:
        from catalogue.models import Parfum
        ids = chosen_meta.get('parfums_existants_recommandes') or []
        qs = Parfum.objects.filter(id__in=ids, actif=True, stock_quantite__gt=0)
        if merged_budget > 0:
            qs = qs.filter(prix_unitaire__lte=merged_budget)
        valid_parfums = list(qs[:3])
        if valid_parfums:
            noms = ', '.join(p.nom for p in valid_parfums)
            msg = (
                f"{prefix}voici à nouveau les parfums que je vous avais proposés : {noms}."
                if lang == 'fr'
                else f"{prefix}here are the perfumes I recommended earlier: {noms}."
            )
            if not prenom:
                msg = msg[0].upper() + msg[1:]
            return {
                'message': msg,
                'quantite_demandee_ml': merged_ml,
                'budget_max_fcfa': merged_budget,
                'flacon_id': 0,
                'essences_pre_faites': [],
                'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [p.id for p in valid_parfums],
                'accessoires': [],
                'diffuseurs': [],
            }

    if chosen_kind in ('diffuseur', 'accessoire') and chosen_meta:
        from catalogue.models import DiffuseurParfum, Accessoire
        if chosen_kind == 'diffuseur':
            ids = chosen_meta.get('diffuseurs') or []
            qs = DiffuseurParfum.objects.filter(id__in=ids, actif=True, stock_quantite__gt=0)
            if merged_budget > 0:
                qs = qs.filter(prix_unitaire__lte=merged_budget)
            items = list(qs[:3])
            if items:
                noms = ', '.join(d.nom for d in items)
                msg = f"{prefix}voici les diffuseurs que je vous avais proposés : {noms}." if lang == 'fr' else f"{prefix}here are the diffusers I proposed earlier: {noms}."
                if not prenom:
                    msg = msg[0].upper() + msg[1:]
                return {**_build_empty_response(msg, budget_max_fcfa=merged_budget), 'diffuseurs': [d.id for d in items]}
        else:
            ids = chosen_meta.get('accessoires') or []
            qs = Accessoire.objects.filter(id__in=ids, actif=True, stock_quantite__gt=0)
            if merged_budget > 0:
                qs = qs.filter(prix_unitaire__lte=merged_budget)
            items = list(qs[:3])
            if items:
                noms = ', '.join(a.nom for a in items)
                msg = f"{prefix}voici les accessoires que je vous avais proposés : {noms}." if lang == 'fr' else f"{prefix}here are the accessories I proposed earlier: {noms}."
                if not prenom:
                    msg = msg[0].upper() + msg[1:]
                return {**_build_empty_response(msg, budget_max_fcfa=merged_budget), 'accessoires': [a.id for a in items]}

    return None


def _is_affirmative_followup(norm: str) -> bool:
    if not norm:
        return False
    words = norm.split()
    affirmative_phrases = (
        'vas y', 'vas y voir', 'fais voir', 'oui', 'ouais', 'ok', 'okay',
        'd accord', 'daccord', 'parfait', 'allons y', 'c est bon', 'bien sur',
        'volontiers', 'je valide', 'jai valide', 'j ai valide', 'oui stp', 'oui svp',
        'go ahead', 'yes', 'yeah', 'sure', 'show me', 'do it', 'please do',
    )
    if norm in affirmative_phrases:
        return True
    if len(words) <= 6 and any(p in norm for p in ('vas y', 'fais voir', 'je valide', 'jai valide', 'j ai valide', 'd accord', 'go ahead', 'show me', 'allons y')):
        return True
    if words and words[0] in ('oui', 'ok', 'okay', 'yes', 'sure', 'ouais') and len(words) <= 6:
        return True
    return False


def _enrich_query_from_context(
    prompt: str,
    intent: str,
    constraints: dict,
    history: list[dict] | None,
    resume: str | None,
) -> tuple[str, str, dict]:
    """
    Préserve le contexte et les contraintes persistantes (budget, contenance, genre, préférences)
    tout au long de la conversation, et gère les confirmations courtes ('vas y voir', 'oui', 'ok')
    sans faire déborder un ancien contexte produit sur une salutation ou discussion générale.
    """
    norm = normalize_text(prompt)
    is_affirmative = _is_affirmative_followup(norm)
    is_correction = _is_user_correction_or_dissatisfaction(prompt)
    explicit_intent = _explicit_product_intent(prompt)

    # Extraire la dernière réponse de l'assistant (history prioritaire, sinon resume)
    last_assistant_raw = ''
    last_assistant_norm = ''
    prev_user_texts = []
    if history:
        for msg in reversed(history):
            role = msg.get('role')
            content = msg.get('content') or ''
            if not content:
                continue
            if role == 'assistant' and not last_assistant_norm:
                last_assistant_raw = content
                last_assistant_norm = normalize_text(content)
            elif role == 'user' and len(prev_user_texts) < 4:
                prev_user_texts.append(content)
    if not prev_user_texts and resume:
        prev_user_texts.append(resume)
    if not last_assistant_norm and resume:
        last_assistant_raw = resume
        last_assistant_norm = normalize_text(resume)

    # Les mots explicites du dernier message priment sur les recommandations
    # mémorisées. Une correction de catégorie coupe aussi l'héritage du sujet.
    if explicit_intent and is_correction:
        intent = explicit_intent
        return prompt, intent, constraints
    if is_correction and not explicit_intent:
        return prompt, 'discussion_generale', constraints

    is_refining_rejected_selection = any(
        phrase in last_assistant_norm
        for phrase in ('qu est ce qui ne t a pas plu', 'what did you dislike')
    )
    latest_proposal_kind = ''
    latest_proposal_metadata = None
    if is_refining_rejected_selection:
        for msg in reversed(history or []):
            if msg.get('role') != 'assistant':
                continue
            latest_proposal_kind, latest_proposal_metadata = _extract_saved_proposal_from_assistant_msg(msg)
            if latest_proposal_kind:
                break

    explicitly_requests_custom = any(
        phrase in norm
        for phrase in (
            'sur mesure', 'personnalise', 'personnalisee', 'creation', 'compose moi',
            'cree moi', 'fais moi un parfum', 'custom', 'bespoke',
        )
    )
    proposal_intents = {
        'custom': 'parfum_sur_mesure',
        'offer_custom': 'parfum_sur_mesure',
        'parfum_existant': 'parfum_existant',
        'accessoire': 'accessoire',
        'diffuseur': 'diffuseur',
    }
    preserved_proposal_intent = proposal_intents.get(latest_proposal_kind)
    if (
        preserved_proposal_intent
        and latest_proposal_metadata
        and intent not in ('diffuseur', 'accessoire', 'salutation', 'remerciement')
        and not explicitly_requests_custom
    ):
        intent = preserved_proposal_intent
    if intent == 'parfum_existant' and latest_proposal_metadata:
        saved_proposal = latest_proposal_metadata.get('_lia_saved_proposal')
        proposal_data = {
            **(saved_proposal if isinstance(saved_proposal, dict) else {}),
            **latest_proposal_metadata,
        }
        excluded_ids = proposal_data.get('parfums_existants_recommandes') or []
        constraints['excluded_parfum_ids'] = [
            item.get('id') if isinstance(item, dict) else item
            for item in excluded_ids
        ]

    assistant_asked_proposal = (
        '?' in (last_assistant_raw or '')
        or any(p in last_assistant_norm for p in ('souhaitez vous', 'voulez vous', 'would you like', 'shall i', 'do you want'))
    )
    assistant_asked_budget = any(
        phrase in last_assistant_norm
        for phrase in ('budget maximal', 'budget maximum', 'maximum budget', 'max budget')
    )
    wants_largest_option = any(
        phrase in norm
        for phrase in (
            'plus gros', 'plus grand', 'plus grande contenance',
            'plus volumineux', 'biggest', 'largest',
        )
    )

    # 1. Confirmation d'une proposition précédente de Numba AI ("vas y voir", "oui", "ok", etc.)
    confirmed_proposal = False
    if assistant_asked_budget and wants_largest_option:
        constraints['prefer_largest_flacon'] = True
        constraints['prefer_expensive_essences'] = True
        previous_budget = any(
            extraire_contraintes(previous_text).get('budget_max_fcfa')
            for previous_text in prev_user_texts
        )
        if not constraints.get('budget_max_fcfa') and not previous_budget:
            constraints['reset_budget'] = True
            constraints['budget_non_precise'] = False

    if (
        assistant_asked_budget
        and constraints.get('prefer_expensive_essences')
        and not constraints.get('budget_max_fcfa')
    ):
        previous_budget = any(
            extraire_contraintes(previous_text).get('budget_max_fcfa')
            for previous_text in prev_user_texts
        )
        if not previous_budget:
            constraints['reset_budget'] = True
            constraints['budget_non_precise'] = False

    if assistant_asked_budget and re.fullmatch(r'\s*\d{3,}\s*', prompt or ''):
        constraints = {
            **constraints,
            'budget_max_fcfa': int((prompt or '').strip()),
            'budget_non_precise': False,
            'reset_budget': False,
        }

    budget_answer = assistant_asked_budget and bool(
        constraints.get('budget_max_fcfa') or constraints.get('reset_budget')
    )
    if budget_answer:
        previous_request = normalize_text(' '.join(prev_user_texts))
        if any(word in previous_request.split() for word in ('diffuseur', 'diffuseurs', 'diffuser')):
            intent = 'diffuseur'
        elif any(word in previous_request.split() for word in ('accessoire', 'accessoires', 'vaporisateur')):
            intent = 'accessoire'
        elif any(
            phrase in previous_request
            for phrase in ('deja fait', 'pret a l emploi', 'parfum existant', 'ready made')
        ):
            intent = 'parfum_existant'
        else:
            intent = 'parfum_sur_mesure'
        if constraints.get('reset_budget'):
            constraints['budget_non_precise'] = False
            constraints['low_budget'] = False
            constraints['prefer_expensive_essences'] = True
        if wants_largest_option:
            constraints['prefer_largest_flacon'] = True
            constraints['prefer_expensive_essences'] = True
        confirmed_proposal = True

    if is_affirmative and last_assistant_norm and assistant_asked_proposal:
        if any(p in last_assistant_norm for p in ('creation sur mesure', 'sur mesure', 'composer une creation', 'flacon avec cette essence', 'custom fragrance', 'bespoke', 'create a bottle')):
            intent = 'parfum_sur_mesure'
            confirmed_proposal = True
        elif any(p in last_assistant_norm for p in ('diffuseur', 'diffuser')):
            intent = 'diffuseur'
            confirmed_proposal = True
        elif any(p in last_assistant_norm for p in ('accessoire', 'accessory')):
            intent = 'accessoire'
            confirmed_proposal = True

    # 2. Références explicites à une proposition précédente ("tu m'as proposé ... et j'ai validé")
    if any(p in norm for p in ('tu m as propose', 'tu ma proposer', 'tu m as proposer', 'jai valider', 'j ai valide', 'je valide')) and (
        'perso' in norm or 'person' in norm or 'sur mesure' in norm or 'creation sur mesure' in last_assistant_norm
    ):
        intent = 'parfum_sur_mesure'
        confirmed_proposal = True

    # Salutations / discussions simples / remerciements / FAQ / comparaisons / avis :
    # ne jamais réinjecter d'anciens besoins parfum sur une salutation ou discussion distincte.
    if intent in ('salutation', 'remerciement', 'aide_concept', 'discussion_generale', 'comparaison', 'avis_produit') and not confirmed_proposal:
        return prompt, intent, constraints

    # Si c'est un acquittement sans question en attente ("ok", "d'accord") après une recommandation déjà donnée
    if is_affirmative and not confirmed_proposal and not assistant_asked_proposal:
        return prompt, 'discussion_generale', constraints

    is_short_followup = (
        confirmed_proposal
        or intent == 'affinement'
        or (
            len(norm.split()) <= 5
            and (constraints.get('budget_max_fcfa') or constraints.get('quantite_demandee_ml') or constraints.get('exclusions') or constraints.get('low_budget'))
            and not any(w in norm.split() for w in ('bonjour', 'hello', 'merci'))
        )
    )

    if not prev_user_texts:
        return prompt, 'parfum_sur_mesure' if intent == 'affinement' else intent, constraints

    # Fusionner les contraintes persistantes depuis les messages précédents (du plus récent au plus ancien)
    merged_budget = constraints.get('budget_max_fcfa') or 0
    merged_budget_non_precise = bool(constraints.get('budget_non_precise'))
    merged_reset_budget = bool(constraints.get('reset_budget'))
    merged_prefer_largest = bool(constraints.get('prefer_largest_flacon'))
    merged_prefer_expensive = bool(constraints.get('prefer_expensive_essences'))
    merged_ml = constraints.get('quantite_demandee_ml') or 0
    merged_genre = constraints.get('genre')
    merged_intensite = constraints.get('intensite')
    merged_low_budget = bool(constraints.get('low_budget'))
    merged_exclusions = list(constraints.get('exclusions') or [])
    merged_nombre_essences = constraints.get('nombre_essences')

    def _detect_topic_kind(txt: str) -> str:
        t_norm = normalize_text(txt)
        t_words = set(t_norm.split())
        if not t_words:
            return 'neutral'
        if t_words & {'diffuseur', 'diffuseurs', 'diffuser', 'diffusers'}:
            return 'diffuseur'
        if t_words & {'accessoire', 'accessoires', 'vaporisateur', 'accessory', 'accessories', 'coffret', 'pochette'}:
            return 'accessoire'
        if t_words & {'parfum', 'parfums', 'perfume', 'perfumes', 'fragrance', 'essence', 'essences', 'flacon'}:
            return 'parfum'
        if t_words <= {'bonjour', 'bonsoir', 'salut', 'coucou', 'yo', 'wesh', 'cc', 'slt', 'bjr', 'bsr', 'hello', 'hi', 'hey', 'merci', 'thanks', 'thank', 'bye', 'goodbye'}:
            return 'break'
        return 'neutral'

    current_topic = (
        'diffuseur' if intent == 'diffuseur'
        else 'accessoire' if intent == 'accessoire'
        else 'parfum' if intent in ('parfum_sur_mesure', 'parfum_existant')
        else 'neutral'
    )

    relevant_prev_texts = []
    if constraints.get('reset_budget'):
        merged_budget = 0
        merged_budget_non_precise = False
        merged_reset_budget = True
        merged_low_budget = False

    for prev_txt in prev_user_texts:
        prev_topic = _detect_topic_kind(prev_txt)
        # Arrêter la propagation du contexte si l'utilisateur a changé de sujet ou salué entre deux demandes
        if prev_topic == 'break':
            break
        if current_topic != 'neutral' and prev_topic not in ('neutral', current_topic):
            break
        relevant_prev_texts.append(prev_txt)
        pc = extraire_contraintes(prev_txt)
        if not constraints.get('quantite_demandee_ml'):
            merged_prefer_largest = merged_prefer_largest or bool(pc.get('prefer_largest_flacon'))
        if not constraints.get('low_budget'):
            merged_prefer_expensive = merged_prefer_expensive or bool(pc.get('prefer_expensive_essences'))
        if not constraints.get('reset_budget') and not budget_answer:
            if pc.get('budget_max_fcfa'):
                merged_budget = pc['budget_max_fcfa']
                merged_budget_non_precise = False
            elif pc.get('budget_non_precise'):
                merged_budget_non_precise = True
            if not merged_low_budget and pc.get('low_budget'):
                merged_low_budget = True
            if pc.get('reset_budget'):
                merged_reset_budget = True
                merged_budget = 0
                merged_budget_non_precise = False
                merged_low_budget = False
        if not merged_ml and pc.get('quantite_demandee_ml'):
            merged_ml = pc['quantite_demandee_ml']
        if not merged_genre and pc.get('genre'):
            merged_genre = pc['genre']
        if not merged_intensite and pc.get('intensite'):
            merged_intensite = pc['intensite']
        if not merged_nombre_essences and pc.get('nombre_essences'):
            merged_nombre_essences = pc['nombre_essences']
        for ex in pc.get('exclusions') or []:
            if ex not in merged_exclusions:
                merged_exclusions.append(ex)

    merged_constraints = {
        'budget_max_fcfa': merged_budget,
        'budget_non_precise': merged_budget_non_precise,
        'reset_budget': merged_reset_budget,
        'prefer_largest_flacon': merged_prefer_largest,
        'prefer_expensive_essences': merged_prefer_expensive,
        'quantite_demandee_ml': merged_ml,
        'genre': merged_genre,
        'intensite': merged_intensite,
        'exclusions': merged_exclusions,
        'low_budget': merged_low_budget,
        'nombre_essences': merged_nombre_essences,
        'excluded_parfum_ids': constraints.get('excluded_parfum_ids', []),
        'excluded_essence_ids': constraints.get('excluded_essence_ids', []),
        'excluded_accessoire_ids': constraints.get('excluded_accessoire_ids', []),
        'excluded_diffuseur_ids': constraints.get('excluded_diffuseur_ids', []),
        'avoid_category_fallback': constraints.get('avoid_category_fallback', False),
    }

    previous_combined = ' '.join(reversed(relevant_prev_texts[:2])) if relevant_prev_texts else ''
    prev_norm = normalize_text(previous_combined)

    if intent == 'affinement':
        if 'diffuseur' in prev_norm or 'diffuser' in prev_norm:
            intent = 'diffuseur'
        elif 'accessoire' in prev_norm or 'accessory' in prev_norm:
            intent = 'accessoire'
        elif any(k in prev_norm for k in ('existant', 'deja fait', 'pret a l emploi', 'ready made', 'existing')):
            intent = 'parfum_existant'
        else:
            intent = 'parfum_sur_mesure'

    if is_short_followup:
        return f"{previous_combined} {prompt}", intent, merged_constraints

    return prompt, intent, merged_constraints


def _answer_composition_question(
    prompt: str,
    history: list[dict] | None,
    lang: str,
    prenom: str = '',
    lexicon: dict | None = None,
    saved_proposals: list[dict] | None = None,
) -> dict | None:
    norm = normalize_text(prompt)
    requested_count = extraire_contraintes(prompt).get('nombre_essences')
    asks_to_blend = bool(
        requested_count
        and any(cue in norm for cue in ('melanger', 'mixer', 'combiner', 'blend', 'accord'))
    )
    asks_why_single_essence = _is_why_single_essence_question(prompt)
    if not asks_why_single_essence and not asks_to_blend:
        return None

    formula = _latest_custom_formula(history, saved_proposals)
    custom_meta = formula[1] if formula else None

    if asks_to_blend:
        if custom_meta:
            saved = custom_meta.get('_lia_saved_proposal')
            original_prompt = custom_meta.get('_lia_request_prompt')
            if not original_prompt and isinstance(saved, dict):
                original_prompt = saved.get('_lia_request_prompt')
            if not original_prompt and history:
                original_prompt = next(
                    (item.get('content') for item in reversed(history) if item.get('role') == 'user'),
                    '',
                )
            if original_prompt:
                constraints = extraire_contraintes(original_prompt)
                constraints['nombre_essences'] = requested_count
                response = _compose_custom_perfume(
                    prompt=original_prompt,
                    constraints=constraints,
                    lexicon=lexicon or {},
                    lang=lang,
                    prenom=prenom,
                )
                if response.get('flacon_id') and response.get('essences_pre_faites'):
                    prefix = 'Oui, bien sûr. ' if lang == 'fr' else 'Yes, of course. '
                    response['message'] = prefix + response['message']
                return response

        message = (
            f"Oui, je peux mélanger {requested_count} essences. Donne-moi les notes que tu aimes ou le nom de la création à modifier."
            if lang == 'fr'
            else f"Yes, I can blend {requested_count} essences. Tell me which notes you like or which creation you want me to adjust."
        )
        return _build_empty_response(message)

    if not custom_meta:
        msg = (
            "Une formule peut contenir une seule essence si c’est celle qui correspond le mieux à la demande, "
            "mais ce n’est pas obligatoire : on peut aussi créer un accord de plusieurs essences. "
            "Je n’ai pas le détail de la composition dont tu parles dans ce fil; renvoie-la-moi et je pourrai t’expliquer ce choix précisément."
            if lang == 'fr'
            else "A formula can use one essence when it best matches the request, but that is not a requirement; "
            "it can also blend several essences. I cannot see the composition you mean in this conversation, "
            "so share it with me and I can explain that specific choice."
        )
        return _build_empty_response(msg)

    essences = custom_meta.get('essences_pre_faites') or []
    if len(essences) != 1:
        return None

    flacon_ml = int(custom_meta.get('quantite_demandee_ml') or 0)
    if not flacon_ml:
        from catalogue.models import Flacon

        flacon = Flacon.objects.filter(id=custom_meta.get('flacon_id'), actif=True).only('contenance_ml').first()
        if flacon:
            flacon_ml = int(flacon.contenance_ml)

    essence_ml = round(float(essences[0].get('quantite_ml') or 0), 2)
    base_ml = round(flacon_ml - essence_ml, 2) if flacon_ml else 0
    prefix = f"{prenom}, " if prenom else ''
    if lang == 'fr':
        msg = (
            f"{prefix}tu as raison, je n’ai pas répondu à ta question. J’ai retenu une seule essence "
            "au lieu de construire un accord avec plusieurs : ce n’est pas une obligation, c’est le choix "
            "fait par ma recommandation. "
        )
        if flacon_ml and essence_ml and base_ml >= 0:
            essence_label = f"{essence_ml:g}".replace('.', ',')
            base_label = f"{base_ml:g}".replace('.', ',')
            msg += (
                f"Dans le flacon de {flacon_ml} ml proposé, elle représente {essence_label} ml "
                f"(45 %); les {base_label} ml restants sont la base Numba. "
            )
        msg += "Je peux refaire la formule avec plusieurs essences complémentaires si tu préfères."
    else:
        msg = (
            f"{prefix}you are right; I did not answer your question. I chose one essence instead of "
            "building a blend, but that is not a requirement. "
        )
        if flacon_ml and essence_ml and base_ml >= 0:
            msg += (
                f"In the {flacon_ml} ml bottle I suggested, it makes up {essence_ml:g} ml; "
                f"the remaining {base_ml:g} ml is the Numba base. "
            )
        msg += "I can redo the formula with several complementary essences if you prefer."
    return _build_empty_response(msg)


def _is_olfactory_compatibility_question(
    prompt: str,
    history: list[dict] | None = None,
) -> bool:
    norm = normalize_text(prompt)
    if any(
        cue in norm
        for cue in (
            'concurrence entre', 'concurrence des odeurs', 'concurrencer',
            'se font concurrence', 'se concurrencer', 'vont ensemble', 'va ensemble',
            'vont bien ensemble', 'va bien ensemble', 'bien ensemble',
            's accordent', 'se marient bien', 'bon accord',
            'compatible', 'compatibilite', 'accord entre', 'harmonie entre',
            'se melanger', 'se melangent', 'se battre', 'se dominer', 'dominer',
            'trop fortes ensemble', 'trop fort ensemble', 'clash', 'overpower',
            'compete with each other', 'work well together', 'compatible together',
            'blend well', 'clash with',
        )
    ):
        return True

    if _is_custom_formula_intensity_question(prompt) and _latest_custom_formula(history):
        return True

    last_assistant = next(
        (item for item in reversed(history or []) if item.get('role') == 'assistant'),
        None,
    )
    pending = ((last_assistant or {}).get('metadata') or {}).get('_lia_pending_question') or {}
    if pending.get('type') != 'olfactory_formula_choice':
        return False
    return _pending_formula_choice_referenced(prompt, pending)


def _pending_formula_choice_index(prompt: str, pending: dict) -> int | None:
    """Reconnaît un numéro, un nom partiel ou une faute légère dans un choix de formule."""
    options = pending.get('choices') or []
    norm = normalize_text(prompt)
    numeric = re.fullmatch(r'\s*(?:la\s+)?(\d+)(?:e|eme|er|ere)?\s*', norm)
    if numeric:
        index = int(numeric.group(1)) - 1
        return index if 0 <= index < len(options) else None

    ordinal_words = {
        'premiere': 0, 'premier': 0, 'first': 0,
        'deuxieme': 1, 'second': 1, 'seconde': 1, 'secondly': 1,
        'troisieme': 2, 'third': 2,
    }
    for cue, index in ordinal_words.items():
        if re.search(rf'\b{cue}\b', norm):
            return index if index < len(options) else None

    matching_indices = []
    for index, option in enumerate(options):
        if any(_name_mentioned_with_typo(prompt, name) for name in option.get('names', [])):
            matching_indices.append(index)
    return matching_indices[0] if len(matching_indices) == 1 else None


def _pending_formula_choice_referenced(prompt: str, pending: dict) -> bool:
    if _pending_formula_choice_index(prompt, pending) is not None:
        return True
    return any(
        _name_mentioned_with_typo(prompt, name)
        for option in (pending.get('choices') or [])
        for name in option.get('names', [])
    )


def _name_mentioned_with_typo(text: str, name: str) -> bool:
    """Repère un nom complet, un mot distinctif du nom ou une faute de frappe proche."""
    norm_text = normalize_text(text)
    norm_name = normalize_text(name)
    if not norm_text or not norm_name:
        return False
    if norm_name in norm_text:
        return True
    text_tokens = [token for token in norm_text.split() if len(token) >= 4]
    name_tokens = [token for token in norm_name.split() if len(token) >= 4]
    for name_token in name_tokens:
        if name_token in text_tokens:
            return True
        if any(
            len(text_token) >= 5
            and len(name_token) >= 5
            and abs(len(text_token) - len(name_token)) <= 2
            and SequenceMatcher(None, text_token, name_token).ratio() >= 0.80
            for text_token in text_tokens
        ):
            return True
    return False


def _has_current_product_signal(
    prompt: str,
    constraints: dict | None = None,
    history: list[dict] | None = None,
) -> bool:
    norm = normalize_text(prompt)
    words = set(norm.split())
    product_words = {
        'parfum', 'parfums', 'perfume', 'perfumes', 'essence', 'essences',
        'flacon', 'diffuseur', 'diffuseurs', 'accessoire', 'accessoires',
        'huile', 'huiles', 'senteur', 'senteurs', 'odeur', 'odeurs',
        'baccarat', 'vanille', 'vanilla', 'oud', 'musc', 'musk', 'ambre',
        'amber', 'jasmin', 'rose',
        'prix', 'combien', 'cout', 'coût', 'stock', 'disponible',
        'composition', 'compatible', 'compatibilite', 'accord',
        'tenir', 'longtemps', 'note', 'notes',
        'blend', 'melanger', 'melange', 'mixture',
        'boise', 'floral', 'fruite', 'frais', 'sucre', 'doux', 'douce',
        'fort', 'forte', 'intense', 'leger', 'legere', 'masculin',
        'feminin', 'mixte', 'soir', 'jour', 'maison', 'voiture',
        'boutique', 'commande', 'commandes', 'panier', 'livraison',
        'paiement', 'payer', 'site', 'adresse', 'horaire', 'horaires',
        'telephone', 'contact', 'produit', 'produits', 'product', 'products',
        'propose', 'proposes', 'recommande', 'cadeau', 'cadeaux',
        'surprise', 'acheter', 'achat', 'vente', 'vendez', 'vendre',
        'montre', 'montres', 'watch', 'watches',
        'situe', 'situee', 'located', 'location',
    }
    constraints = constraints or {}
    return bool(
        words & product_words
        or _explicit_product_intent(prompt)
        or _is_olfactory_compatibility_question(prompt)
        or _is_composition_blend_request(prompt)
        or _is_affirmative_followup(norm)
        or _detect_proposal_recall(prompt)
        or _is_proposal_feedback(prompt, history=history)
        or any(constraints.get(key) for key in (
            'budget_max_fcfa', 'budget_non_precise', 'quantite_demandee_ml',
            'genre', 'intensite', 'exclusions', 'occasion',
        ))
    )


def _is_off_scope_personal_message(prompt: str) -> bool:
    norm = normalize_text(prompt)
    return (
        not _has_current_product_signal(prompt)
        and any(cue in norm for cue in (
            'jai faim', 'j ai faim', 'faim', 'hungry',
            'jai soif', 'j ai soif', 'soif', 'thirsty',
            'je m ennuie', 'ennuie', 'i am bored', 'im bored',
            'je suis fatigue', 'fatigue', 'tired', 'je suis triste', 'triste',
            'i feel sad', 'it is hot', 'il fait chaud',
            'manger', 'mange', 'eat', 'eating', 'cuisiner', 'cooking',
            'football', 'soccer', 'basketball', 'musique', 'music',
            'dormir', 'sommeil', 'sleep', 'voyager', 'travel',
            'film', 'movie', 'devoirs', 'homework',
        ))
    )


def _out_of_context_reply(lang: str, prenom: str = '') -> str:
    appel = f" {prenom}" if prenom else ''
    if lang == 'fr':
        return (
            f"Cette demande est hors du contexte de Numba AI{appel}. "
            "Je peux vous aider avec les parfums, les essences, les diffuseurs, "
            "les accessoires et les services de la boutique."
        )
    return (
        f"That request is outside Numba AI's scope{appel}. "
        "I can help with the store's perfumes, essences, diffusers, accessories, and services."
    )


def _is_clear_topic_switch(
    prompt: str,
    history: list[dict] | None = None,
    constraints: dict | None = None,
) -> bool:
    """Détecte un changement de sujet explicite sans traiter l'inconnu comme hors-sujet."""
    if _has_current_product_signal(prompt, constraints, history):
        return False
    norm = normalize_text(prompt)
    if not norm:
        return False
    if _is_off_scope_personal_message(prompt):
        return True
    explicit_topic_switch_cues = (
        'autre sujet',
        'changeons de sujet',
        'changer de sujet',
        'rien a voir avec la boutique',
        'sans rapport avec la boutique',
        'parlons plutot de',
        'parlons d autre chose',
        'unrelated to the store',
        'change the subject',
        'different topic',
        'something unrelated',
    )
    if any(cue in norm for cue in explicit_topic_switch_cues):
        return True
    is_correction = _is_user_correction_or_dissatisfaction(prompt)
    asks_standalone_why = norm.startswith(('pourquoi ', 'why ')) and '?' in prompt
    if is_correction and not asks_standalone_why:
        return False

    last_assistant = next(
        (item for item in reversed(history or []) if item.get('role') == 'assistant'),
        None,
    )
    pending = ((last_assistant or {}).get('metadata') or {}).get('_lia_pending_question') or {}
    if pending.get('type') == 'olfactory_formula_choice':
        if _pending_formula_choice_referenced(prompt, pending):
            return False

    last_assistant_text = normalize_text((last_assistant or {}).get('content') or '')
    if (
        last_assistant
        and '?' in (last_assistant.get('content') or '')
        and '?' not in prompt
        and len(norm.split()) <= 4
        and not _is_off_scope_personal_message(prompt)
    ):
        # Les réponses brèves non marquées comme changement de sujet restent
        # attachées à la question précédente.
        return False
    if (
        last_assistant
        and '?' in (last_assistant.get('content') or '')
        and norm in {'non', 'no'}
        and any(cue in last_assistant_text for cue in (
            'parfum', 'essence', 'flacon', 'diffuseur', 'accessoire',
            'budget', 'prix', 'combien', 'contenance', 'format',
        ))
    ):
        return False

    # Une formulation inconnue peut rester liée à la boutique ou demander une
    # réponse générale. Seuls les changements de sujet identifiés ci-dessus
    # coupent le contexte.
    return False


def _select_custom_formula_for_compatibility(
    prompt: str,
    history: list[dict] | None,
    saved_proposals: list[dict] | None,
    lang: str,
) -> tuple[dict, dict] | dict | None:
    """Choisit la formule visée, ou prépare une clarification si plusieurs restent possibles."""
    last_assistant = next(
        (item for item in reversed(history or []) if item.get('role') == 'assistant'),
        None,
    )
    pending = ((last_assistant or {}).get('metadata') or {}).get('_lia_pending_question') or {}
    if pending.get('type') == 'olfactory_formula_choice':
        options = pending.get('choices') or []
        selected_index = _pending_formula_choice_index(prompt, pending)

        if selected_index is not None and 0 <= selected_index < len(options):
            option = options[selected_index]
            metadata = option.get('metadata') or {}
            return ({
                'message': last_assistant or {},
                'metadata': metadata,
                'essence_lines': metadata.get('essences_pre_faites') or [],
                'ids': [
                    str(item.get('id') if isinstance(item, dict) else item)
                    for item in (metadata.get('essences_pre_faites') or [])
                    if (item.get('id') if isinstance(item, dict) else item)
                ],
                'names': option.get('names') or [],
            }, {})

        choices = [
            f"{index}) {' et '.join(option.get('names') or [])}"
            for index, option in enumerate(options, start=1)
        ]
        retry_text = (
            f"Je n'ai pas réussi à reconnaître ta réponse. Tu peux répondre par le numéro "
            f"ou citer une essence de la formule, même avec une petite faute : {' ; '.join(choices)}."
            if lang == 'fr'
            else f"I could not match that answer. Reply with the number or name an essence "
            f"in the formula, even with a small typo: {'; '.join(choices)}."
        )
        return {
            'message': retry_text,
            '_lia_pending_question': pending,
        }

    source_messages = list(saved_proposals or []) + list(history or [])
    formulas = []
    seen_signatures = set()
    all_essence_ids = set()

    for message in source_messages:
        if message.get('role') != 'assistant':
            continue
        kind, metadata = _extract_saved_proposal_from_assistant_msg(message)
        if kind != 'custom' or not metadata:
            continue
        stored = metadata.get('_lia_saved_proposal')
        merged = {**(stored if isinstance(stored, dict) else {}), **metadata}
        essence_lines = merged.get('essences_pre_faites') or []
        ids = [
            str(item.get('id') if isinstance(item, dict) else item)
            for item in essence_lines
            if (item.get('id') if isinstance(item, dict) else item)
        ]
        all_essence_ids.update(ids)
        quantities = tuple(sorted(
            (str(item.get('id')), str(item.get('quantite_ml') or ''))
            for item in essence_lines if isinstance(item, dict) and item.get('id')
        ))
        signature = (str(merged.get('flacon_id') or ''), quantities or tuple(sorted(ids)))
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        formulas.append({
            'message': message,
            'metadata': merged,
            'essence_lines': essence_lines,
            'ids': ids,
            'names': [],
        })

    if not formulas:
        return None

    from catalogue.models import Essence

    database_names = {
        str(item.id): item.nom
        for item in Essence.objects.filter(id__in=all_essence_ids).only('id', 'nom')
    }
    for formula in formulas:
        snapshot = (formula['metadata'].get('snapshot') or {})
        snapshot_essences = snapshot.get('essences_pre_faites') or []
        snapshot_names = [
            item.get('nom') or item.get('name')
            for item in snapshot_essences if isinstance(item, dict)
        ]
        formula['names'] = list(dict.fromkeys(
            name for name in [
                *snapshot_names,
                *(database_names.get(essence_id) for essence_id in formula['ids']),
            ] if name
        ))

    norm = normalize_text(prompt)
    # Un nom d'essence cité explicitement désigne la formule qui le contient.
    named_matches = []
    for formula in formulas:
        name_match = any(_name_mentioned_with_typo(prompt, name) for name in formula['names'])
        if name_match:
            named_matches.append(formula)
    if len(named_matches) == 1:
        return named_matches[0], {}
    if len(named_matches) > 1:
        formulas_to_clarify = named_matches
    else:
        # Une contenance précise peut identifier une création parmi plusieurs.
        volume_match = re.search(r'\b(\d{2,3})\s*ml\b', norm)
        if volume_match:
            target_volume = int(volume_match.group(1))
            volume_matches = [
                formula for formula in formulas
                if int(formula['metadata'].get('quantite_demandee_ml') or 0) == target_volume
            ]
            if len(volume_matches) == 1:
                return volume_matches[0], {}
            formulas_to_clarify = volume_matches if len(volume_matches) > 1 else []
        else:
            formulas_to_clarify = []

        if not formulas_to_clarify:
            wants_first = any(cue in norm for cue in ('premiere formule', 'premiere composition', 'au debut', 'the first formula'))
            wants_previous = any(cue in norm for cue in ('formule precedente', 'composition precedente', 'celle d avant', 'previous formula', 'earlier formula'))
            wants_latest = any(cue in norm for cue in ('derniere formule', 'derniere composition', 'formule la plus recente', 'latest formula'))
            if wants_first:
                return formulas[0], {}
            if wants_previous and len(formulas) >= 2:
                return formulas[-2], {}
            if wants_latest:
                return formulas[-1], {}

            last_assistant = next(
                (item for item in reversed(history or []) if item.get('role') == 'assistant'),
                None,
            )
            last_kind = _extract_saved_proposal_from_assistant_msg(last_assistant or {})[0]
            if len(formulas) == 1 or last_kind == 'custom':
                return formulas[-1], {}
            formulas_to_clarify = formulas[-3:]

    choices = []
    for index, formula in enumerate(formulas_to_clarify, start=1):
        names = ' et '.join(formula['names']) or ('essences non nommées' if lang == 'fr' else 'unnamed essences')
        volume = formula['metadata'].get('quantite_demandee_ml')
        volume_text = f" ({volume} ml)" if volume else ''
        choices.append(f"{index}) {names}{volume_text}")
    if lang == 'fr':
        question = (
            f"Je retrouve plusieurs formules possibles : {' ; '.join(choices)}. "
            "Tu parles de laquelle ?"
        )
    else:
        question = (
            f"I found several possible formulas: {'; '.join(choices)}. "
            "Which one do you mean?"
        )
    pending_choices = []
    for formula in formulas_to_clarify:
        metadata = formula['metadata']
        pending_choices.append({
            'names': formula['names'],
            'metadata': {
                'flacon_id': metadata.get('flacon_id') or 0,
                'quantite_demandee_ml': metadata.get('quantite_demandee_ml') or 0,
                'budget_max_fcfa': metadata.get('budget_max_fcfa') or 0,
                'essences_pre_faites': formula['essence_lines'],
            },
        })
    return {
        'message': question,
        '_lia_pending_question': {
            'type': 'olfactory_formula_choice',
            'question': question,
            'choices': pending_choices,
        },
    }


def _answer_olfactory_compatibility_question(
    prompt: str,
    history: list[dict] | None,
    lang: str,
    prenom: str = '',
    lexicon: dict | None = None,
    saved_proposals: list[dict] | None = None,
) -> dict | None:
    """Analyse prudemment l'accord d'une formule précédente avec les données catalogue."""
    if not _is_olfactory_compatibility_question(prompt, history):
        return None

    selected_formula = _select_custom_formula_for_compatibility(
        prompt, history, saved_proposals, lang
    )
    if isinstance(selected_formula, dict) and 'message' in selected_formula:
        response = _build_empty_response(selected_formula['message'])
        if selected_formula.get('_lia_pending_question'):
            response['_lia_pending_question'] = selected_formula['_lia_pending_question']
        return response
    if not selected_formula:
        message = (
            "Je peux vérifier l’accord, mais je ne retrouve pas la composition sur mesure concernée dans cette conversation. Peux-tu me renvoyer les noms des essences ?"
            if lang == 'fr'
            else "I can check how the blend fits together, but I cannot find the custom formula in this conversation. Could you share the essence names?"
        )
        return _build_empty_response(message)

    formula, _ = selected_formula
    metadata = formula['metadata']
    essence_lines = metadata.get('essences_pre_faites') or []
    essence_ids = [
        item.get('id') if isinstance(item, dict) else item
        for item in essence_lines
    ]
    essence_ids = [item for item in essence_ids if item]
    quantities = {
        str(item.get('id')): item.get('quantite_ml')
        for item in essence_lines if isinstance(item, dict) and item.get('id')
    }
    if not essence_ids:
        return _build_empty_response(
            "Je ne retrouve pas les essences de cette formule dans son historique. Peux-tu me renvoyer la composition ?"
            if lang == 'fr'
            else "I cannot retrieve the essences in that formula from its saved details. Could you share the formula again?"
        )

    from catalogue.models import Essence

    found_essences = list(
        Essence.objects.filter(id__in=essence_ids, actif=True)
        .prefetch_related('tags_associes__tag')
    )
    by_id = {str(item.id): item for item in found_essences}
    essences = [by_id[str(item)] for item in essence_ids if str(item) in by_id]
    missing_ids = [str(item) for item in essence_ids if str(item) not in by_id]
    if not essences:
        return _build_empty_response(
            "Je ne peux pas vérifier cette formule : les fiches de ses essences ne sont plus disponibles dans le catalogue."
            if lang == 'fr'
            else "I cannot check this formula because its essence records are no longer available in the catalog."
        )

    family_terms = {
        'boisé': ('bois', 'boisé', 'oud', 'santal', 'cèdre', 'vétiver', 'patchouli', 'ébène'),
        'floral': ('rose', 'jasmin', 'iris', 'pivoine', 'tubéreuse', 'ylang', 'magnolia', 'violette'),
        'frais': ('frais', 'fraîche', 'citron', 'bergamote', 'menthe', 'mandarine', 'pamplemousse', 'néroli', 'agrumes', 'aquatique', 'marin'),
        'épicé': ('safran', 'cannelle', 'cardamome', 'poivre', 'gingembre', 'muscade', 'girofle'),
        'fruité': ('pêche', 'framboise', 'fraise', 'cerise', 'mangue', 'ananas', 'poire', 'cassis', 'pomme'),
        'gourmand': ('vanille', 'caramel', 'praliné', 'tonka', 'miel', 'chocolat', 'sucré'),
        'ambré/oriental': ('ambre', 'benjoin', 'labdanum'),
        'propre/musqué': ('musc', 'musqué', 'propre'),
        'cuiré': ('cuir', 'tabac', 'fumé'),
    }
    profiles = []
    missing_notes = []
    for essence in essences:
        note_parts = [
            getattr(essence, 'notes_tete', ''),
            getattr(essence, 'notes_coeur', ''),
            getattr(essence, 'notes_fond', ''),
            getattr(essence, 'description_ia', ''),
            getattr(essence, 'description', ''),
        ]
        tags = []
        for tag_associe in essence.tags_associes.all():
            tag = getattr(tag_associe, 'tag', None)
            if tag:
                tags.extend([getattr(tag, 'nom', ''), getattr(tag_associe, 'valeur', '')])
        note_text = ' '.join(str(part) for part in [*note_parts, *tags] if part).strip()
        note_norm = normalize_text(note_text)
        note_words = set(note_norm.split())
        families = []
        for family, family_notes in family_terms.items():
            terms = {normalize_text(term) for term in family_notes}
            if any(
                term and (term in note_words or (len(term.split()) > 1 and term in note_norm))
                for term in terms
            ):
                families.append(family)
        has_notes = any(str(part).strip() for part in note_parts[:3]) or bool(tags)
        if not has_notes:
            missing_notes.append(essence.nom)
        profiles.append({
            'nom': essence.nom,
            'notes': [str(part).strip() for part in note_parts[:3] if str(part).strip()],
            'families': families,
            'intensite': essence.intensite,
            'quantite': quantities.get(str(essence.id)),
        })

    prefix = f"{prenom}, " if prenom else ''
    names = ' et '.join(profile['nom'] for profile in profiles)
    if _is_custom_formula_intensity_question(prompt):
        intensity_details = [
            f"{profile['nom']} : intensité {profile['intensite'] or 'non renseignée'}"
            for profile in profiles
        ]
        if lang == 'fr':
            message = (
                f"{prefix}je vérifie la formule proposée ({names}). "
                f"Les fiches indiquent {' ; '.join(intensity_details)}. "
                "Cela peut donner un résultat marqué si une essence est intense, mais ces indications ne permettent pas de prédire exactement l’odeur du mélange. "
                "Je ne vais donc pas te garantir qu’il sera doux ou trop fort sans essai réel."
            )
        else:
            message = (
                f"{prefix}I checked the suggested formula ({names}). "
                f"The records list {'; '.join(intensity_details)}. "
                "That may make the result pronounced, but these labels cannot predict the exact smell of the blend. "
                "I cannot guarantee whether it will feel soft or too strong without a real test."
            )
        if not prenom:
            message = message[0].upper() + message[1:]
        return _build_empty_response(message)

    details = []
    for profile in profiles:
        family_text = ', '.join(profile['families']) or ('famille non renseignée' if lang == 'fr' else 'family not recorded')
        notes_text = ', '.join(profile['notes'])
        if lang == 'fr':
            details.append(f"{profile['nom']} ({family_text}{'; notes : ' + notes_text if notes_text else ''})")
        else:
            details.append(f"{profile['nom']} ({family_text}{'; notes: ' + notes_text if notes_text else ''})")

    if len(profiles) < 2:
        conclusion = (
            "Je ne peux pas comparer les essences : une seule fiche de la formule est actuellement disponible."
            if lang == 'fr'
            else "I cannot compare the essences because only one formula record is currently available."
        )
    elif missing_notes or missing_ids or not any(profile['families'] for profile in profiles):
        conclusion = (
            "Les fiches ne donnent pas assez d’informations olfactives pour conclure si les odeurs risquent de se dominer. Je préfère te le signaler plutôt que d’inventer une compatibilité."
            if lang == 'fr'
            else "The records do not contain enough scent information to tell whether one aroma may overpower another. I would rather say so than invent a compatibility judgment."
        )
    else:
        common_families = set(profiles[0]['families'])
        all_families = set()
        for profile in profiles:
            common_families &= set(profile['families'])
            all_families.update(profile['families'])
        if common_families:
            family_text = ', '.join(sorted(common_families))
            conclusion = (
                f"Sur le papier, les fiches montrent un terrain commun {family_text}, ce qui peut donner de la continuité à l’accord. Les autres notes apportent du contraste ; cela ne permet pas de garantir le résultat une fois mélangé."
                if lang == 'fr'
                else f"On paper, the records show a shared {family_text} profile, which can give the blend continuity. The other notes add contrast; this cannot guarantee the result once blended."
            )
        else:
            family_text = ', '.join(sorted(all_families))
            conclusion = (
                f"Sur le papier, les fiches décrivent des familles différentes ({family_text}). Cela indique un contraste, pas nécessairement une incompatibilité ; seul un essai du mélange permettrait d’en juger le résultat réel."
                if lang == 'fr'
                else f"On paper, the records describe different families ({family_text}). That suggests contrast, not necessarily incompatibility; only testing the blend can establish its actual result."
            )

    if lang == 'fr':
        message = (
            f"{prefix}j’ai retrouvé la formule {names} et vérifié les fiches en base. "
            f"Profils enregistrés : {' ; '.join(details)}. {conclusion}"
        )
    else:
        message = (
            f"{prefix}I found the {names} formula and checked its catalog records. "
            f"Recorded profiles: {'; '.join(details)}. {conclusion}"
        )
    if not prenom:
        message = message[0].upper() + message[1:]
    return _build_empty_response(message)


def recommander_local(
    prompt_utilisateur: str,
    history: list[dict] | None = None,
    client_info: dict | None = None,
    resume: str | None = None,
    saved_proposals: list[dict] | None = None,
    conversation_state: dict | None = None,
) -> dict:
    """
    Point d'entrée principal du modèle local Lia.
    Retourne exactement le dictionnaire JSON attendu par `demander_recommandation_ia`.
    """
    model_data = get_loaded_model()
    clf = LiaNaiveBayesIntentClassifier.from_dict(model_data.get('classifier', {}))
    lexicon = model_data.get('olfactory_lexicon', {})
    faq_list = model_data.get('faq_responses', [])

    lang = detecter_langue(prompt_utilisateur)
    prenom = ((client_info or {}).get('prenom') or '').strip()
    last_assistant_record = next(
        (item for item in reversed(history or []) if item.get('role') == 'assistant'),
        None,
    )
    if conversation_state and not last_assistant_record:
        # Reconstitue le dernier tour utile si l'historique a été élagué.
        pending = conversation_state.get('pending_question')
        if pending:
            last_assistant_record = {
                'role': 'assistant',
                'content': pending.get('question', ''),
                'metadata': {'_lia_pending_question': pending},
            }
            history = list(history or []) + [last_assistant_record]
    pending_question = (
        ((last_assistant_record or {}).get('metadata') or {}).get('_lia_pending_question') or {}
    )
    pending_direction_active = pending_question.get('type') == 'rejected_proposal_waiting_direction'

    if _is_cancel_or_change_subject_request(prompt_utilisateur):
        return _cancel_proposal_response(lang)
    if _is_off_scope_personal_message(prompt_utilisateur):
        return _build_empty_response(_out_of_context_reply(lang, prenom))

    fact_recall = _answer_conversation_fact_recall(
        prompt_utilisateur, history, saved_proposals, lang
    )
    if fact_recall is not None:
        return fact_recall

    explicit_intent_current = _explicit_product_intent(prompt_utilisateur)
    rejected_categories = _explicitly_rejected_product_categories(prompt_utilisateur)
    category_labels = {
        'parfum': 'de parfums' if lang == 'fr' else 'perfumes',
        'diffuseur': 'de diffuseurs' if lang == 'fr' else 'diffusers',
        'accessoire': 'd’accessoires' if lang == 'fr' else 'accessories',
    }
    if (
        rejected_categories
        and not explicit_intent_current
        and not _has_positive_request_after_correction(prompt_utilisateur)
    ):
        rejected_label = ', '.join(category_labels[item] for item in sorted(rejected_categories))
        return _rejected_proposal_direction_response(rejected_categories, lang, rejected_label)

    latest_proposal = _latest_saved_feedback_proposal(history, saved_proposals)
    if (
        not pending_direction_active
        and latest_proposal
        and _is_unrequested_proposal_correction(prompt_utilisateur)
        and not explicit_intent_current
        and not _has_positive_request_after_correction(prompt_utilisateur)
    ):
        proposal_category = {
            'custom': 'parfum',
            'offer_custom': 'parfum',
            'parfum_existant': 'parfum',
            'accessoire': 'accessoire',
            'diffuseur': 'diffuseur',
        }.get(latest_proposal[1])
        if proposal_category:
            return _rejected_proposal_direction_response(
                {proposal_category}, lang, category_labels[proposal_category]
            )
    constraints = extraire_contraintes(prompt_utilisateur)
    raw_intent, confidence, _ = clf.predict(prompt_utilisateur)
    intent_preview = _apply_intent_guardrails(
        prompt_utilisateur, raw_intent, confidence, constraints
    )
    pending_formula_reference = (
        pending_question.get('type') == 'olfactory_formula_choice'
        and _pending_formula_choice_referenced(prompt_utilisateur, pending_question)
    )
    topic_switch = _is_clear_topic_switch(
        prompt_utilisateur, history, constraints=constraints
    )
    if pending_direction_active and not explicit_intent_current:
        rejected = set(pending_question.get('rejected_categories') or [])
        current_has_store_signal = _has_current_product_signal(
            prompt_utilisateur, constraints, history
        )
        is_vague_rejection = (
            _is_unrequested_proposal_correction(prompt_utilisateur)
            or _is_proposal_feedback(prompt_utilisateur, history, saved_proposals)
            or _is_alternative_proposal_request(prompt_utilisateur)
        )
        if topic_switch and '?' in prompt_utilisateur:
            return _build_empty_response(_out_of_context_reply(lang, prenom))
        if topic_switch or is_vague_rejection or not current_has_store_signal:
            return _rejected_proposal_direction_response(
                rejected, lang,
                ', '.join(category_labels[item] for item in sorted(rejected) if item in category_labels),
            )
    if topic_switch and intent_preview not in {'salutation', 'remerciement'}:
        return _build_empty_response(_out_of_context_reply(lang, prenom))
    pending_product_context = None
    normalized_pending_reply = normalize_text(prompt_utilisateur)
    if (
        not topic_switch
        and not pending_direction_active
        and not pending_formula_reference
        and not _is_pure_greeting_message(prompt_utilisateur)
        and not _is_user_correction_or_dissatisfaction(prompt_utilisateur)
        and not _explicit_product_intent(prompt_utilisateur)
        and normalized_pending_reply not in {'merci', 'merci beaucoup', 'thanks', 'thank you', 'thank you very much'}
    ):
        pending_product_context = _pending_product_question_context(history, prompt_utilisateur)

    # Un refus d'une proposition catalogue déclenche une nouvelle recherche
    # dans la même catégorie, en excluant ce qui vient d'être proposé.
    feedback_proposal = None if pending_direction_active else (
        _latest_saved_feedback_proposal(history, saved_proposals)
        if _is_proposal_feedback(prompt_utilisateur, history, saved_proposals)
        else None
    )
    feedback_intents = {
        'custom': 'parfum_sur_mesure',
        'offer_custom': 'parfum_sur_mesure',
        'parfum_existant': 'parfum_existant',
        'accessoire': 'accessoire',
        'diffuseur': 'diffuseur',
    }
    feedback_kind = feedback_proposal[1] if feedback_proposal else ''
    feedback_metadata = feedback_proposal[2] if feedback_proposal else {}
    feedback_intent = feedback_intents.get(feedback_kind)
    effective_feedback_prompt = prompt_utilisateur
    if feedback_proposal:
        proposal_message = feedback_proposal[0]
        effective_feedback_prompt = (
            feedback_metadata.get('_lia_request_prompt')
            or (proposal_message.get('metadata') or {}).get('_lia_request_prompt')
            or prompt_utilisateur
        )
        # Les anciennes conversations ne contiennent pas toujours le prompt
        # dans les métadonnées; retrouver alors le dernier message client avant
        # la réponse enregistrée.
        if effective_feedback_prompt == prompt_utilisateur and history:
            try:
                proposal_index = next(
                    idx for idx in range(len(history) - 1, -1, -1)
                    if history[idx].get('role') == 'assistant'
                    and history[idx].get('metadata') == proposal_message.get('metadata')
                )
                effective_feedback_prompt = next(
                    (item.get('content') for item in reversed(history[:proposal_index])
                     if item.get('role') == 'user' and item.get('content')),
                    prompt_utilisateur,
                )
            except StopIteration:
                pass
        for key, value in extraire_contraintes(effective_feedback_prompt).items():
            if value not in (None, '', [], 0, False) and not constraints.get(key):
                constraints[key] = value
        if feedback_metadata.get('budget_max_fcfa'):
            constraints['budget_max_fcfa'] = feedback_metadata['budget_max_fcfa']
        feedback_norm = normalize_text(prompt_utilisateur)
        if any(cue in feedback_norm for cue in ('trop cher', 'trop chere', 'too expensive', 'not worth the price')):
            constraints['low_budget'] = True
            constraints['prefer_expensive_essences'] = False
        if feedback_kind == 'parfum_existant':
            ids = feedback_metadata.get('parfums_existants_recommandes') or []
            constraints['excluded_parfum_ids'] = [
                item.get('id') if isinstance(item, dict) else item for item in ids
            ]
        elif feedback_kind == 'diffuseur':
            ids = feedback_metadata.get('diffuseurs') or []
            constraints['excluded_diffuseur_ids'] = [
                item.get('id') if isinstance(item, dict) else item for item in ids
            ]
        elif feedback_kind == 'accessoire':
            ids = feedback_metadata.get('accessoires') or []
            constraints['excluded_accessoire_ids'] = [
                item.get('id') if isinstance(item, dict) else item for item in ids
            ]
        elif feedback_kind == 'custom':
            constraints['avoid_category_fallback'] = True
            ids = feedback_metadata.get('essences_pre_faites') or []
            constraints['excluded_essence_ids'] = [
                item.get('id') if isinstance(item, dict) else item for item in ids
            ]

    # Une correction explicite prime sur les propositions archivées du fil.
    correction_intent = (
        _explicit_product_intent(prompt_utilisateur)
        if _is_user_correction_or_dissatisfaction(prompt_utilisateur)
        else None
    )
    correction_sans_categorie = (
        _is_user_correction_or_dissatisfaction(prompt_utilisateur)
        and correction_intent is None
        and not feedback_proposal
        and not pending_formula_reference
        and not topic_switch
    )

    normalized_current = normalize_text(prompt_utilisateur)
    last_assistant_message = next(
        (m.get('content', '') for m in reversed(history or []) if m.get('role') == 'assistant'),
        '',
    )
    if normalized_current in {'non', 'no'} and last_assistant_message:
        last_norm = normalize_text(last_assistant_message)
        if any(cue in last_norm for cue in ('diffuseur', 'parfum', 'accessoire', 'essence', 'souhaitez vous', 'voulez vous')):
            latest = _latest_saved_feedback_proposal(history, saved_proposals)
            category = {
                'custom': 'parfum',
                'offer_custom': 'parfum',
                'parfum_existant': 'parfum',
                'accessoire': 'accessoire',
                'diffuseur': 'diffuseur',
            }.get(latest[1]) if latest else None
            rejected = {category} if category else set()
            labels = {
                'parfum': 'de parfums' if lang == 'fr' else 'perfumes',
                'diffuseur': 'de diffuseurs' if lang == 'fr' else 'diffusers',
                'accessoire': 'd’accessoires' if lang == 'fr' else 'accessories',
            }
            return _rejected_proposal_direction_response(
                rejected, lang, labels.get(category, '')
            )

    if _is_social_wellbeing_answer(prompt_utilisateur, history):
        norm_prompt = normalize_text(prompt_utilisateur)
        asks_activity = any(cue in norm_prompt for cue in (
            'tu fais quoi', 'que fais tu', 'tu fait quoi',
            'what are you doing', 'what do you do',
        ))
        if lang == 'fr' and asks_activity:
            message = (
                f"Ravie que tu ailles bien{', ' + prenom if prenom else ''} ! "
                "Aujourd’hui, je suis là pour discuter avec toi et t’aider si tu cherches quelque chose à la boutique."
            )
        elif lang == 'fr':
            message = (
                f"Ravie que tu ailles bien{', ' + prenom if prenom else ''} ! "
                "Qu’est-ce qui te ferait plaisir aujourd’hui ?"
            )
        else:
            message = (
                "I am glad you are doing well! I am here to chat and help if you are looking for something from the store."
                if asks_activity
                else "I am glad you are doing well! What would you like to talk about today?"
            )
        return _build_empty_response(message)

    rationale_answer = _answer_composition_rationale(
        prompt_utilisateur,
        history,
        lang,
        prenom,
        saved_proposals=saved_proposals,
    )
    if rationale_answer is not None:
        return rationale_answer

    compatibility_answer = None if topic_switch else _answer_olfactory_compatibility_question(
        prompt_utilisateur,
        history,
        lang,
        prenom,
        lexicon=lexicon,
        saved_proposals=saved_proposals,
    )
    if compatibility_answer is not None:
        return compatibility_answer

    composition_answer = None if topic_switch else _answer_composition_question(
        prompt_utilisateur,
        history,
        lang,
        prenom,
        lexicon=lexicon,
        saved_proposals=saved_proposals,
    )
    if composition_answer is not None:
        return composition_answer

    if correction_sans_categorie:
        message = (
            'Désolée, j’ai mal compris. Tu cherchais un parfum sur mesure, un parfum déjà préparé, un diffuseur ou un accessoire ?'
            if lang == 'fr'
            else 'Sorry, I misunderstood. Were you looking for a custom perfume, a ready-made perfume, a diffuser, or an accessory?'
        )
        return _build_empty_response(message)

    feedback_answer = None if feedback_proposal else _answer_proposal_feedback(
        prompt_utilisateur,
        history,
        saved_proposals,
        lang,
        prenom,
    )
    if feedback_answer is not None and not correction_sans_categorie:
        return feedback_answer

    intent = feedback_intent or correction_intent or intent_preview
    if (
        _references_previous_perfume(prompt_utilisateur)
        and _contextual_perfume_from_history(
            prompt_utilisateur, history, saved_proposals
        )
    ):
        intent = 'avis_produit'
    explicit_intent = _explicit_product_intent(prompt_utilisateur)
    if explicit_intent and not feedback_proposal and intent not in ('comparaison', 'avis_produit', 'aide_concept', 'salutation', 'remerciement'):
        intent = explicit_intent

    recalled_response = None if correction_intent else _resolve_recalled_proposal(
        prompt_utilisateur,
        history,
        constraints,
        lexicon,
        lang,
        prenom,
        saved_proposals=saved_proposals,
    )
    if recalled_response is not None:
        return recalled_response

    if topic_switch or pending_direction_active:
        effective_prompt = prompt_utilisateur
    else:
        effective_prompt, intent, constraints = _enrich_query_from_context(
            effective_feedback_prompt, intent, constraints, history, resume
        )
    if pending_product_context:
        pending_intent, previous_request_texts = pending_product_context
        intent = pending_intent
        effective_prompt = ' '.join([*previous_request_texts, prompt_utilisateur]).strip()
        # Les réponses successives (budget, contenance, notes, quantité) sont
        # fusionnées avec la demande initiale avant la recherche catalogue.
        for key, value in extraire_contraintes(effective_prompt).items():
            if value not in (None, '', [], 0, False) and not constraints.get(key):
                constraints[key] = value

    normalized_prompt = normalize_text(prompt_utilisateur)
    if (
        not history
        and not resume
        and re.fullmatch(r'\d+(?:\s+\d+)*(?:\s*(?:fcfa|xaf|francs?))?', normalized_prompt)
    ):
        msg = (
            f"Je vois le montant « {prompt_utilisateur.strip()} ». Est-ce votre budget maximal en FCFA, "
            "et cherchez-vous un parfum prêt à l'emploi, une création sur mesure ou autre chose ?"
            if lang == 'fr'
            else f"I see the amount “{prompt_utilisateur.strip()}”. Is this your maximum budget in FCFA, "
            "and are you looking for a ready-made perfume, a custom creation, or something else?"
        )
        return _build_empty_response(msg)

    if constraints.get('budget_non_precise'):
        msg = (
            f"Quel est votre budget maximal en FCFA{' ' + prenom if prenom else ''} ?"
            if lang == 'fr'
            else f"What is your maximum budget in FCFA{' ' + prenom if prenom else ''}?"
        )
        return _build_empty_response(msg)

    logger.info(
        f"[LIA LOCAL] lang={lang} raw_intent={raw_intent}({confidence:.2f}) -> intent={intent}, "
        f"constraints={constraints}"
    )

    # 1. Salutations
    if intent == 'salutation':
        msg = (
            f"Bonjour{' ' + prenom if prenom else ''} ! Je suis Numba AI, ravie de discuter avec toi. Comment puis-je t’aider aujourd’hui ?"
            if lang == 'fr'
            else f"Hello{' ' + prenom if prenom else ''}! I am Numba AI. Nice to hear from you; what can I help you with today?"
        )
        return _build_empty_response(msg)

    # 1bis. Discussion simple / hors-vente sans recommandation produit
    if intent == 'discussion_generale':
        return _build_empty_response(_generer_reponse_discussion(prompt_utilisateur, lang, prenom))

    # 2. Remerciements / Au revoir
    if intent == 'remerciement':
        msg = (
            f"Avec grand plaisir{' ' + prenom if prenom else ''} ! Je reste à votre entière disposition si vous souhaitez découvrir d'autres fragrances."
            if lang == 'fr'
            else f"You are very welcome{' ' + prenom if prenom else ''}! I am always here if you would like to explore other fragrances."
        )
        return _build_empty_response(msg)

    # 3. Questions d'aide / FAQ boutique
    if intent == 'aide_concept':
        faq_answer = _match_faq(prompt_utilisateur, faq_list, lang)
        if faq_answer:
            return _build_empty_response(
                f"{prenom + ', ' if prenom else ''}{faq_answer[0].lower() + faq_answer[1:] if prenom else faq_answer}"
            )
        # Fallback concept si aucune FAQ spécifique ne matche
        msg = (
            "Je peux vous créer un parfum sur-mesure adapté à votre budget et vos notes préférées, ou vous proposer nos parfums prêts à l'emploi, diffuseurs et accessoires."
            if lang == 'fr'
            else "I can craft a bespoke perfume tailored to your budget and favorite notes, or recommend our ready-to-wear perfumes, diffusers, and accessories."
        )
        return _build_empty_response(msg)

    # 3bis. Comparaison entre deux essences ou deux parfums
    if intent == 'comparaison':
        return _comparer_produits(prompt_utilisateur, lexicon, lang, prenom)

    # 3ter. Avis détaillé sur un produit spécifique
    if intent == 'avis_produit':
        return _donner_avis_produit(
            prompt_utilisateur,
            lexicon,
            lang,
            prenom,
            history=history,
            saved_proposals=saved_proposals,
        )

    budget = constraints.get('budget_max_fcfa') or 0
    wanted_ml = constraints.get('quantite_demandee_ml') or 0

    # 4. Parfums existants prêts à l'emploi (explicitement demandés)
    if intent == 'parfum_existant':
        excluded_ids = {str(item) for item in constraints.get('excluded_parfum_ids', [])}
        candidates = [
            candidate
            for candidate in _build_parfum_candidates(budget_max=budget)
            if str(candidate['id']) not in excluded_ids
        ]
        if wanted_ml > 0:
            exact_ml = [c for c in candidates if c['contenance_ml'] == wanted_ml]
            if exact_ml:
                candidates = exact_ml
        ranked = _score_catalogue_candidates(effective_prompt, candidates, constraints, lexicon)[:3]
        if ranked:
            noms = ', '.join(p['nom'] for p in ranked)
            msg = (
                (
                    f"{prenom + ', je comprends. ' if prenom else 'Je comprends. '}"
                    f"J’ai écarté les références précédentes et vérifié le catalogue. Voici d’autres parfums prêts à l'emploi : {noms}."
                    if feedback_proposal
                    else f"{prenom + ', voici' if prenom else 'Voici'} nos parfums prêts à l'emploi sélectionnés pour vous : {noms}."
                )
                if lang == 'fr'
                else f"{prenom + ', here' if prenom else 'Here'} are our ready-to-wear perfumes selected for you: {noms}."
            )
            return {
                'message': msg,
                'quantite_demandee_ml': wanted_ml,
                'budget_max_fcfa': budget,
                'flacon_id': 0,
                'essences_pre_faites': [],
                'ingredients_sur_mesure': [],
                'parfums_existants_recommandes': [p['id'] for p in ranked],
                'accessoires': [],
                'diffuseurs': [],
            }
        msg = (
            (
                "J’ai vérifié les autres parfums prêts à l'emploi en stock, mais je n’ai pas trouvé d’autre référence correspondant à tes critères. "
                "Veux-tu que j’élargisse la recherche ?"
                if excluded_ids
                else "Aucun parfum prêt à l'emploi en stock ne correspond exactement à ce budget pour le moment, souhaitez-vous que je vous compose une création sur-mesure ?"
            )
            if lang == 'fr'
            else (
                "I will stick to ready-to-wear perfumes and exclude the ones I already suggested. "
                "I could not find another match just now. Would you like me to broaden the selection?"
                if excluded_ids
                else "No ready-to-wear perfume in stock currently matches this budget; would you like me to craft a custom fragrance instead?"
            )
        )
        return {
            'message': msg,
            'quantite_demandee_ml': wanted_ml,
            'budget_max_fcfa': budget,
            'flacon_id': 0,
            'essences_pre_faites': [],
            'ingredients_sur_mesure': [],
            'parfums_existants_recommandes': [],
            'accessoires': [],
            'diffuseurs': [],
        }

    # 5. Accessoires et Diffuseurs
    if intent in ('accessoire', 'diffuseur'):
        acc_candidates, diff_candidates = _build_accessory_and_diffuser_candidates(budget_max=budget)
        if intent == 'diffuseur':
            excluded_ids = {str(item) for item in constraints.get('excluded_diffuseur_ids', [])}
            if excluded_ids:
                diff_candidates = [item for item in diff_candidates if str(item['id']) not in excluded_ids]
            ranked_diff = _score_catalogue_candidates(effective_prompt, diff_candidates, constraints, lexicon)[:3]
            if ranked_diff:
                noms = ', '.join(d['nom'] for d in ranked_diff)
                msg = (
                    (
                        f"{prenom + ', je comprends. ' if prenom else 'Je comprends. '}Voici d’autres diffuseurs vérifiés dans notre catalogue : {noms}."
                        if feedback_proposal
                        else f"{prenom + ', voici' if prenom else 'Voici'} nos diffuseurs d'ambiance recommandés pour vous : {noms}."
                    )
                    if lang == 'fr'
                    else f"{prenom + ', here' if prenom else 'Here'} are our recommended scent diffusers for you: {noms}."
                )
                return {
                    'message': msg,
                    'quantite_demandee_ml': 0,
                    'budget_max_fcfa': budget,
                    'flacon_id': 0,
                    'essences_pre_faites': [],
                    'ingredients_sur_mesure': [],
                    'parfums_existants_recommandes': [],
                    'accessoires': [],
                    'diffuseurs': [d['id'] for d in ranked_diff],
                }
        else:
            excluded_ids = {str(item) for item in constraints.get('excluded_accessoire_ids', [])}
            if excluded_ids:
                acc_candidates = [item for item in acc_candidates if str(item['id']) not in excluded_ids]
            ranked_acc = _score_catalogue_candidates(effective_prompt, acc_candidates, constraints, lexicon)[:3]
            if ranked_acc:
                noms = ', '.join(a['nom'] for a in ranked_acc)
                msg = (
                    (
                        f"{prenom + ', je comprends. ' if prenom else 'Je comprends. '}Voici d’autres accessoires vérifiés dans notre catalogue : {noms}."
                        if feedback_proposal
                        else f"{prenom + ', voici' if prenom else 'Voici'} les accessoires adaptés à votre demande : {noms}."
                    )
                    if lang == 'fr'
                    else f"{prenom + ', here' if prenom else 'Here'} are the accessories matching your request: {noms}."
                )
                return {
                    'message': msg,
                    'quantite_demandee_ml': 0,
                    'budget_max_fcfa': budget,
                    'flacon_id': 0,
                    'essences_pre_faites': [],
                    'ingredients_sur_mesure': [],
                    'parfums_existants_recommandes': [],
                    'accessoires': [a['id'] for a in ranked_acc],
                    'diffuseurs': [],
                }

        msg = (
            "Nous n'avons malheureusement aucun article disponible en stock correspondant à cette recherche pour le moment."
            if lang == 'fr'
            else "Unfortunately, we have no available item in stock matching this request right now."
        )
        return {
            'message': msg,
            'quantite_demandee_ml': 0,
            'budget_max_fcfa': budget,
            'flacon_id': 0,
            'essences_pre_faites': [],
            'ingredients_sur_mesure': [],
            'parfums_existants_recommandes': [],
            'accessoires': [],
            'diffuseurs': [],
        }

    # 6. Par défaut (parfum_sur_mesure, cadeau_decouverte, affinement) :
    #    Création sur-mesure prioritaire selon la règle métier Accessoires Exclusifs
    custom_response = _compose_custom_perfume(
        prompt=effective_prompt,
        constraints=constraints,
        lexicon=lexicon,
        lang=lang,
        prenom=prenom,
    )
    if feedback_proposal and custom_response.get('flacon_id') and custom_response.get('essences_pre_faites'):
        prefix = 'D’accord, j’ai écarté les essences précédentes et vérifié les stocks. Voici une autre composition. ' if lang == 'fr' else 'I excluded the previous essences and checked current stock. Here is another blend. '
        custom_response['message'] = prefix + custom_response['message']
    return custom_response


def generer_resume_local(messages_recents: list[dict], resume_existant: str = '') -> str:
    """Génère un résumé factuel structuré localement sans appel API externe."""
    if not messages_recents:
        return resume_existant or ''

    user_msgs = [m['content'].strip() for m in messages_recents if m.get('role') == 'user' and m.get('content')]
    assistant_msgs = [m['content'].strip() for m in messages_recents if m.get('role') == 'assistant' and m.get('content')]

    combined_user = ' '.join(user_msgs[-4:])
    constraints = extraire_contraintes(combined_user)

    parts = []
    if user_msgs:
        parts.append(f"Demandes récentes du client : {' | '.join(user_msgs[-3:])[:250]}")
    pref_bits = []
    if constraints.get('genre'):
        pref_bits.append(f"genre {constraints['genre']}")
    if constraints.get('intensite'):
        pref_bits.append(f"intensité {constraints['intensite']}")
    if constraints.get('quantite_demandee_ml'):
        pref_bits.append(f"contenance {constraints['quantite_demandee_ml']} ml")
    if constraints.get('budget_max_fcfa'):
        pref_bits.append(f"budget max {constraints['budget_max_fcfa']} FCFA")
    if pref_bits:
        parts.append(f"Préférences détectées : {', '.join(pref_bits)}")
    if assistant_msgs:
        parts.append(f"Dernière recommandation : {assistant_msgs[-1][:200]}")

    return '. '.join(parts) if parts else (resume_existant or '')

# Ventes en gros

Ce document décrit la configuration, les prix, le panier, le passage de commande, les droits et les réponses de l’API.

## Règles métier

- **Parfums** : le minimum de gros par défaut est de 10 unités au total, tous parfums confondus.
- **Huiles préconditionnées** : on utilise les formats déjà présents dans `ProduitFiniEssence`. Le minimum par défaut est de 36 flacons, soit 3 douzaines, tous parfums d’essence, tailles et formats confondus.
- **Essences en vrac** : l’admin crée des formats propres à chaque essence (par exemple 1 L ou 5 L). Le minimum par défaut est de 5 000 ml au total.
- Ces trois minimums et l’autorisation de mélanger achats simples et gros sont modifiables par l’admin.
- Les lignes de gros utilisent le prix standard tant qu’aucun palier ne s’applique. Un palier est choisi selon la quantité de cette référence, puis multiplié par la quantité. Le total est recalculé automatiquement dans le panier.
- Un prix de gros configuré doit respecter le coût d’achat connu et la marge minimale (20 % par défaut). Il faut donc renseigner le prix d’achat du parfum ou le coût d’achat des lots d’essence.
- Le code promo s’applique aux achats simples du panier. Les prix des lignes de gros sont déjà dégressifs et ne reçoivent pas une remise de code promo supplémentaire. Le total de commande reprend le même calcul que le panier.
- Les minimums sont contrôlés lors du passage en commande et portent sur les quantités de gros, pas sur les achats simples.

## Base et droits

Les endpoints catalogue ci-dessous sont sous `/api/v1/shop/`.

Les modifications de configuration, formats et paliers demandent un utilisateur authentifié avec `is_staff=True` (admin Django). Les serveuses, clients et boutiques ne peuvent pas créer, modifier ou supprimer ces paramètres. Les `GET` non sensibles sont publics.

Les endpoints d’ajout au panier et de calcul sont publics pour permettre l’achat. Ils ne donnent accès qu’au panier anonyme de la session ou au panier du compte connecté, selon le fonctionnement existant de l’API panier.

Pour consulter les produits en mode gros, le front envoie `X-Vente-Type: gros` et `vente_gros=true` sur les GET de parfums et de produits finis d’essence (ex. `GET /api/v1/shop/parfums/?vente_gros=true`). Sans l’en-tête, une requête de catalogue avec `vente_gros=true` ne retourne aucun produit. Les GET des formats d’essence en vrac et des paliers, ainsi que le calcul du prix gros, exigent également `X-Vente-Type: gros`.

Pour ajouter une ligne en gros, le front envoie aussi `X-Vente-Type: gros` : l’ajout d’un parfum ou d’une huile conditionnée doit en plus contenir `"vente_gros": true`; l’ajout d’un format d’essence est toujours une vente en gros. Un ajout sans l’en-tête est refusé avec `400`. Cette valeur indique le contexte de navigation du front; elle ne remplace pas l’authentification.

## Configuration globale

### Lire les règles

`GET /api/v1/shop/gros/configuration/` — public.

Réponse `200` :

```json
{
  "minimum_parfums": 10,
  "minimum_huiles": 36,
  "minimum_essences_ml": 5000,
  "autoriser_panier_mixte": false,
  "date_modification": "2026-12-16T12:00:00Z"
}
```

### Modifier les règles

`PATCH /api/v1/shop/gros/configuration/` — admin seulement. Tous les champs sont facultatifs dans un PATCH.

```json
{
  "minimum_parfums": 12,
  "minimum_huiles": 48,
  "minimum_essences_ml": 10000,
  "autoriser_panier_mixte": true
}
```

Réponse `200` : l’objet de configuration complet, avec les valeurs enregistrées. Le format `minimum_essences_ml` est en millilitres : `5000` signifie 5 L. `minimum_huiles` compte des flacons, pas des douzaines.

## Formats d’essence en vrac

### Lister les formats actifs

`GET /api/v1/shop/gros/formats-essence/` — public avec l’en-tête `X-Vente-Type: gros`. Filtres facultatifs : `?essence=ID` et `?actif=true`.

### Créer un format

`POST /api/v1/shop/gros/formats-essence/` — admin seulement.

Champs requis : `essence`, `volume_ml`, `prix_unitaire`. `nom`, `marge_minimale_pct` et `actif` sont facultatifs.

```json
{
  "essence": 7,
  "nom": "Bidon 5 L",
  "volume_ml": 5000,
  "prix_unitaire": "80000.00",
  "marge_minimale_pct": "20.00",
  "actif": true
}
```

Réponse `201` :

```json
{
  "id": 4,
  "essence": 7,
  "essence_nom": "NUMBA - Essence de Rose",
  "nom": "Bidon 5 L",
  "volume_ml": 5000,
  "prix_unitaire": "80000.00",
  "marge_minimale_pct": "20.00",
  "stock_disponible_ml": "12000.00",
  "actif": true,
  "date_creation": "2026-12-16T12:00:00Z"
}
```

Le format est refusé si l’essence n’a pas assez de stock pour remplir au moins un contenant, si son coût d’achat n’est pas renseigné ou si le prix passe sous la marge minimale.

### Modifier ou désactiver un format

`PATCH /api/v1/shop/gros/formats-essence/4/` — admin seulement. Tous les champs sont facultatifs.

```json
{"prix_unitaire": "85000.00", "actif": false}
```

Réponse `200` : le format actualisé. `DELETE /api/v1/shop/gros/formats-essence/4/` supprime un format s’il n’est pas conservé par des lignes de panier ou des commandes.

## Paliers de prix dégressifs

Les paliers peuvent concerner un parfum (`parfum`), un format d’huile déjà enregistré (`huile`) ou un format d’essence en vrac (`format_essence`).

### Lister les paliers d’un produit

`GET /api/v1/shop/gros/paliers/?type_produit=parfum&produit_id=12` — public. Les deux filtres sont nécessaires pour obtenir les paliers publics d’un produit.

### Ajouter un palier

`POST /api/v1/shop/gros/paliers/` — admin seulement.

Champs requis : `type_produit`, `produit_id`, `quantite_min`, `prix_unitaire`. `marge_minimale_pct` et `actif` sont facultatifs.

```json
{
  "type_produit": "parfum",
  "produit_id": 12,
  "quantite_min": 10,
  "prix_unitaire": "10500.00",
  "marge_minimale_pct": "20.00",
  "actif": true
}
```

Réponse `201` :

```json
{
  "id": 21,
  "type_produit": "parfum",
  "produit_id": 12,
  "type_produit_detail": "parfum",
  "produit_nom": "Parfum Exemple - 10000.00 FCFA",
  "quantite_min": 10,
  "prix_unitaire": "10500.00",
  "marge_minimale_pct": "20.00",
  "actif": true,
  "date_creation": "2026-12-16T12:00:00Z"
}
```

Chaque produit ne peut avoir qu’un seul palier pour une même quantité minimale. Les prix doivent être décroissants ou égaux lorsque les seuils de quantité augmentent. La suppression et la modification sont réservées à l’admin : `PATCH /api/v1/shop/gros/paliers/21/` et `DELETE /api/v1/shop/gros/paliers/21/`.

Pour une huile, `produit_id` est l’ID d’un format existant dans `GET /api/v1/shop/produits-essence/`. Pour un format d’essence, c’est l’ID renvoyé par `/gros/formats-essence/`.

Les formats déjà enregistrés pour les huiles restent gérés sur `/api/v1/shop/produits-essence/`. Leur lecture est publique ; leur création, modification et suppression sont réservées à l’admin. Les champs d’écriture sont ceux du produit fini d’essence : `essence`, `taille_ml`, `prix`, avec `prix_promotionnel` et `actif` facultatifs. Ces formats existants servent ensuite de cible aux paliers `type_produit: "huile"`.

## Calcul public d’un prix

`POST /api/v1/shop/gros/calculer/` — public. Tous les champs sont requis.

En-tête requis : `X-Vente-Type: gros`.

```json
{
  "type_produit": "parfum",
  "produit_id": 12,
  "quantite": 10
}
```

Valeurs possibles pour `type_produit` : `parfum`, `huile`, `format_essence`.

Réponse `200` :

```json
{
  "type_produit": "parfum",
  "produit_id": 12,
  "produit": "Parfum Exemple - 10000.00 FCFA",
  "quantite": 10,
  "quantite_min_palier": 10,
  "prix_unitaire": "10500.00",
  "prix_unitaire_standard": "12000.00",
  "total": "105000.00",
  "economie": "15000.00",
  "stock_disponible": 30,
  "minimum_commande_gros": 10,
  "unite_minimum": "unites",
  "minimum_atteint_pour_ce_produit": true
}
```

Pour un format d’essence, la quantité est un nombre de contenants et le minimum global est vérifié en ml. Cette réponse calcule une référence donnée ; le minimum final peut être atteint en combinant plusieurs produits de la même famille dans le panier. Le passage en commande valide le total réel du panier.

## Panier et achat

Le client ajoute un parfum en gros avec l’endpoint déjà existant :

`POST /api/v1/orders/panier/ajouter/parfum/`

En-tête requis : `X-Vente-Type: gros`.

```json
{"parfum_id": 12, "quantite": 10, "vente_gros": true}
```

`vente_gros` est facultatif et vaut `false` par défaut. Pour une huile déjà conditionnée, utiliser :

`POST /api/v1/orders/panier/ajouter/produit-fini-essence/`

En-tête requis : `X-Vente-Type: gros`.

```json
{"produit_fini_essence_id": 8, "quantite": 36, "vente_gros": true}
```

Pour une essence en vrac, utiliser :

`POST /api/v1/orders/panier/ajouter/format-gros-essence/`

En-tête requis : `X-Vente-Type: gros`.

```json
{"format_gros_id": 4, "quantite": 1}
```

Dans ces payloads, `panier_id` est facultatif : la session ou le compte détermine le panier. Les réponses sont `200` et retournent le panier recalculé, ses lignes, sous-total, remise, total et les règles publiques de vente en gros.

Extrait de réponse `200` après ajout de 10 parfums :

```json
{
  "id": 123,
  "code_promo_applique": "",
  "remise_montant": "0.00",
  "sous_total": "105000.00",
  "frais_livraison": "0.00",
  "total": "105000.00",
  "statut": "actif",
  "lignes_parfums": [
    {
      "id": 5,
      "parfum": 12,
      "nom": "Parfum Exemple",
      "inspire_de": "",
      "image": null,
      "contenance_ml": 100,
      "quantite": 10,
      "vente_gros": true,
      "prix_unitaire_snapshot": "10500.00",
      "sous_total": "105000.00"
    }
  ],
  "lignes_formats_gros_essence": [],
  "configuration_vente_gros": {
    "autoriser_panier_mixte": false,
    "minimum_parfums": 10,
    "minimum_huiles": 36,
    "minimum_essences_ml": 5000
  }
}
```

Quand `autoriser_panier_mixte` est `false`, l’API refuse d’ajouter un achat simple à un panier contenant déjà du gros, et inversement. Quand la valeur est `true`, les deux types d’achat peuvent cohabiter. Cette règle est également vérifiée au passage de commande.

Le client peut changer la quantité d’une ligne via `PATCH /api/v1/orders/panier/ligne/{type_ligne}/{ligne_id}/` avec `{"quantite": 12}`. Les types concernés sont `parfum`, `produit-fini-essence` et `format-gros-essence`. Le prix du palier et le total sont recalculés.

Un code promo s’applique via `POST /api/v1/orders/panier/appliquer-promo/` avec `{"code_promo":"CODE","panier_id":123}` (`panier_id` facultatif). Le panier retourné détaille `sous_total`, `remise_montant` et `total`. Les lignes de gros restent au prix de leur palier ; la remise est calculée sur le sous-total des achats simples. Le passage en commande utilise les mêmes lignes et les mêmes montants.

Pour finaliser, le client appelle `POST /api/v1/orders/commandes/passer/`. `livraison_nom_complet` et `livraison_telephone` sont facultatifs dans le schéma et peuvent être remplis depuis le compte ; pour une commande invitée, il est recommandé de les fournir. Les minimums et la règle du panier mixte sont validés avant création de commande. Une violation renvoie `400` avec `minimums_vente_gros` ou `panier` indiquant la règle à corriger.

Champs disponibles pour ce POST : `panier_id`, `livraison_nom_complet`, `livraison_quartier`, `livraison_ville`, `livraison_telephone`, `note_client` et `client_telephone`. Ils sont facultatifs selon le schéma actuel ; `panier_id` est utile pour un panier invité, et les coordonnées de livraison sont nécessaires pour traiter la livraison. Réponse `201` : la commande enregistrée avec ses montants et ses lignes (`lignes_parfums`, `lignes_produit_fini_essence`, `lignes_formats_gros_essence`, etc.). Les lignes contiennent les prix unitaires figés au moment de l’achat.

Exemple de réponse d’erreur `400` si le client tente de commander 20 huiles alors que le minimum est 36 :

```json
{
  "minimums_vente_gros": {
    "huiles": "Minimum de gros : 36 flacons au total, tous formats et toutes huiles confondus; panier actuel : 20."
  }
}
```

## Erreurs usuelles

- `401/403` sur un POST/PATCH/DELETE de configuration, format ou palier : l’appelant n’est pas admin (`is_staff`).
- `400` sur un palier : prix sous le plancher de marge, coût d’achat manquant, palier dupliqué ou prix plus élevé pour une quantité plus grande.
- `400` au passage de commande : quantité minimale de gros non atteinte, stock insuffisant ou panier mixte désactivé.
- `404` sur le calcul : le produit est inexistant ou inactif.
- `409` sur le calcul : le coût d’achat a changé et le prix de gros enregistré n’assure plus la marge configurée.

## Déploiement

Après publication du code, appliquer les migrations :

```bash
python manage.py migrate
```

Les seuils initiaux sont appliqués automatiquement : 10 parfums, 36 huiles, 5 000 ml d’essence et panier mixte désactivé. L’admin peut ensuite les modifier depuis `PATCH /api/v1/shop/gros/configuration/` ou dans l’admin Django.

## Filtrer les commandes et les résultats du gros

La liste `GET /api/v1/orders/commandes/` accepte le paramètre facultatif `vente_gros` :

- `?vente_gros=true` : commandes ayant au moins une ligne en gros (parfum, huile ou format d’essence en gros). Une commande mixte apparaît aussi dans ce résultat.
- `?vente_gros=false` : commandes ne contenant aucune vente en gros.
- `?vente_gros=tous` ou paramètre omis : toutes les commandes.

Exemple : `GET /api/v1/orders/commandes/?vente_gros=true&statut_paiement=payé`. Les filtres déjà disponibles (statuts, nom et recherche) restent combinables. L’accès aux commandes reste limité par les permissions et le périmètre du compte connecté.

Le rapport financier `GET /api/v1/orders/commandes/statistiques-benefices/` est réservé à un administrateur (`IsAuthenticated` + `is_staff`). Il accepte `type_vente` :

- `?type_vente=toutes` (défaut) : rapport complet de l’entreprise.
- `?type_vente=gros` : uniquement les lignes en gros, réparties entre `parfums_gros`, `huiles_gros` et `essences_gros`.

Ce paramètre se combine avec `date_debut`, `date_fin`, `statut`, et `statut_paiement` (payé par défaut). En mode gros, `nb_commandes` compte les commandes ayant au moins une ligne en gros ; les agrégats de chiffre d’affaires, coûts, bénéfice et quantités ne retiennent que ces lignes. Ainsi, les lignes de détail d’une commande mixte ne sont pas attribuées au gros. Les montants s’appuient sur les prix et coûts historisés de chaque ligne.

Exemple de réponse en mode gros :

```json
{
  "filtres_appliques": {
    "statut_commande": "tous",
    "statut_paiement": "payé",
    "date_debut": null,
    "date_fin": null,
    "type_vente": "gros"
  },
  "nb_commandes": 4,
  "totaux": {
    "chiffre_affaires": "325000.00",
    "cout_total": "190000.00",
    "benefice_net": "135000.00"
  },
  "par_categorie": {
    "parfums_gros": {"nb_lignes": 2, "quantite": 20, "chiffre_affaires": "200000.00", "cout_total": "120000.00", "benefice": "80000.00"},
    "huiles_gros": {"nb_lignes": 1, "quantite": 36, "chiffre_affaires": "90000.00", "cout_total": "50000.00", "benefice": "40000.00"},
    "essences_gros": {"nb_lignes": 1, "quantite": 5, "chiffre_affaires": "35000.00", "cout_total": "20000.00", "benefice": "15000.00"}
  }
}
```

Les nombres ci-dessus illustrent la structure de réponse. Les données réelles suivent les lignes des commandes correspondant aux filtres.

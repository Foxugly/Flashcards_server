# Flashcards — design (phase 1 : gestion du contenu)

Date : 2026-12-06 · Statut : à valider par Renaud

## 1. Intention

Une app de **flashcards multilingues** pour apprendre le **règlement du water-polo** (projet
« Reglement WP »). Le contenu est rédigé et traduit par le **owner** d'une collection et ses
**modérateurs**. Plus tard, des **joueurs** (anonymes ou connectés) s'entraîneront sur les cartes
publiées.

La phase 1 sert à **constituer le contenu** : lister les cartes, leurs traductions, leurs
illustrations, et savoir qui a changé quoi.

### Objectifs (phase 1)
- Gérer des **collections** multilingues (FR, NL, EN par défaut) contenant des flashcards.
- Éditer une carte dans toutes ses langues, avec son image et ses réponses (une ou plusieurs bonnes).
- Voir d'un coup d'œil ce qui manque : traductions, image, validation.
- **Journaliser toute modification**, consultable en lecture seule par le owner et les modérateurs
  de la collection.

### Hors périmètre (phases suivantes)
- L'interface **joueur** (anonyme ou connecté), scores, progression, répétition espacée.
- L'**import** du contenu déjà produit dans claude.ai (on le fera plus tard ; le modèle de données
  doit le rendre simple : codes lisibles, champs traduits, réponses ordonnées).
- La traduction automatique.

### Anti-objectifs (échec même si « ça marche »)
- Un changement de contenu **non tracé**, ou un journal **modifiable** (même par un superadmin
  depuis l'appli ou l'admin Django).
- Un modérateur qui voit ou modifie une collection dont il n'est pas membre.
- Un écart avec les standards de la flotte (SSM, systemd durci, `/health/`, Sentry, CI Postgres en
  étapes, Dependabot, branche `main` protégée, Optimus UI).

## 2. Approches envisagées

| | Approche | Pour | Contre |
|---|---|---|---|
| **A (retenue)** | `Flashcards_server` (Django/DRF) + `Flashcards_frontend` (Angular 22 + Optimus) | standard de la flotte ; le futur mode joueur est une SPA, on la construit une fois ; API réutilisable pour l'import | deux repos, plus de mise en place |
| B | Un seul Django rendu serveur (comme Chronos / foxChess) | plus rapide pour un back-office | le mode joueur imposerait une 2ᵉ techno plus tard |
| C | L'admin Django comme back-office | presque gratuit | permissions par collection, édition côte à côte des langues et journal lecture seule mal adaptés |

Renaud a validé A (« GO » après la proposition `Flashcards_server` + `Flashcards_frontend`).

## 3. Rôles et droits (décidés avec Renaud)

| Rôle | Portée | Droits |
|---|---|---|
| **Superadmin** (Renaud) | tout | crée les collections et désigne leur owner ; voit tout |
| **Owner** | sa collection | tout ce que fait un modérateur + gère modérateurs, catégories, langues, réglages de la collection |
| **Modérateur** | **par collection** | crée / modifie / archive les cartes : textes, images, réponses, catégorie, niveau, **`validated` et `active`** ; lit le journal de la collection |
| Joueur | — | phase ultérieure |

- Les modérateurs sont nommés **par collection** (décision Renaud).
- `validated` et `active` : modifiables par **owner et modérateurs** (décision Renaud).
- Personne ne modifie ni n'efface le journal.

## 4. Modèle de données

Traductions via **django-parler** (comme QuizOnline). Une langue de la collection peut manquer sur
une carte : c'est signalé, pas bloquant à l'édition.

- **Collection** — `slug`, `code_prefix` (ex. `WP`), `languages` (liste ordonnée, défaut
  `["fr","nl","en"]`, la 1ʳᵉ = langue de référence), `max_level` (défaut 3), traduits : `name`,
  `description`.
- **CollectionMember** — `collection`, `user`, `role` (`owner` | `moderator`) ; unique
  (`collection`, `user`) ; exactement un owner par collection.
- **Category** — `collection`, `sort_order`, traduit : `name`. Gérée par le owner.
- **Flashcard** —
  - `id` technique + **`code`** lisible, **unique dans la collection**, attribué automatiquement
    (`WP-001`, `WP-002`…), jamais réutilisé, modifiable par le owner (pour l'import / les renvois
    au règlement) ;
  - `category` (FK, même collection), `level` (1…`max_level`) ;
  - `image` facultative (une seule, commune à toutes les langues) ;
  - `active` (défaut `false`), `validated` (défaut `false`) ; **`active` ⇒ `validated`**
    (contrainte en base `CHECK (NOT active OR validated)` + refus explicite dans l'API) ;
  - `archived_at` (archivage au lieu d'une suppression) ;
  - traduits : `title`, `content` ;
  - `created_at`, `updated_at`, `created_by`, `updated_by`.
- **Answer** — `flashcard`, `is_correct`, `sort_order`, traduit : `text`. Une carte valide a
  **au moins une bonne réponse** ; plusieurs bonnes réponses sont permises.
- **ChangeLog** (voir §5).

## 5. Journal des modifications

Une ligne par **champ modifié** :
`at`, `actor`, `collection`, `flashcard` (+ `flashcard_code` figé, pour rester lisible après
archivage), `object_type` (`flashcard` | `answer` | `category` | `collection` | `member`),
`object_id`, `action` (`create` | `update` | `archive` | `restore` | `delete`), `language`
(nul si non traduit), `field`, `before`, `after` (JSON), `request_id` (regroupe les lignes d'un
même enregistrement).

- Écrit par la **couche service**, dans la **même transaction** que la modification : pas de
  modification sans ligne de journal.
- **Append-only** : le modèle refuse `save()` sur une ligne existante et `delete()` ; en
  PostgreSQL, un **trigger** refuse `UPDATE`/`DELETE` sur la table ; pas d'écriture via l'admin
  Django ni l'API.
- **Images** : le journal garde le chemin avant/après ; les anciens fichiers ne sont **pas
  effacés**, pour que l'historique puisse les afficher.
- Lecture : owner et modérateurs de la collection ; filtres par carte, auteur, période, champ.
  Onglet « Historique » sur chaque carte + page « Journal » de la collection.

## 6. Authentification

Standard flotte `OPERATIONS.md §3.16` (**pas d'allauth** — décision Renaud, 2026-12-06) :

- `CustomUser` **e-mail seul** (pas de `username`), `email_confirmed` booléen, `UserManager` e-mail,
  `UserAdmin` adapté ; champ `ui_language` (fr/nl/en).
- Connexion API **simplejwt** (sous-classe avec garde `email_confirmed`, modèle QuizOnline
  `EmailConfirmedTokenObtainPairView`) ; refresh en cookie HttpOnly (modèle Fleet).
- Confirmation d'e-mail et réinitialisation du mot de passe : `default_token_generator` de Django,
  liens redirigés vers la SPA ; e-mails via **Microsoft Graph** (`OPERATIONS.md §3.17`).
- **TOTP obligatoire** pour tout membre d'une collection et le superadmin (modèle Fleet
  `api_auth/mfa.py`, QR via segno).
- Inscription **ouverte avec vérification d'e-mail** (pour les futurs joueurs) ; un compte
  inscrit n'a **aucun droit** tant qu'il n'est pas membre d'une collection. Joueurs anonymes :
  aucun compte (phase ultérieure).
- Le owner ajoute un modérateur par **l'e-mail d'un compte existant et vérifié**.

## 7. Interface (phase 1, trilingue FR / NL / EN)

- **Transloco** (standard flotte, `OPERATIONS.md §3.15` « i18n ») : catalogues
  `public/i18n/{fr,nl,en}.json`, **fr = source de vérité**, test `i18n-parity` qui impose les
  mêmes clés ; nginx sert `/i18n/*.json` en `Cache-Control: no-cache`. Sélecteur de langue dans
  l'en-tête, choix mémorisé sur le profil (et en local avant connexion).
- La langue de l'interface est **indépendante** des langues du contenu : un modérateur NL voit
  l'interface en NL mais édite la carte dans les trois langues.
- E-mails transactionnels (confirmation, réinitialisation) dans la langue de l'utilisateur
  (gettext côté Django, `locale/{fr,nl,en}`).

```
┌ Flashcards ─────────────── Règlement WP ▾ ─── renaud ▾ ┐
│ Cartes │ Catégories │ Membres │ Journal │ Réglages      │
├─────────────────────────────────────────────────────────┤
│ [Catégorie ▾] [Niveau ▾] [Validée ▾] [Active ▾]         │
│ [Traduction manquante ▾] [Sans image] [🔍 recherche]    │
│ Code    Titre (FR)            Cat.      Niv FR NL EN 🖼 V A│
│ WP-001  Faute ordinaire …     Fautes    1   ✓  ✓  ·  ✓ ✓ ·│
│ WP-002  Exclusion …           Exclusions 2  ✓  ·  ·  · · ·│
└─────────────────────────────────────────────────────────┘
```

- **Éditeur de carte** : en-tête (code, catégorie, niveau, `validated`, `active`, image) ; onglets
  par langue **ou** vue côte à côte langue de référence / langue cible ; liste de réponses
  (texte par langue, case « bonne réponse », ordre glisser-déposer) ; onglet « Historique ».
- Optimus UI, conventions `OPERATIONS.md §3.15` et §3.27.

## 8. Exploitation (standards de la flotte)

- Python 3.14, Django 6.1, DRF, drf-spectacular (`openapi-schema.yaml` commité, client Angular
  généré), gunicorn, PostgreSQL 16, Redis **db 13** (cache + limites de débit). **Pas de Celery**
  en phase 1 (e-mails envoyés en direct via le backend Microsoft Graph de QuizOnline).
- Port **8015** ; vhosts `flashcards-api.foxugly.com` / `flashcards.foxugly.com`.
- **Utilisateur Unix dédié `flashcards`**, code dans `/srv/flashcards` (modèle Fleet, cible
  « 1 user par app » du backlog #19/#21).
- SSM `/flashcards/prod` → `flashcards-env-fetch` → `/run/flashcards/.env` ; unités durcies
  (bloc Facilitation) ; déploiement GitHub OIDC → SSM, rôle `flashcards-deploy`, miroir nu root.
- Médias (images) : `MEDIA_ROOT` servi par nginx, taille max 5 Mo, JPEG/PNG/WebP, ré-encodées
  par Pillow (métadonnées retirées) ; couverts par la sauvegarde du volume (DLM).
- Sentry `flashcards-backend` / `flashcards-frontend` ; UptimeRobot ×2 ; `/health/`.
- CI : Postgres en étapes depuis le cache, ruff, pip-audit, `makemigrations --check`, schéma
  OpenAPI ; Dependabot, `main` protégée, auto-merge (secret), alertes Dependabot activées.
- Ajout à l'inventaire Fleet + au jeton `fleet-read` ; DNS Route 53 ; `OPERATIONS.md` mis à jour.

## 9. Choix faits par Claude (à vérifier)

1. Un **code lisible auto-attribué** par collection (`WP-001`), modifiable par le owner.
2. **Niveau 1…3** par défaut, borne réglable par collection.
3. **Une seule image par carte**, commune à toutes les langues.
4. **Archivage** au lieu de suppression des cartes (restaurable par le owner).
5. Règles des drapeaux : `validated` exige au moins une bonne réponse ; **`active` exige
   `validated`** (décision Renaud). Dévalider une carte active la **désactive automatiquement**
   (deux lignes de journal), et une carte ne peut pas être activée si elle n'est pas validée
   (refus explicite). Modifier une carte validée **ne** remet **pas** `validated` à `false`.
6. TOTP obligatoire pour owner/modérateurs ; inscription ouverte avec e-mail vérifié.
7. Utilisateur Unix dédié `flashcards` (modèle Fleet).
8. Interface trilingue FR/NL/EN (décision Renaud) ; pas de catalogues it/es tant que l'app
   n'en a pas besoin.

## 10. Laissé au constructeur

Découpage des apps Django, noms d'endpoints, pagination, détails d'UI (composants Optimus),
messages d'erreur, fixtures de dev, structure exacte des tests — en suivant Fleet_server et
QuizOnline.

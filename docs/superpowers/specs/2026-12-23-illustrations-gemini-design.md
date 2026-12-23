# Illustrations générées à la demande (Gemini Nano Banana) : design

Statut : à approuver par Renaud. Dépôts : `Flashcards_server`, `Flashcards_frontend`.
« **Décidé** » = choix de Renaud. « **Proposé** » = choix du rédacteur, à corriger si besoin.

## 1. Intention

Depuis l'éditeur d'une carte, générer une illustration avec Gemini, la comparer aux images
précédentes et choisir celle que la carte utilise. But supposé : remplacer les 86 SVG du règlement
WP par de vraies illustrations sans quitter l'app. Le travail finit **en production**, clé Gemini
dans SSM comprise (**décidé**).

**Objectifs**
- Génération à la demande, une carte à la fois (**décidé**).
- Choix entre la nouvelle image et les précédentes, si elles existent (**décidé**).
- Une consigne libre, avec deux usages distincts (**décidé**) :
  - **Adapter la scène** : Claude réécrit la scène, on la relit, on l'enregistre, on génère ;
  - **Retoucher l'image** : Gemini modifie l'image choisie et garde le reste.

**Hors périmètre** : lot de cartes, génération automatique, choix du modèle ou du format à l'écran,
image de référence de style, suppression d'images, traduction des scènes.

**Ce qui serait un échec**
- Une image générée remplace celle de la carte sans choix explicite.
- Une image payée est perdue parce que la page a été fermée.
- La clé apparaît dans le dépôt, un log, une réponse de l'API ou Sentry.

## 2. Approches

| | Pour | Contre |
|---|---|---|
| **1. Arrière-plan + galerie (choisie par Renaud)** | rien n'est perdu si la page se ferme ; mécanisme déjà utilisé (`apps/references/jobs.spawn`) | un redéploiement interrompt une génération, à relancer |
| 2. Dans la requête | la plus simple | coupure à 60 s (gunicorn, nginx) : image payée et perdue ; occupe un des 8 threads |
| 3. Celery | la plus solide, prête pour des lots | un service de plus, trop pour cet usage ; possible plus tard avec la même galerie |

## 3. Données

Nouvelle app `apps/illustrations`, modèle `CardImage` (une ligne par image ou tentative) :

| Champ | Rôle |
|---|---|
| `card` | FK `Flashcard`, `CASCADE` |
| `file` | même dossier et mêmes noms UUID que `Flashcard.image` ; vide tant que l'image n'est pas prête |
| `origin` | `deck` (import), `upload`, `generated`, `retouched` |
| `state` | `running`, `ready`, `failed` |
| `error` | code d'erreur (§6), vide sinon |
| `parent` | image retouchée (`SET_NULL`), pour `retouched` seulement |
| `scene`, `instruction`, `prompt` | scène utilisée, consigne de retouche, texte complet envoyé |
| `model` | modèle Gemini utilisé |
| `source_sha256` | empreinte du fichier du deck, pour `deck` seulement |
| `created_by`, `created_at`, `finished_at` | auteur (`SET_NULL`) et dates |

- `Flashcard.image` reste la seule source de l'image affichée. « Utilisée » se déduit :
  `CardImage.file.name == card.image.name`. Aucun fichier n'est copié lors d'un choix.
- Contrainte en base : au plus une ligne `running` par carte.
- **Chaque image entre dans la galerie** : `services.set_image` (dépôt et import) et `clone_card` créent
  aussi une ligne `ready`. Le clone n'emporte que son image courante.
- **Reprise de l'existant** (migration de données, rejouable) : pour chaque carte, l'image courante et
  les anciennes citées dans le `ChangeLog` (champ `image`), si le fichier existe encore. Un fichier
  absent est ignoré. Image courante : `deck` si `image_source_sha256` est rempli, sinon `upload` (choisie
  à la main, donc protégée du réimport). Anciennes images : `deck` pour un `.svg`, `upload` sinon.
- Retirer l'image d'une carte la laisse dans la galerie.

**Réimport du deck (proposé).** Aujourd'hui, un dépôt manuel vide `image_source_sha256`, donc le
réimport suivant remet le SVG. Nouvelle règle : **l'import ne remplace jamais une image choisie à la
main.** Si l'image courante n'est pas d'origine `deck`, l'import ajoute au plus celle du deck à la
galerie (si son empreinte n'y est pas déjà), sans l'utiliser, et le signale dans son rapport. Une carte
sans image, ou dont l'image vient du deck, se comporte comme avant. `CardImage.source_sha256` garde
l'empreinte des images du deck ; `use` recopie celle de l'image choisie (vide si elle ne vient pas du
deck) dans `image_source_sha256`.

## 4. API

Sous `/api/v1/collections/<slug>/cards/<code>/`. Droits : `can_edit` (owner, modérateurs, superadmin),
comme le dépôt d'image ; 404 pour un non-membre. Carte archivée : lecture seule, comme aujourd'hui.

| Route | Effet |
|---|---|
| `GET images/` | la galerie, de la plus récente à la plus ancienne ; interrogée pendant une génération, non limitée |
| `POST images/generate/` | sans corps ; utilise la scène **enregistrée** ; 202 + la ligne `running` |
| `POST images/<id>/retouch/` | `{instruction}` (1 à 1000 caractères) ; 202 + la ligne `running` |
| `POST images/<id>/use/` | la carte utilise cette image ; renvoie le détail de la carte |
| `POST image-scene/adapt/` | `{scene, instruction}` ; Claude renvoie `{scene}` ; **rien n'est enregistré** |

- Une ligne expose : `id`, `url`, `origin`, `state`, `error`, `parent`, `scene`, `instruction`, `in_use`,
  `can_retouch`, `created_by` (e-mail), `created_at`. Le `prompt` complet n'est pas exposé.
- `use` passe par un service de `apps/cards/services.py` : verrou sur la carte, une ligne de `ChangeLog`
  sur le champ `image`. Choisir l'image déjà utilisée ne fait rien. Lancer une génération n'écrit pas
  dans le `ChangeLog` : la galerie en garde la trace.
- `adapt` reste dans la requête (un appel Claude, 40 s au plus, comme la traduction). La réponse est
  limitée à 4000 caractères, la limite de la scène.

**Limites (proposé)** : une génération à la fois par carte, 4 par collection, 30 par heure et par
utilisateur (`THROTTLE_AI_IMAGE`, génération et retouche confondues). `adapt` partage la limite
`ai_translate`.

## 5. Gemini

- `apps/ai/gemini.py`, avec `httpx` (déjà présent, aucune dépendance ajoutée) :
  `POST https://generativelanguage.googleapis.com/v1beta/interactions`, clé dans l'en-tête `x-goog-api-key`.
- `store: false` : par défaut, Google conserve les échanges 55 jours. Conséquence : une retouche renvoie
  l'image elle-même, sans dépendre d'une conversation chez Google. Une image ancienne ou déposée à la
  main se retouche donc aussi.
- Format : `response_format = {type: image, mime_type: image/jpeg, aspect_ratio: "16:9", image_size: "2K"}`.
- Réponse : dernier bloc `image` des étapes `model_output`. L'image passe par les contrôles de
  `clean_image` (format, 40 Mpx, réencodage, métadonnées retirées), mais avec une limite d'entrée de
  20 Mo : au-delà de 5 Mo après réencodage, elle est recompressée au lieu d'être refusée, car elle est
  déjà payée. Une image illisible donne une ligne `failed` (`image_ai_refused`).
- **Modèle : `gemini-nano-banana-3`** (proposé). Google le recommande pour les nouveaux projets, et la clé
  actuelle y a accès. Coût mesuré le 2026-12-24 : environ 0,07 $ l'image 2K (0,05 $ l'image + la réflexion), d'après la page des
  tarifs. Pas de palier gratuit pour les images.

| Variable | Défaut |
|---|---|
| `GEMINI_API_KEY` | vide = 503 `image_ai_not_configured` |
| `GEMINI_IMAGE_MODEL` | `gemini-nano-banana-3` |
| `GEMINI_IMAGE_SIZE` | `2K` |
| `GEMINI_TIMEOUT_SECONDS` | `180` |
| `THROTTLE_AI_IMAGE` | `30/hour` |

**Prompts**
- Génération : même assemblage que `fullImagePrompt` du frontend (consignes de la collection, scène,
  « À éviter »), refait côté serveur avec des titres français fixes.
- Retouche : l'image, la consigne, la demande de garder tout le reste identique, puis « À éviter ».
- Adaptation (Claude) : la scène, la consigne, les consignes de la collection et le texte de la carte en
  contexte. Claude change seulement ce que la consigne demande, répond en français et ne répète pas les
  consignes de la collection. Scène et consigne sont des données, pas des instructions système.

**SVG** : ce format ne figure pas parmi les entrées acceptées par Gemini. `can_retouch` est donc faux pour
un SVG, et l'écran explique qu'il faut d'abord générer.

**Déroulement** : la ligne `running` est créée dans la requête, puis `spawn` après `on_commit`. Une
nouvelle tentative seulement sur 429 ou 503 ; aucune après un délai dépassé, qui pourrait être facturé
deux fois. Une ligne `running` depuis plus de 10 minutes passe en `failed` (`interrupted`) à la lecture
suivante. La galerie est accessible même sans clé.

**Suivi** : une ligne `AIUsage` par appel facturé, `kind` = `generate_image`, `retouch_image` ou
`adapt_scene`, avec les jetons (réflexion comptée en sortie).

## 6. Erreurs

| Code | Quand | Où |
|---|---|---|
| `image_ai_not_configured` | clé absente ou refusée | réponse 503, ou ligne `failed` |
| `image_scene_missing` | scène vide | réponse 400 |
| `image_running` | une génération est déjà en cours (carte, ou 4 dans la collection) | réponse 409 |
| `image_not_retouchable` | SVG ou image non prête | réponse 400 |
| `image_not_ready` | `use` sur une image non prête | réponse 409 |
| `image_ai_refused` | réponse sans image, ou contenu refusé par Gemini | ligne `failed` |
| `image_ai_unavailable` | réseau, quota, délai, erreur Google | ligne `failed` |
| `interrupted` | redémarrage du serveur | ligne `failed` |

Le message de Google va dans les logs, jamais à l'écran. La clé n'y figure pas : elle n'est ni dans
l'URL ni dans les exceptions journalisées. Chaque code a son texte en fr, nl et en.

## 7. Écran

Nouveau composant `card-illustrations`, à la place du bloc image de l'éditeur. Le dépôt de fichier, le
retrait de l'image et « Copier le prompt complet » restent.

```
Illustrations de WP-01                          [ Générer ]
┌───────────┐ ┌───────────┐ ┌───────────┐ ┌───────────┐
│ en cours… │ │ image 2   │ │ image 1   │ │ SVG       │
│           │ │ retouche  │ │ ✓ utilisée│ │ d'origine │
└───────────┘ └───────────┘ └───────────┘ └───────────┘
Image 2 sélectionnée :  [ Agrandir ] [ Utiliser cette image ]

Consigne : [ le joueur bleu doit être plus loin         ]
           [ Adapter la scène ]   [ Retoucher l'image 2 ]
```

- Sélectionner une vignette ne change pas la carte ; seul « Utiliser cette image » le fait.
- Une image prête est sélectionnée d'office, sans être utilisée.
- « Adapter la scène » ouvre la fenêtre de la scène existante avec le texte proposé, modifiable. Boutons :
  Annuler, Enregistrer, **Enregistrer et générer**.
- Générer, retoucher et choisir sont désactivés si la carte a des modifications non enregistrées, comme
  le dépôt d'image aujourd'hui.
- La galerie est relue toutes les 3 s tant qu'une ligne est `running`, et à l'ouverture de la carte.
- Une tentative échouée s'affiche avec sa raison tant qu'aucune plus récente n'a réussi.
- Nouvelle carte : le bloc apparaît après le premier enregistrement.
- Utilisable au clavier (vignettes = boutons, `aria-pressed`) et sur mobile (défilement horizontal).

## 8. Tests

- Serveur, Gemini simulé par `httpx.MockTransport` (aucun appel réel en CI) : droits, choix journalisé,
  verrou par carte, chaque erreur du §6, clé absente des logs, `store: false`, SVG non retouchable, ligne
  interrompue, réimport qui garde l'image choisie (même déposée avant cette version), image de plus de 5 Mo recompressée, migration de l'existant, clone, schéma OpenAPI.
- Frontend : sélection sans effet sur la carte, relecture arrêtée quand rien ne tourne, blocage si
  modifications non enregistrées, parité des traductions, codes d'erreur.
- Réel, en local avant la mise en production : une génération et une retouche (environ 0,10 $).

## 9. Mise en production

1. Clé dans SSM : `/flashcards/prod/GEMINI_API_KEY`, `SecureString`, écrite sans l'afficher. **Proposé** :
   la clé actuelle du PC. Une clé distincte serait préférable (suivi, révocation séparée) et peut la
   remplacer plus tard sans changer le code.
2. Sur la box, **avec l'accord de Renaud** : `systemctl restart flashcards-env-fetch`, puis vérifier que
   le nom `GEMINI_API_KEY` figure dans `/run/flashcards/.env` (sans afficher la valeur). Un déploiement
   ne relit pas SSM ; il redémarre gunicorn, qui prendra alors la clé. L'ancienne version l'ignore.
   Puis PR serveur : CI verte, fusion, déploiement (la migration remplit la galerie).
3. PR frontend après le serveur : client régénéré depuis le schéma, CI verte, fusion, déploiement.
4. Contrôle : `/health/`, galerie d'une carte, puis Renaud génère une première image sur WP-01.

Retour arrière : l'ancien frontend fonctionne avec le nouveau serveur. Retirer la clé coupe la
génération sans toucher aux images.

À mettre à jour : `CLAUDE.md` des deux dépôts, `docs/illustrations-nano-banana.md` (l'API appelle
désormais Gemini ; le piège du réimport disparaît), `.env.example`, `deploy/README.md`,
`deploy/ssm-cloudshell.sh`, `OPERATIONS.md` (bloc flashcards). nginx et systemd ne changent pas.

## 10. Laissé au constructeur

Découpage des fichiers, noms des classes, texte exact des prompts et des traductions, mise en page fine
dans le style actuel, nombre de PR.

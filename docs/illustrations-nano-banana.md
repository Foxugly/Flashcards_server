# Card illustrations with Nano Banana (Gemini)

How the realistic card images are made: **Claude Code**, on the developer's PC, calls the
[`nano-banana` MCP server](https://github.com/petrkindlmann/nano-banana-mcp), which calls
Google's Gemini image models with a Gemini API key.

```
card scene + collection guidelines -> Claude Code -> nano-banana (local MCP) -> Gemini API
                                                          |
                     card editor (upload) <- human review <- local file
```

**The usual way is the card editor**: « Générer », « Retoucher l'image », « Adapter la scène », then
« Utiliser cette image ». There, the API calls Gemini itself with the key in SSM
(`/flashcards/prod/GEMINI_API_KEY`). This guide is the other way, from the developer's PC, e.g. to
try another model or a style reference; its key is only in the Claude Code configuration.

## Setup

| | |
|---|---|
| Server | `D:\Projects\nano-banana-mcp` (clone, Node 20.9+, `npm install`) |
| Registration | Claude Code, user scope (`~/.claude.json`), name `nano-banana` |
| Key | `GEMINI_API_KEY`, in the `env` of that registration only |

**This repo is public: never write the key in it**, nor in a prompt, an issue or a PR.
`~/.claude.json` holds it in clear text: do not share or commit that file.

Create a key in [Google AI Studio](https://aistudio.google.com/apikey), then register the
server (PowerShell; the key is typed hidden and stays out of the shell history):

```powershell
$key = Read-Host 'Gemini API key' -MaskInput
claude mcp add nano-banana --scope user --env GEMINI_API_KEY=$key -- node D:\Projects\nano-banana-mcp\index.js
Remove-Variable key
```

Restart Claude Code, then check with `/mcp`: five tools, among them `generate_image` and
`edit_image`.

- **Change the key or move the folder:** `claude mcp remove nano-banana -s user`, then register again.
- **Key leaked:** delete it in Google AI Studio first, then register a new one.

## Make the image of a card

1. **Prompt.** Either « Copier le prompt complet » in the card editor (the current texts), or
   let Claude build the same prompt from `data/image-prompts/reglement-wp.json` (the initial
   texts: a scene edited in the app since then is not in the file). Order, as in the SPA's
   `fullImagePrompt`:

   ```
   <image_guidelines>

   **Scène à illustrer**

   <cards["WP-01"]>

   **À éviter**

   <image_avoid>
   ```

2. **Generate** with `generate_image`:

   | Argument | Value |
   |---|---|
   | `ratio` | `16:9` (the default is `1:1`; the guidelines ask for 16:9) |
   | `model` | `flash` (default) for drafts; `pro` for scenes `flash` gets wrong |
   | `size` | `1K` for drafts, `2K` for the final image |
   | `output` | absolute path under `media/` (git-ignored), e.g. `…\Flashcards_server\media\generated\WP-01-v1.jpg` |

   Use `.jpg` or `.webp`: the API refuses files over **5 MB** (or 40 million pixels), which a
   2K PNG can reach.

3. **Correct** with `edit_image` and the `previous_interaction_id` of the last result, one
   change at a time. To keep one style across cards, pass an approved image in
   `reference_images`; the guidelines already say to take only its style.

4. **Review by a person who knows the rules.** Check that the image shows the right situation
   (who commits the foul, cap colours, ball, position) and does not give away or contradict the
   answer; then hands, arms and stray text. An image model gets these wrong often.

5. **Upload** the file in the card editor (« Choisir une image »). It is re-encoded, its
   metadata is dropped and the change is logged.

Example request to Claude Code:

> Génère l'illustration de WP-01 avec nano-banana, à partir de `data/image-prompts/reglement-wp.json`,
> en 16:9, modèle flash, 1K, dans `media/generated/`. Montre-la-moi avant toute autre carte.

## Traps

- Re-importing the deck keeps an uploaded or generated image (« chosen image kept » in its report);
  the deck's SVG stays available in the card's gallery.
- **Do not put generated images in `data/flashcards-water-polo`**: the deck is byte-exact.
- **Every generation counts against the Gemini key** (quota, billing). Try one card before a
  batch of 86; prices and limits are in Google AI Studio.
- Prompts and reference images are sent to Google: no personal data, no photo of a real player.
- Model IDs change. If a tier is retired, set `NANO_BANANA_MODEL_FLASH` (or `_PRO`, `_LITE`,
  `_NANO`) in the registration's `env`.

## Repères (qui est où)

Une carte peut porter des repères (`Flashcard.markers`, `apps/illustrations/markers.py`) : une lettre, une
forme (dans l'eau, debout, assis, objet), une place en mètres sur le terrain et un texte. Gemini reçoit alors le
décor avec une silhouette rose et une lettre à chaque place, à la bonne taille, à la place des silhouettes
grises, et la liste `- A (dans l'eau) = …`. Un repère sans texte ou hors du cadre refuse la génération avant
de payer (`markers_incomplete`). Essai du 26/12 sur WP-001 : deux images sur deux au bon endroit avec les
repères ; sans, les places changeaient à chaque essai.

Ce qu'on peut placer se règle par collection (`Collection.marker_elements`, onglet « Éléments ») : nom, forme,
taille en mètres, texte prérempli, couleur. Un repère en garde une copie : changer un élément ne change pas les cartes.

La couleur ne sert qu'à l'écran de l'éditeur. Essai du 01/01/2027 sur WP-004 (15 repères, modèle flash du MCP) : avec des
silhouettes roses, 2 images sur 2 propres et bien placées ; avec les couleurs des bonnets, Gemini a laissé des lettres sur
2 images sur 3. Le guide envoyé reste donc rose.

Les formes aussi (`Collection.marker_shapes`, `apps/illustrations/shapes.py`) : nom (repris dans le prompt), appui
(eau ou bord), taille et silhouette en polygones, en hauteurs de la forme (0 = pied, 1 = sommet, sous 0 = sous
l'eau). Un repère ne garde que la clé de sa forme : redessiner une forme change les prochaines images de toutes
les cartes, et une forme utilisée ne se supprime pas (`shape_in_use`).

## Modèles de collection

Rien du sujet n'est dans le code : `apps/illustrations/presets/*.json` contient les textes de départ (`water-polo`,
`blank`). Une collection a un modèle (`Collection.preset`) et ne garde que les textes qu'elle a changés
(`Collection.ai_texts`, onglet « Consignes »). `tests/golden/water-polo-prompts.json` fige les prompts water-polo.

Le terrain est aussi une donnée (`terrain` du modèle, `Collection.terrain` une fois changé, `apps/illustrations/terrain.py`) :
dimensions, bassin, zones, lignes et objets, en mètres. Le terrain water-polo est verrouillé : il se déverrouille d'abord,
seul. Chaque version de décor garde le terrain qu'elle montre (`DecorImage.terrain`).

Rien du terrain n'est propre à un sport : une ligne est une suite de parties droites ou courbes (`bend` = la flèche de
l'arc en mètres, positive à gauche sur le plan ; un cercle = deux demi-cercles), pleine, en pointillés (`dash`, `gap`) ou
en flotteurs, de n'importe quelle couleur ; une zone et le bassin ont un contour libre (`corners`, dont les côtés peuvent
aussi être courbes, `curves.py`). Un objet pose un **modèle** (`models`) fait de pièces simples (`objects.py` : bloc,
cylindre, cône, boule, barre, anneau, panneau plus ou moins transparent, filet), chacune avec sa place, ses mesures et sa
couleur : un but, un banc ou une table sont des modèles comme les autres. Une pièce `ghost` n'est dessinée que sur le plan
(les remplaçants gris assis). Un terrain enregistré avant le 27/12/2026 est lu par `terrain_v1.upgraded`.

Claude aide à les faire (`assist.py`, `POST terrain/assist/`) : à partir d'une phrase ou d'une photo, il propose un objet,
un marquage ou une forme en mètres, ou change le brouillon qu'on lui renvoie. Sa réponse passe par les mêmes contrôles
que ce qui est tapé à la main, et **rien n'est enregistré** : la proposition arrive dans le brouillon de l'écran.
Limite : `THROTTLE_AI_ASSIST` (40 par heure). Consommation : `AIUsage`, sortes `assist_object`, `assist_marking`,
`assist_shape`.

Chaque forme se pose sur un **niveau** (`Collection.marker_levels`) : nom, hauteur en mètres (vide = le sol du
terrain, le bord du bassin) et « cache ce qui est dessous ». Niveaux, formes et éléments par défaut viennent du
modèle (`presets/*.json`) ; une nouvelle collection part d'un modèle (`preset`) ou d'une collection à soi (`copy_from`).

## Photo ou dessin comme décor

Un décor peut partir d'une image du propriétaire (`Decor.base`, `apps/illustrations/photo.py`). `landmarks` dit comment
elle se mesure : `{width}` = à plat, tant de mètres de large (valeur de départ : 10) ; `{corners, size}` = les quatre coins
d'un rectangle au sol et ses deux longueurs, d'où la caméra est calculée (`landmarks_impossible` si aucune ne convient).
L'image est coupée au format des décors, puis redessinée par Gemini ou utilisée telle quelle (`base/use/`).

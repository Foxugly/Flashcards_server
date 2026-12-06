# Intégrer les flashcards water-polo dans l'application

Tu travailles dans le dépôt de mon application. Ce dossier contient un jeu de 86 flashcards d'arbitrage de water-polo, à intégrer comme contenu de l'application.

## Contenu du dossier

- `cards.json` : toutes les cartes et leurs métadonnées (format ci-dessous). C'est la source de vérité.
- `illustrations/WP-xx.svg` : une illustration par carte, au format 400 × 230 (16:9 environ), en SVG autonome.
- Les champs `illustration_prompt_en`, `illustration_style_en` et `illustration_negative_en` servent à générer plus tard des images réalistes qui remplaceront les SVG. Le fichier gardera le même nom de base, par exemple `WP-12.png` à la place de `WP-12.svg`.

## Format d'une carte

```json
{
  "id": "WP-01",
  "category": "Exclus & remplaçants",
  "level": 3,
  "question": "Un joueur reçoit sa 3e faute personnelle…",
  "options": [{"key": "A", "text": "Après 18 s"}, {"key": "B", "text": "…"}],
  "correct": "D",
  "explanation": "…",
  "sanction": "Exclu pour le match · remplaçant immédiat",
  "reference": "Art. 17.4.1",
  "illustration": "illustrations/WP-01.svg",
  "illustration_prompt_en": "…"
}
```

Une carte a 2 ou 4 options. `correct` est la clé de la bonne option. `level` va de 1 à 3. Les catégories sont listées dans `categories`.

## Ce que j'attends

1. **Explore d'abord le dépôt** : la stack, le modèle de données existant (quiz, questions, réponses, médias si ça existe), la façon dont les fichiers statiques et médias sont servis. Propose-moi un plan avant d'écrire du code.
2. **Importer les données** : un import rejouable (commande, migration de données ou script) qui crée ou met à jour les cartes à partir de `cards.json`, avec `id` comme clé unique. Relancer l'import ne doit pas créer de doublons. Les illustrations sont copiées là où l'application sert ses médias.
3. **Exposer les cartes** : réutilise les modèles et l'API existants s'ils conviennent, sinon ajoute le minimum nécessaire. Filtres par catégorie et par niveau.
4. **Afficher les cartes** :
   - **Recto** : identifiant, catégorie, niveau, illustration, question et options.
   - **Verso** : bonne réponse, explication, sanction et référence.
   - L'utilisateur choisit une option, puis la carte se retourne.
5. **Tests** : l'import (86 cartes, chaque `correct` correspond à une option, chaque illustration existe, idempotence) et l'affichage de base.

## Règles à respecter

- Ne modifie pas le texte des questions, options, explications, sanctions et références : il a été vérifié contre le règlement.
- L'ordre des options dans `cards.json` est voulu (la bonne réponse n'est pas toujours la même lettre). Si tu le mélanges à l'affichage, recalcule la bonne réponse.
- Le recto ne doit jamais laisser deviner la réponse : pas de `correct` visible dans le DOM du recto si l'application le permet facilement, pas de style différent sur la bonne option avant la réponse.
- Les SVG utilisent les polices « Bangers » et « Atkinson Hyperlegible » (Google Fonts), avec des polices de repli. Charge-les si l'application ne les a pas déjà.
- Prévois que l'illustration puisse être un `.svg`, un `.png`, un `.jpg` ou un `.webp`.

# Decors: illustrations on a validated backdrop

Approved by the owner on 2026-12-25.

**Why.** Gemini redraws the field from words every time and gets the goal lines, the re-entry areas
or the benches wrong. A correct field is therefore drawn once, validated, then reused.

**How.** Three layers in every prompt: the collection's guidelines (look and feel, very general), the
decor (place and viewpoint), the card's scene (people and action only).

1. `field.py` draws the empty field to scale from a viewpoint. Dimensions live in this code only.
2. Gemini dresses this drawing as an empty backdrop (`DecorImage`). The owner validates a version:
   only then is it used. A new text, view or try leaves the validated version in service.
3. A card's image = validated backdrop + the same view with grey figures (the scale) + scene.
4. Checks. Before: Claude compares the scene with the guidelines, the decor and the card, and proposes
   a correction (the editor may ignore it). After: code checks the lines, Claude checks people, caps,
   ball, action, scale. An `error` gives one automatic second try that names it; the better of the two is
   kept, with its problems shown. An image is never put on a card without a choice.

**Approaches set aside.** Longer prompts (tried, still wrong); compositing cut-out players on a fixed
backdrop (stiff, wrong light and water).

**Facts.** Field 25 x 20 m, pool floor at 1.80 m. Substitutes' benches: right behind the goal lines, side
opposite the table, turned 45 degrees to the centre of the field. Re-entry areas: bench side only.

**Limits.** An owner's own base drawing replaces the view: its lines cannot be checked by code. In a
half-underwater view only the goal line is checked. A retouch is checked but never redone.

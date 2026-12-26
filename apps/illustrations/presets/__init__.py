"""What a collection starts from: one JSON file per kind of subject.

A collection stores only what it changes; everything else is read here, so a new preset
is a new file and no code.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

FOLDER = Path(__file__).parent
DEFAULT = "water-polo"
NAMES = sorted(p.stem for p in FOLDER.glob("*.json"))


@cache
def load(name: str) -> dict[str, Any]:
    if name not in NAMES:  # a preset removed since
        name = DEFAULT
    return json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))

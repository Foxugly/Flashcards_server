"""The owner's own picture (a photo, a drawing) as a decor: where things stand on it.

`landmarks` says how the picture is measured, on the part of it that is kept (`framed`):
- `{"corners": [[u, v] x 4], "size": [across, away]}`: a rectangle on the ground, in
  parts of the picture (far left, far right, near right, near left), and its metres. The
  camera that sees it so is computed;
- `{"width": metres}`: no perspective. The picture is flat, this wide.

Either way the result is a camera and a bare terrain: markers need nothing else.
"""

from __future__ import annotations

import io
import json
import math
from functools import lru_cache
from typing import Any

from PIL import Image, ImageOps

from apps.collections_app.errors import ServiceError
from apps.illustrations import field
from apps.illustrations.shapes import number
from apps.illustrations.terrain import Terrain

Landmarks = dict[str, Any]
Corner = tuple[float, float]

#: A new picture, until the owner says more.
FLAT: Landmarks = {"width": 10.0}
SIDE_LIMITS = (0.2, 200.0)
#: How far from the corners the camera's own may be, in parts of the picture's width.
FAR_MAX = 0.02
#: High above a flat picture: everything has the same size there.
_HIGH = 80.0
_AROUND = 60.0
_ZOOMS = (0.3, 8.0)
_RATIO = field.SIZE[0] / field.SIZE[1]


def _bad(detail: str) -> ServiceError:
    return ServiceError("invalid_landmarks", detail)


def parse(value: Any) -> Landmarks | None:
    if value is None:
        return None
    if isinstance(value, dict) and set(value) == {"width"}:
        width = number(value["width"], "The width", SIDE_LIMITS, _bad)
        return {"width": round(width, 2)}
    if not isinstance(value, dict) or set(value) != {"corners", "size"}:
        raise _bad("Landmarks have a width, or corners and a size.")
    corners, size = value["corners"], value["size"]
    if not isinstance(corners, list) or len(corners) != 4:
        raise _bad("There are 4 corners.")
    if not isinstance(size, list) or len(size) != 2:
        raise _bad("The size is two lengths.")
    points = []
    for corner in corners:
        if not isinstance(corner, list) or len(corner) != 2:
            raise _bad("A corner is [across, down].")
        points.append(
            [round(number(n, "A corner", (0.0, 1.0), _bad), 4) for n in corner]
        )
    for i in range(4):
        (ax, ay), (bx, by), (cx, cy) = (points[(i + k) % 4] for k in range(3))
        # Clockwise, no corner inside the three others.
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < 1e-4:
            raise _bad(
                "The corners go round: far left, far right, near right, near left."
            )
    lengths = [round(number(n, "A length", SIDE_LIMITS, _bad), 2) for n in size]
    return {"corners": points, "size": lengths}


def bare(low: Corner, high: Corner) -> Terrain:
    """Nothing but a place: the picture already shows the rest."""
    return {
        "locked": False,
        "size": [round(high[0] - low[0], 2), round(high[1] - low[1], 2)],
        "hall": {"low": list(low), "high": list(high), "height": 20.0},
        "ground": {"z": 0.0, "color": "#d9cfbc"},
        "pool": None,
        "zones": [],
        "lines": [],
        "models": [],
        "objects": [],
        "figures": [],
    }


def placed(landmarks: Landmarks) -> tuple[dict[str, float], Terrain]:
    """The camera of the picture and the terrain it stands on."""
    view, land = json.loads(_placed(json.dumps(landmarks, sort_keys=True)))
    return view, land


@lru_cache(maxsize=256)
def _placed(landmarks: str) -> str:
    """Remembered: a list of decors asks for it again and again."""
    return json.dumps(_computed(json.loads(landmarks)))


def _computed(landmarks: Landmarks) -> tuple[dict[str, float], Terrain]:
    if "width" in landmarks:
        width = landmarks["width"]
        deep = width / _RATIO
        view = {
            "x": width / 2,
            "y": deep / 2 + 0.01,
            "z": _HIGH,
            "target_x": width / 2,
            "target_y": deep / 2,
            "target_z": 0.0,
            "zoom": round(_HIGH / width, 5),
        }
        return view, bare((0.0, 0.0), (width, round(deep, 2)))
    across, away = landmarks["size"]
    return _camera(landmarks["corners"], across, away), bare(
        (-_AROUND, -_AROUND), (across + _AROUND, away + _AROUND)
    )


# --- the camera that sees the corners there --------------------------------------

#: x, y, z, the two angles of its direction, and the logarithm of its zoom.
_Params = list[float]


def _view(p: _Params, far: float) -> dict[str, float]:
    x, y, z, yaw, pitch, zoom = p
    level = math.cos(pitch) * far
    return {
        "x": x,
        "y": y,
        "z": z,
        "target_x": x + math.sin(yaw) * level,
        "target_y": y - math.cos(yaw) * level,
        "target_z": z - math.sin(pitch) * far,
        "zoom": math.exp(zoom),
    }


def _errors(p: _Params, corners: list[Any], ground: list[field.Vec]) -> list[float]:
    cam = field.Camera(field.View.load(_view(p, 1.0), {}), (1, 1))
    out = []
    for (u, v), point in zip(corners, ground, strict=True):
        if cam.depth(point) <= 0.01:
            return [9.0] * 8
        x, y, _ = cam.project(point)
        # `Camera` counts down in parts of the width.
        out += [x - u, (y - 0.5) - (v - 0.5) / _RATIO]
    return out


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    n = len(b)
    m = [[*row, value] for row, value in zip(a, b, strict=True)]
    for i in range(n):
        best = max(range(i, n), key=lambda r: abs(m[r][i]))
        if abs(m[best][i]) < 1e-14:
            return None
        m[i], m[best] = m[best], m[i]
        for r in range(i + 1, n):
            f = m[r][i] / m[i][i]
            m[r] = [x - f * y for x, y in zip(m[r], m[i], strict=True)]
    out = [0.0] * n
    for i in reversed(range(n)):
        known = sum(m[i][k] * out[k] for k in range(i + 1, n))
        out[i] = (m[i][n] - known) / m[i][i]
    return out


def _fit(
    p: _Params, corners: list[Any], ground: list[field.Vec], rounds: int
) -> tuple[float, _Params]:
    """Levenberg-Marquardt, from one start."""
    errors = _errors(p, corners, ground)
    cost, damp = sum(e * e for e in errors), 1e-2
    for _ in range(rounds):
        slopes = []
        for i in range(6):
            step = 1e-5 * max(1.0, abs(p[i]))
            moved = [v + step * (k == i) for k, v in enumerate(p)]
            there = _errors(moved, corners, ground)
            slopes.append([(b - a) / step for a, b in zip(errors, there, strict=True)])
        square = [
            [sum(x * y for x, y in zip(a, b, strict=True)) for b in slopes]
            for a in slopes
        ]
        down = [-sum(x * e for x, e in zip(a, errors, strict=True)) for a in slopes]
        for i in range(6):
            square[i][i] += damp * (square[i][i] + 1e-9)
        move = _solve(square, down)
        if move is None:
            break
        new = [v + d for v, d in zip(p, move, strict=True)]
        new[5] = min(max(new[5], math.log(_ZOOMS[0])), math.log(_ZOOMS[1]))
        there = _errors(new, corners, ground)
        lower = sum(e * e for e in there)
        if lower < cost:
            done = cost - lower < 1e-14
            p, errors, cost, damp = new, there, lower, damp / 5
            if done:
                break
        else:
            damp *= 6
            if damp > 1e9:
                break
    return cost, p


def _camera(corners: list[Any], across: float, away: float) -> dict[str, float]:
    ground: list[field.Vec] = [
        (0.0, 0.0, 0.0),
        (across, 0.0, 0.0),
        (across, away, 0.0),
        (0.0, away, 0.0),
    ]
    middle = (across / 2, away / 2)
    seen = max(math.dist(a, b) for i, a in enumerate(corners) for b in corners[i + 1 :])
    starts = []
    for zoom in (0.6, 1.1, 2.2, 4.5):
        far = zoom * math.hypot(across, away) / seen
        for yaw in (-0.9, -0.3, 0.3, 0.9):
            for pitch in (0.2, 0.6, 1.2):
                level = far * math.cos(pitch)
                starts.append(
                    [
                        middle[0] - math.sin(yaw) * level,
                        middle[1] + math.cos(yaw) * level,
                        far * math.sin(pitch),
                        yaw,
                        pitch,
                        math.log(zoom),
                    ]
                )
    # A few steps from everywhere, then to the end from the best places.
    tried = sorted(_fit(p, corners, ground, 6) for p in starts)[:5]
    cost, best = min(_fit(p, corners, ground, 80) for _, p in tried)
    x, y, z = best[:3]
    if not (math.sqrt(cost / 4) <= FAR_MAX and z > 0.02 and abs(best[4]) < 1.57):
        raise ServiceError(
            "landmarks_impossible",
            "No camera sees a rectangle of this size there: check the corners and "
            "the two lengths.",
        )
    far = math.dist((x, y, z), (*middle, 0.0))
    return {k: round(v, 5) for k, v in _view(best, far).items()}


# --- the picture -------------------------------------------------------------------


def framed(data: bytes) -> bytes:
    """The middle of the picture, in the proportions of every decor."""
    with Image.open(io.BytesIO(data)) as image:
        width = min(field.SIZE[0], image.width, round(image.height * _RATIO))
        size = (max(width, 1), max(round(width / _RATIO), 1))
        out = io.BytesIO()
        ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS).save(
            out, "JPEG", quality=93
        )
    return out.getvalue()

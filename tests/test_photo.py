"""The owner's picture as a decor: its marks, its camera, its versions."""

from __future__ import annotations

import io
import math
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.collections_app.errors import ServiceError
from apps.illustrations import decors, field, markers, photo, shapes, terrain
from apps.illustrations.models import DecorImage
from tests.factories import client_for
from tests.test_decors import decor, jpeg  # noqa: F401 - fixture
from tests.test_illustrations_services import card, env  # noqa: F401 - fixtures

ROOM = {"x": 5.0, "y": 14.0, "z": 3.0, "target_x": 4.0, "target_y": 4.0}
SEEN = field.View(**ROOM, target_z=0.0, zoom=0.9, terrain=terrain.DEFAULT)


def marks(view: field.View = SEEN, across: float = 8, away: float = 6) -> Any:
    cam = field.Camera(view, field.SIZE)
    corners = []
    for x, y in ((0, 0), (across, 0), (across, away), (0, away)):
        u, v, _ = cam.project((x, y, 0))
        corners.append([u / field.SIZE[0], v / field.SIZE[1]])
    return {"corners": corners, "size": [across, away]}


def test_four_corners_give_the_camera_back() -> None:
    view, land = photo.placed(photo.parse(marks()))
    found = field.Camera(field.View.load(view, land), field.SIZE)
    true = field.Camera(SEEN, field.SIZE)
    for point in ((4, 3, 0), (4, 3, 1.8), (0, 6, 1.8), (10, 1, 0.5)):
        assert math.dist(true.project(point)[:2], found.project(point)[:2]) < 6
    assert (land["lines"], land["pool"]) == ([], None)


def test_corners_that_no_camera_sees_are_refused() -> None:
    # A rectangle that widens with the distance.
    corners = [[0.1, 0.2], [0.9, 0.2], [0.6, 0.8], [0.4, 0.8]]
    with pytest.raises(ServiceError) as exc:
        photo.placed(photo.parse({"corners": corners, "size": [1, 30]}))
    assert exc.value.code == "landmarks_impossible"


def test_a_flat_picture_shows_everything_at_the_same_size() -> None:
    view, land = photo.placed({"width": 4.0})
    cam = field.Camera(field.View.load(view, land), field.SIZE)
    metre = field.SIZE[0] / 4
    for x, y in ((0, 0), (4, 0), (1, 2)):
        u, v, scale = cam.project((x, y, 0))
        assert abs(u - x * metre) < 5 and abs(v - y * metre) < 10
        assert abs(scale - metre) < 1
    # The lower one is the nearer one: it hides the other.
    assert cam.depth((2, 2, 0)) < cam.depth((2, 1, 0))


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"width": 0},
        {"width": 5, "size": [1, 2]},
        {**marks(), "corners": marks()["corners"][:3]},
        {**marks(), "corners": marks()["corners"][::-1]},
        {**marks(), "corners": [[0.1, 0.1], [0.9, 0.1], [0.3, 0.2], [0.1, 0.9]]},
        {**marks(), "corners": [[2, 0], *marks()["corners"][1:]]},
        {**marks(), "size": [0, 3]},
    ],
)
def test_wrong_marks_are_refused(bad: Any) -> None:
    with pytest.raises(ServiceError) as exc:
        photo.parse(bad)
    assert exc.value.code == "invalid_landmarks"


def test_a_picture_is_measured_used_as_it_is_and_marked(env, decor) -> None:  # noqa: F811
    c, owner, mod = env
    api = client_for(owner)
    url = f"/api/v1/collections/{c.slug}/decors/"
    one = f"{url}{decor.pk}/"
    assert api.patch(one, {"landmarks": marks()}, format="json").status_code == 400
    file = SimpleUploadedFile("a.jpg", jpeg((900, 900)))
    out = api.post(f"{one}base/", {"image": file}).json()
    assert out["landmarks"] == {"width": 10.0}
    place = api.post(f"{url}landmarks/", marks(), format="json").json()
    assert client_for(mod).post(f"{one}base/use/").status_code == 403
    out = api.patch(one, {"landmarks": marks()}, format="json").json()
    assert out["landmarks"]["size"] == [8.0, 6.0]
    out = api.post(f"{one}base/use/").json()
    image = decor.images.get(pk=out["images"][0]["id"])
    with Image.open(image.file) as kept:
        assert kept.size == (900, 502)
    out = api.post(f"{one}images/{image.pk}/validate/").json()
    assert (out["image_view"], out["image_terrain"]) == (
        place["view"],
        place["terrain"],
    )
    assert out["outdated"] is False
    # Measured again: the version in service has the old measures.
    out = api.patch(one, {"landmarks": {"width": 3}}, format="json").json()
    assert out["outdated"] is True
    assert decors.scale_image(image) is None


def test_a_marker_is_drawn_on_a_flat_picture() -> None:
    view, land = photo.placed({"width": 4.0})
    level = {"key": "g", "name": "Sol", "z": None, "hides": True}
    m = {"ref": "A", "kind": "standing", "x": 1.0, "y": 1.5, "z": 0.0, "size": 1.0}
    m |= {"text": "x", "shape": shapes.DEFAULTS[1], "level": level}
    seen = field.View.load(view, land)
    assert markers.problems(seen, field.SIZE, [m]) == []
    image = markers.draw(seen, Image.new("RGB", (400, 223)), [m])
    assert image.getpixel((100, 100)) == (255, 47, 208)


def test_a_picture_that_was_never_measured_stays_as_it_was(env, decor) -> None:  # noqa: F811
    _, owner, _ = env
    decor = decors.set_base(decor, owner, SimpleUploadedFile("a.jpg", jpeg()))
    decor = decors.update_decor(decor, owner, data={"landmarks": None})
    image = decors.add_image(decor, owner, SimpleUploadedFile("b.jpg", jpeg()))
    assert (image.view, image.camera(), image.outdated()) == (None, None, False)
    assert isinstance(image, DecorImage)
    assert io.BytesIO(photo.framed(jpeg())).getvalue()

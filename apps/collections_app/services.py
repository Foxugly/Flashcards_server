"""Owner-side writes (spec §3-5, §4bis), each logged in the same transaction."""

from __future__ import annotations

import re
from typing import Any

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.text import slugify

from apps.ai.translate import translate_names
from apps.api_auth.sessions import revoke_refresh_tokens
from apps.audit.recorder import ChangeRecorder
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import (
    CardStatus,
    Category,
    Collection,
    CollectionMember,
    OwnershipTransfer,
    StatusTransition,
    validate_languages,
)
from apps.collections_app.permissions import is_owner
from apps.collections_app.texts import check_languages, texts, write_texts
from apps.illustrations import markers, presets, shapes, terrain
from apps.illustrations import texts as ai_texts


def _require_owner(actor: Any, collection: Collection) -> None:
    if not is_owner(actor, collection):
        raise forbidden("Only the collection owner can do this.")


# --- collection --------------------------------------------------------------


#: What a new collection takes from the one it copies.
COPIED = (
    "preset",
    "ai_texts",
    "terrain",
    "marker_levels",
    "marker_shapes",
    "marker_elements",
    "image_guidelines",
    "image_avoid",
)
#: Collection-wide illustration texts and their maximum length.
IMAGE_TEXT_LIMITS = {"image_guidelines": 12000, "image_avoid": 2000}


def _check_slug(slug: Any) -> None:
    """One letter is refused: `/c/play` is a page of the site, not a game."""
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]{2,80}", slug):
        raise ServiceError(
            "invalid_slug", "A slug has 2 to 80 lowercase letters, digits or dashes."
        )
    if Collection.objects.filter(slug=slug).exists():
        raise ServiceError("slug_taken", f"The slug {slug!r} is already used.")


def _check_shapes_in_use(
    c: Collection, drawn: list[shapes.Shape], *, keep_elements: bool
) -> None:
    gone = {s["key"] for s in markers.shapes_of(c)} - {s["key"] for s in drawn}
    if not gone:
        return
    users = [e["name"] for e in markers.elements_of(c) if e["kind"] in gone]
    if not keep_elements:
        users = []
    placed = c.cards.exclude(markers=[]).order_by("number")
    for code, row in placed.values_list("code", "markers"):
        if any(m["kind"] in gone for m in row):
            users.append(code)
    if users:
        # The settings screen shows what follows the colon.
        raise ServiceError("shape_in_use", f"Used by: {', '.join(users)}")


@transaction.atomic
def update_collection(
    collection: Collection, actor: Any, *, data: dict[str, Any]
) -> Collection:
    _require_owner(actor, collection)
    c = Collection.objects.select_for_update().get(pk=collection.pk)
    rec = ChangeRecorder(actor, c)
    if "slug" in data and data["slug"] != c.slug:
        # The former address stops working, for the players too.
        _check_slug(data["slug"])
        rec.field(c, "slug", c.slug, data["slug"], object_type="collection")
        c.slug = data["slug"]
    if "languages" in data:
        try:
            validate_languages(data["languages"])
        except ValidationError as exc:
            raise ServiceError("invalid_languages", " ".join(exc.messages)) from exc
        # Removing a language keeps its texts: they come back if it is re-added.
        rec.field(
            c, "languages", c.languages, data["languages"], object_type="collection"
        )
        c.languages = list(data["languages"])
    if "max_level" in data:
        level = data["max_level"]
        if (
            not isinstance(level, int)
            or isinstance(level, bool)
            or not 1 <= level <= 10
        ):
            raise ServiceError(
                "level_out_of_range", "max_level must be between 1 and 10."
            )
        if c.cards.filter(level__gt=level).exists():
            raise ServiceError("level_in_use", "Some cards use a higher level.")
        rec.field(c, "max_level", c.max_level, level, object_type="collection")
        c.max_level = level
    if "play_access" in data:
        who = data["play_access"]
        if who not in dict(Collection.PLAY_ACCESS):
            raise ServiceError("invalid_play_access", "Unknown player access.")
        rec.field(c, "play_access", c.play_access, who, object_type="collection")
        c.play_access = who
    rebuild = False
    if "code_prefix" in data:
        prefix = data["code_prefix"]
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Z0-9]{1,10}", prefix):
            raise ServiceError(
                "invalid_code_prefix",
                "A prefix has 1 to 10 uppercase letters or digits.",
            )
        if rec.field(c, "code_prefix", c.code_prefix, prefix, object_type="collection"):
            c.code_prefix = prefix
            rebuild = True
    if "code_digits" in data:
        digits = data["code_digits"]
        if (
            not isinstance(digits, int)
            or isinstance(digits, bool)
            or not 1 <= digits <= 6
        ):
            raise ServiceError(
                "invalid_code_digits", "code_digits must be between 1 and 6."
            )
        if rec.field(c, "code_digits", c.code_digits, digits, object_type="collection"):
            c.code_digits = digits
            rebuild = True
    for field, limit in IMAGE_TEXT_LIMITS.items():
        if field in data:
            value = data[field]
            if not isinstance(value, str) or len(value) > limit:
                raise ServiceError(
                    f"invalid_{field}",
                    f"{field} is text of {limit} characters at most.",
                )
            if rec.field(c, field, getattr(c, field), value, object_type="collection"):
                setattr(c, field, value)
    if "preset" in data:
        if data["preset"] not in presets.NAMES:
            raise ServiceError("invalid_preset", "Unknown preset.")
        if c.marker_shapes is None and "marker_shapes" not in data:
            drawn = presets.load(data["preset"])["shapes"]
            # The preset's elements come with its shapes: only the cards count.
            _check_shapes_in_use(c, drawn, keep_elements=c.marker_elements is not None)
        rec.field(c, "preset", c.preset, data["preset"], object_type="collection")
        c.preset = data["preset"]
    if "ai_texts" in data:
        changed = ai_texts.merged(c, data["ai_texts"])
        rec.field(c, "ai_texts", c.ai_texts, changed, object_type="collection")
        c.ai_texts = changed
    if "terrain" in data:
        land = terrain.changed(c, data["terrain"])
        rec.field(c, "terrain", c.terrain, land, object_type="collection")
        c.terrain = land
    if "marker_levels" in data:
        levels = shapes.parse_levels(data["marker_levels"])
        if "marker_shapes" not in data:
            keys = {lv["key"] for lv in levels}
            on = [s["name"] for s in markers.shapes_of(c) if s["level"] not in keys]
            if on:
                raise ServiceError("level_in_use", f"Used by: {', '.join(on)}")
        old = c.marker_levels
        rec.field(c, "marker_levels", old, levels, object_type="collection")
        c.marker_levels = levels
    if "marker_shapes" in data:
        drawn = shapes.parse(data["marker_shapes"], markers.levels_of(c))
        _check_shapes_in_use(c, drawn, keep_elements="marker_elements" not in data)
        old = c.marker_shapes
        rec.field(c, "marker_shapes", old, drawn, object_type="collection")
        c.marker_shapes = drawn
    if "marker_elements" in data:
        elements = markers.parse_elements(data["marker_elements"], markers.shapes_of(c))
        old = c.marker_elements
        rec.field(c, "marker_elements", old, elements, object_type="collection")
        c.marker_elements = elements
    c.save()
    if rebuild:
        from apps.cards.codes import rebuild_codes

        rebuild_codes(c)
    if "translations" in data:
        check_languages([code for code in ("fr", "nl", "en")], data["translations"])
        write_texts(
            c,
            ("name", "description"),
            data["translations"],
            rec,
            object_type="collection",
        )
    rec.flush()
    collection.refresh_from_db()
    return collection


@transaction.atomic
def set_image_plan(collection: Collection, actor: Any, upload: Any) -> Collection:
    """The plan sent with every illustration; the previous file is kept."""
    from apps.cards.images import clean_image

    _require_owner(actor, collection)
    content = clean_image(upload)
    if content.name.endswith(".svg"):
        raise ServiceError("image_format", "The plan is a JPEG, PNG or WebP image.")
    c = Collection.objects.select_for_update().get(pk=collection.pk)
    old = c.image_plan.name or None
    c.image_plan.save(content.name, content, save=False)
    return _save_plan(collection, c, actor, old)


@transaction.atomic
def clear_image_plan(collection: Collection, actor: Any) -> Collection:
    _require_owner(actor, collection)
    c = Collection.objects.select_for_update().get(pk=collection.pk)
    old = c.image_plan.name or None
    c.image_plan = ""
    return _save_plan(collection, c, actor, old)


def _save_plan(
    collection: Collection, fresh: Collection, actor: Any, old: str | None
) -> Collection:
    rec = ChangeRecorder(actor, fresh)
    rec.field(
        fresh,
        "image_plan",
        old,
        fresh.image_plan.name or None,
        object_type="collection",
    )
    fresh.save()
    rec.flush()
    collection.refresh_from_db()
    return collection


# --- members -----------------------------------------------------------------


@transaction.atomic
def add_member(
    collection: Collection,
    actor: Any,
    email: str,
    role: str = CollectionMember.MODERATOR,
) -> CollectionMember:
    _require_owner(actor, collection)
    if role != CollectionMember.MODERATOR:
        raise ServiceError("invalid_role", "Members are added as moderators.")
    user = (
        get_user_model()
        .objects.filter(
            email=str(email).strip().lower(), email_confirmed=True, is_active=True
        )
        .first()
    )
    if user is None:
        raise ServiceError("user_not_found", "No confirmed account with this email.")
    if collection.members.filter(user=user).exists():
        raise ServiceError("already_member", "This person is already a member.")
    member = CollectionMember.objects.create(
        collection=collection, user=user, role=role
    )
    # Their current sessions skipped the second factor (they were a plain
    # account): sign them out so the next login goes through TOTP.
    revoke_refresh_tokens(user.pk)
    rec = ChangeRecorder(actor, collection)
    rec.created(member, {"user": user.email, "role": role}, object_type="member")
    rec.flush()
    return member


@transaction.atomic
def remove_member(collection: Collection, actor: Any, member_id: int) -> None:
    _lock(collection)  # serialises with accept_transfer (S1: never zero owners)
    _require_owner(actor, collection)
    member = (
        collection.members.select_for_update()
        .select_related("user")
        .filter(pk=member_id)
        .first()
    )
    if member is None:
        raise ServiceError("member_not_found", "No such member.", 404)
    if member.role == CollectionMember.OWNER:
        raise ServiceError("cannot_remove_owner", "The owner cannot be removed.")
    rec = ChangeRecorder(actor, collection)
    rec.action(
        member,
        "delete",
        object_type="member",
        before={"user": member.user.email, "role": member.role},
    )
    # A proposal aimed at the removed moderator goes with them.
    OwnershipTransfer.objects.filter(
        collection=collection, to_user=member.user
    ).delete()
    member.delete()
    rec.flush()


# --- categories --------------------------------------------------------------


@transaction.atomic
def create_category(
    collection: Collection,
    actor: Any,
    *,
    translations: dict[str, Any],
    sort_order: int = 0,
) -> Category:
    _require_owner(actor, collection)
    check_languages(collection.languages, translations)
    category = Category.objects.create(
        collection=collection, sort_order=int(sort_order)
    )
    write_texts(category, ("name",), translations, None, object_type="category")
    rec = ChangeRecorder(actor, collection)
    rec.created(
        category,
        {"sort_order": category.sort_order, "translations": translations},
        object_type="category",
    )
    rec.flush()
    return category


@transaction.atomic
def update_category(
    category: Category, actor: Any, *, data: dict[str, Any]
) -> Category:
    collection = category.collection
    _require_owner(actor, collection)
    rec = ChangeRecorder(actor, collection)
    if "sort_order" in data:
        rec.field(
            category,
            "sort_order",
            category.sort_order,
            int(data["sort_order"]),
            object_type="category",
        )
        category.sort_order = int(data["sort_order"])
        category.save()
    if "translations" in data:
        check_languages(collection.languages, data["translations"])
        write_texts(
            category, ("name",), data["translations"], rec, object_type="category"
        )
    rec.flush()
    return category


#: Sent to Claude in one call; the next click takes the following ones.
TRANSLATE_MAX = 60


def _missing_names(category: Category, languages: list[str]) -> list[str]:
    names = texts(category, ("name",))
    return [k for k in languages if not (names.get(k, {}).get("name") or "").strip()]


def translate_categories(collection: Collection, actor: Any) -> None:
    """Claude fills the names that are missing; a written name is never replaced."""
    _require_owner(actor, collection)
    ref, languages = collection.reference_language, collection.languages
    todo = [
        c
        for c in collection.categories.prefetch_related("translations")
        if (missing := _missing_names(c, languages)) and ref not in missing
    ][:TRANSLATE_MAX]
    if not todo:
        return
    known = [
        {k: v["name"] for k, v in texts(c, ("name",)).items() if v.get("name")}
        for c in todo
    ]
    max_length = Category.translations.field.model._meta.get_field("name").max_length
    found = translate_names(collection, actor, known, max_length=max_length)
    # Claude took a few seconds: look again at what is missing.
    with transaction.atomic():
        fresh = collection.categories.select_for_update().in_bulk([c.pk for c in todo])
        for old, names in zip(todo, found, strict=True):
            category = fresh.get(old.pk)
            if category and (missing := _missing_names(category, languages)):
                values = {lang: {"name": names[lang]} for lang in missing}
                update_category(category, actor, data={"translations": values})


@transaction.atomic
def delete_category(category: Category, actor: Any) -> None:
    collection = category.collection
    _require_owner(actor, collection)
    if category.cards.exists():
        raise ServiceError("category_in_use", "Cards still use this category.")
    rec = ChangeRecorder(actor, collection)
    rec.action(
        category,
        "delete",
        object_type="category",
        before={"sort_order": category.sort_order},
    )
    category.delete()
    rec.flush()


# --- workflow ----------------------------------------------------------------


def _status(collection: Collection, key: str) -> CardStatus:
    status = collection.statuses.filter(key=key).first()
    if status is None:
        raise ServiceError("status_not_found", f"No status {key!r}.", 404)
    return status


def _status_snapshot(status: CardStatus) -> dict[str, Any]:
    return {
        "key": status.key,
        "sort_order": status.sort_order,
        "color": status.color,
        "is_initial": status.is_initial,
        "allows_active": status.allows_active,
    }


@transaction.atomic
def create_status(
    collection: Collection,
    actor: Any,
    *,
    key: str,
    translations: dict[str, Any],
    sort_order: int = 0,
    color: str = "#64748B",
    allows_active: bool = False,
) -> CardStatus:
    _require_owner(actor, collection)
    key = slugify(key).replace("-", "_")
    if not key:
        raise ServiceError("invalid_key", "A status needs a key.")
    if collection.statuses.filter(key=key).exists():
        raise ServiceError("status_key_taken", f"The status {key!r} exists already.")
    check_languages(collection.languages, translations)
    status = CardStatus(
        collection=collection,
        key=key,
        sort_order=int(sort_order),
        color=color,
        allows_active=bool(allows_active),
    )
    try:
        status.full_clean(exclude=["collection"])
    except ValidationError as exc:
        raise ServiceError("invalid_status", " ".join(exc.messages)) from exc
    status.save()
    write_texts(status, ("name",), translations, None, object_type="status")
    rec = ChangeRecorder(actor, collection)
    rec.created(
        status,
        {**_status_snapshot(status), "translations": translations},
        object_type="status",
    )
    rec.flush()
    return status


@transaction.atomic
def update_status(
    status: CardStatus, actor: Any, *, data: dict[str, Any]
) -> CardStatus:
    collection = status.collection
    _require_owner(actor, collection)
    rec = ChangeRecorder(actor, collection)
    for name in ("sort_order", "color", "allows_active"):
        if name in data:
            value = data[name]
            value = (
                int(value)
                if name == "sort_order"
                else bool(value)
                if name == "allows_active"
                else str(value)
            )
            rec.field(status, name, getattr(status, name), value, object_type="status")
            setattr(status, name, value)
    try:
        status.full_clean(
            exclude=["collection"], validate_unique=False, validate_constraints=False
        )
    except ValidationError as exc:
        raise ServiceError("invalid_status", " ".join(exc.messages)) from exc
    status.save()
    if "allows_active" in data:
        _sync_cards_with_status(status, actor, rec)
    if "translations" in data:
        check_languages(collection.languages, data["translations"])
        write_texts(status, ("name",), data["translations"], rec, object_type="status")
    rec.flush()
    return status


def _sync_cards_with_status(
    status: CardStatus, actor: Any, rec: ChangeRecorder
) -> None:
    from apps.cards.models import Flashcard

    if not status.allows_active:
        for card in Flashcard.objects.select_for_update().filter(
            status=status, active=True
        ):
            rec.field(
                card, "active", True, False, object_type="flashcard", flashcard=card
            )
        Flashcard.objects.filter(status=status, active=True).update(
            active=False, updated_by=actor
        )
    Flashcard.objects.filter(status=status).update(
        status_allows_active=status.allows_active
    )


@transaction.atomic
def set_initial_status(collection: Collection, actor: Any, key: str) -> CardStatus:
    _require_owner(actor, collection)
    target = _status(collection, key)
    current = collection.statuses.filter(is_initial=True).first()
    if current is not None and current.pk == target.pk:
        return target
    rec = ChangeRecorder(actor, collection)
    if current is not None:
        current.is_initial = False
        current.save(update_fields=["is_initial"])
        rec.field(current, "is_initial", True, False, object_type="status")
    target.is_initial = True
    target.save(update_fields=["is_initial"])
    rec.field(target, "is_initial", False, True, object_type="status")
    rec.flush()
    return target


@transaction.atomic
def delete_status(status: CardStatus, actor: Any) -> None:
    collection = status.collection
    _require_owner(actor, collection)
    if status.is_initial or status.cards.exists():
        raise ServiceError(
            "status_in_use_or_initial",
            "The initial status, or a status still used by cards, cannot be deleted.",
        )
    rec = ChangeRecorder(actor, collection)
    rec.action(status, "delete", object_type="status", before=_status_snapshot(status))
    status.delete()  # its transitions go with it (CASCADE)
    rec.flush()


def _transition_snapshot(t: StatusTransition) -> dict[str, Any]:
    return {
        "from": t.from_status.key,
        "to": t.to_status.key,
        "allowed_roles": t.allowed_roles,
    }


def _check_roles(value: Any) -> str:
    if value not in (StatusTransition.OWNER, StatusTransition.OWNER_MODERATOR):
        raise ServiceError(
            "invalid_roles", "allowed_roles is 'owner' or 'owner_moderator'."
        )
    return str(value)


@transaction.atomic
def create_transition(
    collection: Collection,
    actor: Any,
    *,
    from_key: str,
    to_key: str,
    allowed_roles: str = StatusTransition.OWNER_MODERATOR,
    translations: dict[str, Any] | None = None,
) -> StatusTransition:
    _require_owner(actor, collection)
    source, target = _status(collection, from_key), _status(collection, to_key)
    if source.pk == target.pk:
        raise ServiceError(
            "invalid_transition", "A transition joins two different statuses."
        )
    if StatusTransition.objects.filter(from_status=source, to_status=target).exists():
        raise ServiceError("transition_exists", "This transition exists already.")
    translations = translations or {}
    check_languages(collection.languages, translations)
    try:
        t = StatusTransition.objects.create(
            collection=collection,
            from_status=source,
            to_status=target,
            allowed_roles=_check_roles(allowed_roles),
        )
    except IntegrityError as exc:  # concurrent duplicate
        raise ServiceError(
            "transition_exists", "This transition exists already."
        ) from exc
    write_texts(t, ("label",), translations, None, object_type="status")
    rec = ChangeRecorder(actor, collection)
    rec.created(
        t,
        {**_transition_snapshot(t), "translations": translations},
        object_type="status",
    )
    rec.flush()
    return t


@transaction.atomic
def update_transition(
    t: StatusTransition, actor: Any, *, data: dict[str, Any]
) -> StatusTransition:
    collection = t.collection
    _require_owner(actor, collection)
    rec = ChangeRecorder(actor, collection)
    if "allowed_roles" in data:
        roles = _check_roles(data["allowed_roles"])
        rec.field(t, "allowed_roles", t.allowed_roles, roles, object_type="status")
        t.allowed_roles = roles
        t.save()
    if "translations" in data:
        check_languages(collection.languages, data["translations"])
        write_texts(t, ("label",), data["translations"], rec, object_type="status")
    rec.flush()
    return t


@transaction.atomic
def delete_transition(t: StatusTransition, actor: Any) -> None:
    collection = t.collection
    _require_owner(actor, collection)
    rec = ChangeRecorder(actor, collection)
    rec.action(t, "delete", object_type="status", before=_transition_snapshot(t))
    t.delete()
    rec.flush()


@transaction.atomic
def create_collection(
    actor: Any,
    *,
    slug: str,
    code_prefix: str,
    translations: dict[str, Any],
    owner_email: str | None = None,
    languages: list[str] | None = None,
    max_level: int = 3,
    preset: str = presets.DEFAULT,
    copy_from: str | None = None,
) -> Collection:
    """A new collection, its owner and the default workflow (spec §11).

    The superadmin may create for anyone and has no limit. Any other confirmed
    account creates for itself, within `max_collections` (owned collections
    are counted, under a row lock on the account so two requests cannot both
    take the last place). `copy_from`: an own collection whose illustration settings
    are the starting point, instead of a preset.
    """
    from apps.collections_app.workflow import install_default_workflow

    user_model = get_user_model()
    if getattr(actor, "is_superuser", False):
        owner = actor
        if owner_email:
            owner = user_model.objects.filter(
                email=str(owner_email).strip().lower(),
                email_confirmed=True,
                is_active=True,
            ).first()
            if owner is None:
                raise ServiceError(
                    "user_not_found", "No confirmed account with this email."
                )
    else:
        if not getattr(actor, "email_confirmed", False):
            raise forbidden("Confirm your email address first.")
        if owner_email and str(owner_email).strip().lower() != actor.email:
            raise forbidden("You can only create a collection for yourself.")
        owner = user_model.objects.select_for_update().get(pk=actor.pk)
        owned = CollectionMember.objects.filter(
            user=owner, role=CollectionMember.OWNER
        ).count()
        if owned >= owner.max_collections:
            raise ServiceError(
                "collection_limit_reached",
                "You cannot own more collections: ask for a higher limit.",
            )
    _check_slug(slug)
    if preset not in presets.NAMES:
        raise ServiceError("invalid_preset", "Unknown preset.")
    collection = Collection(
        slug=slug, code_prefix=code_prefix, max_level=max_level, preset=preset
    )
    if copy_from:
        model = Collection.objects.filter(slug=copy_from).first()
        if model is None or not is_owner(actor, model):
            raise ServiceError("invalid_preset", "Unknown collection.")
        for name in COPIED:
            setattr(collection, name, getattr(model, name))
    if languages is not None:
        collection.languages = list(languages)
    check_languages(["fr", "nl", "en"], translations)
    if not any((v or {}).get("name") for v in translations.values()):
        raise ServiceError("name_required", "A collection needs a name.")
    try:
        collection.full_clean()
    except ValidationError as exc:
        raise ServiceError("invalid_collection", " ".join(exc.messages)) from exc
    collection.save()
    write_texts(
        collection,
        ("name", "description"),
        translations,
        None,
        object_type="collection",
    )
    CollectionMember.objects.create(
        collection=collection, user=owner, role=CollectionMember.OWNER
    )
    # Owners need the second factor: their current sessions skipped it.
    revoke_refresh_tokens(owner.pk)
    install_default_workflow(collection)
    rec = ChangeRecorder(actor, collection)
    rec.created(
        collection,
        {
            "slug": slug,
            "code_prefix": code_prefix,
            "languages": collection.languages,
            "owner": owner.email,
        },
        object_type="collection",
    )
    rec.flush()
    return collection


# --- ownership transfer (spec §11) ---------------------------------------------


def _lock(collection: Collection) -> None:
    """Row lock on the collection: member removals and transfers run one at a time."""
    Collection.objects.select_for_update().filter(pk=collection.pk).first()


def _no_pending() -> ServiceError:
    return ServiceError("no_pending_transfer", "There is no transfer waiting for you.")


def owned_count(user: Any) -> int:
    return CollectionMember.objects.filter(
        user=user, role=CollectionMember.OWNER
    ).count()


@transaction.atomic
def propose_transfer(
    collection: Collection, actor: Any, member_id: int
) -> OwnershipTransfer:
    """The owner offers the collection to one of its moderators."""
    _lock(collection)
    owner = collection.members.filter(role=CollectionMember.OWNER).first()
    if owner is None or owner.user_id != getattr(actor, "pk", None):
        raise forbidden("Only the owner can hand the collection over.")
    target = collection.members.select_related("user").filter(pk=member_id).first()
    if target is None or target.role != CollectionMember.MODERATOR:
        raise ServiceError("not_a_moderator", "The collection goes to a moderator.")
    if OwnershipTransfer.objects.filter(collection=collection).exists():
        raise ServiceError("transfer_pending", "A transfer is already waiting.")
    try:
        with transaction.atomic():
            transfer = OwnershipTransfer.objects.create(
                collection=collection, from_user=actor, to_user=target.user
            )
    except IntegrityError as exc:  # one proposal per collection
        raise ServiceError(
            "transfer_pending", "A transfer is already waiting."
        ) from exc
    rec = ChangeRecorder(actor, collection)
    rec.field(
        target, "transfer_proposed", None, target.user.email, object_type="member"
    )
    rec.flush()
    return transfer


def _pending_for(collection: Collection, **who: Any) -> OwnershipTransfer:
    transfer = (
        OwnershipTransfer.objects.select_for_update()
        .select_related("to_user", "from_user")
        .filter(collection=collection, **who)
        .first()
    )
    if transfer is None:
        raise _no_pending()
    return transfer


@transaction.atomic
def cancel_transfer(collection: Collection, actor: Any) -> None:
    _lock(collection)
    transfer = _pending_for(collection, from_user=actor)
    rec = ChangeRecorder(actor, collection)
    rec.field(
        collection,
        "transfer_cancelled",
        transfer.to_user.email,
        None,
        object_type="member",
    )
    transfer.delete()
    rec.flush()


@transaction.atomic
def decline_transfer(collection: Collection, actor: Any) -> None:
    _lock(collection)
    transfer = _pending_for(collection, to_user=actor)
    rec = ChangeRecorder(actor, collection)
    rec.field(collection, "transfer_declined", actor.email, None, object_type="member")
    transfer.delete()
    rec.flush()


@transaction.atomic
def accept_transfer(collection: Collection, actor: Any) -> Collection:
    """The moderator takes the collection over; the old owner becomes moderator."""
    _lock(collection)
    transfer = _pending_for(collection, to_user=actor)
    target = get_user_model().objects.select_for_update().get(pk=actor.pk)
    if not target.is_superuser and owned_count(target) >= target.max_collections:
        raise ServiceError(
            "collection_limit_reached", "You cannot own more collections."
        )
    members = {
        m.user_id: m
        for m in collection.members.select_for_update().filter(
            user_id__in=[transfer.from_user_id, target.pk]
        )
    }
    old, new = members.get(transfer.from_user_id), members.get(target.pk)
    if old is None or new is None or old.role != CollectionMember.OWNER:
        raise _no_pending()
    rec = ChangeRecorder(actor, collection)
    # Demote first: one owner per collection at every statement.
    old.role = CollectionMember.MODERATOR
    old.save(update_fields=["role"])
    new.role = CollectionMember.OWNER
    new.save(update_fields=["role"])
    rec.field(old, "role", "owner", "moderator", object_type="member")
    rec.field(new, "role", "moderator", "owner", object_type="member")
    transfer.delete()
    rec.flush()
    return collection

# Ownership, quota and collection screen — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use `- [ ]`.

**Goal:** spec §11 — any confirmed account creates collections within `max_collections` (default 0),
the owner can hand the collection over to a moderator who accepts, the superadmin edits limits,
and the SPA gets a 3-tab collection screen.

**Spec:** `docs/superpowers/specs/2026-12-06-flashcards-design.md` §11.

## Global Constraints
- Server branch `feat/ownership-quota`; SPA branch `feat/collection-screen` (from `feat/spa-phase1`).
- Error codes: `collection_limit_reached`, `transfer_pending`, `not_a_moderator`, `no_pending_transfer`.
- Every transfer step writes a ChangeLog row (`object_type="member"`).

## Review Focus
1. Two acceptances racing / accepting after the owner cancelled → only one outcome, 400 `no_pending_transfer` for the other.
2. A moderator at their limit accepts → 400 `collection_limit_reached`, nothing changes.
3. The proposed moderator is removed → the proposal disappears.
4. A player (limit 0) calls `POST /collections/` directly → 400 `collection_limit_reached`.
5. A brand-new owner's token has no `mfa` claim → collection routes answer 403 `mfa_required` (existing rule) and the SPA sends them to /login.

### Task S1: `User.max_collections` + creation for confirmed users
- `accounts.User.max_collections = PositiveIntegerField(default=0)`; `UserSerializer` exposes `max_collections` (read-only) and `owned_collections` (count).
- `services.create_collection`: actor must be superuser **or** `email_confirmed` with `owned < max_collections`; non-superusers are the owner themselves (`owner_email` ignored/forbidden unless superuser). `CollectionCreateSerializer.owner_email` becomes optional.
- `manage.py set_collection_limit <email> <n>`.
- Tests: player limit 0 → `collection_limit_reached`; limit 1 → creates, becomes owner, second → refused; superuser unlimited and may name another owner; non-superuser cannot set `owner_email` to someone else.

### Task S2: Ownership transfer
- Model `OwnershipTransfer(collection, from_user, to_user, created_at)`; partial unique: one per collection.
- Services: `propose_transfer(collection, actor, member_id)` (owner; target must be a moderator; `transfer_pending` if one exists), `cancel_transfer(collection, actor)` (owner), `decline_transfer(collection, actor)` (target), `accept_transfer(collection, actor)` (target; row-lock; limit check; swap roles in one transaction; delete the proposal). `remove_member` deletes a proposal aimed at that member.
- API: `GET/POST/DELETE /collections/{slug}/transfer/` (owner: view / propose `{member_id}` / cancel), `POST …/transfer/accept/`, `POST …/transfer/decline/` (target), `GET /transfers/incoming/` (my pending proposals).
- `CollectionOut` gains `pending_transfer: {to_email, created_at} | null`.
- Tests: full happy path with log rows; cancel; decline; accept twice; limit refusal; removed target clears proposal; stranger 404.

### Task S3: Superadmin accounts API
- `GET /api/v1/admin/users/?q=` (superuser, paginated, email icontains) → `{id, email, first_name, last_name, email_confirmed, max_collections, owned_collections}`; `PATCH /api/v1/admin/users/{id}/` `{max_collections}`.
- Tests: non-superuser 403; search; patch.

### Task S4: schema, PR, merge (after Renaud's OK).

### Task F1: SPA — create for everyone within quota
- Collections list: « n / limite » line; green add button for superuser **or** `owned < max`, disabled with hint at the limit; create form without `owner_email` for non-superusers; after create → `/c/:slug/settings`.
- Incoming transfers block on the list (Accepter / Refuser).

### Task F2: SPA — 3-tab collection screen
- `/c/:slug/settings` → `p-tabs` Options (general + categories) / Statuts et workflow (statuses + transitions) / Membres (members + transfer), active tab in `?tab=`.

### Task F3: SPA — superadmin « Comptes » page (`/admin/accounts`): search, edit limit; user-menu entry for superusers.

### Task F4: regenerate client, PR.

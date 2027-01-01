# Flashcards_server on the box (flashcards-api.foxugly.com)

Backend of Flashcards: gunicorn on `127.0.0.1:8015` (no Celery: mails leave on a background
thread of the worker), running as the dedicated Unix user **`flashcards`** (not `django`, not
in `www-data`). The code lives in **`/srv/flashcards/Flashcards_server`**
(`flashcards:flashcards 750`), outside `/var/www/django_websites`, so no `django` site can read
or replace it. Ported from `Fleet_server/deploy/` (same model; plan:
`docs/superpowers/plans/2026-12-06-deploy.md`).

| What | Where on the box | Source in this repo |
|---|---|---|
| App tree (bundle, `.venv`, `.venv.prev`) | `/srv/flashcards/Flashcards_server` | CI bundle: `git archive` + `RELEASE` |
| Card images (uploads) | `/srv/flashcards/media` (`flashcards:www-data 2750`, files 640) | created by the privileged step |
| Units | `/etc/systemd/system/flashcards-{env-fetch,gunicorn}.service` | `deploy/systemd/` |
| Config script (root) | `/usr/local/sbin/flashcards-env-fetch.sh` | `deploy/fetch-env-from-ssm.sh` |
| Privileged deploy step (root) | `/usr/local/sbin/flashcards-deploy-privileged.sh` | `deploy/flashcards-deploy-privileged.sh` |
| App deploy step (flashcards) | root-owned temp copy, per deploy | `deploy/ssm-deploy.sh` |
| vhost (+ rate-limit zone `flashcards_auth`, `/media/`) | `/etc/nginx/sites-available/flashcards-api.foxugly.com` | `deploy/nginx/flashcards-api.foxugly.com` |
| Configuration | SSM `/flashcards/prod/*` → `/run/flashcards/.env` (`640 flashcards:flashcards`, dir `750 root:flashcards`) | `deploy/ssm-cloudshell.sh` |
| Root's mirror | `/var/lib/fleet-deploy/Flashcards_server.git` (`root:root 700`) | fetched by the pipeline |

`/var/lib/fleet-deploy` is the box-wide mirror directory (the `fleet-` prefix belongs to
box-wide units and paths). Everything else is `flashcards`: user, PostgreSQL role and database,
SSM `/flashcards/prod`, Redis db 13, IAM `flashcards-deploy`.

## How a deploy runs

A push to `main` runs CI, then `.github/workflows/deploy.yml` (OIDC role `flashcards-deploy`):

1. CI builds the bundle (`git archive` + `RELEASE` = SHA) and uploads it to
   `s3://foxugly-deploy/builds/flashcards-server/<sha>.tar.gz`.
2. SSM, as root (`set -eu` first): fetch the mirror at the SHA, install
   `flashcards-deploy-privileged.sh` from it and run it with `<mirror> <sha>`. It creates
   `/srv/flashcards/Flashcards_server` and `/srv/flashcards/media`, installs the config script,
   the units (daemon-reload only on a change) and the vhost (`nginx -t`, rollback to
   `.deploybak` on failure), starts `flashcards-env-fetch` and checks `/run/flashcards/.env`.
3. Root downloads the bundle into a `mktemp -d`; `flashcards` extracts it into
   `/srv/flashcards/Flashcards_server/.bundle-new`.
4. Root copies `ssm-deploy.sh` from the mirror into a root-owned temp file and runs
   `sudo -u flashcards bash <tmp> /srv/flashcards/Flashcards_server/.bundle-new <sha>`: a fresh
   `.venv.new` (`/usr/bin/python3.14 -m venv`, hashed lock, `pip check`), then with that venv
   and the new code `check --deploy` and only then `migrate`, then the swap of code and venv
   together (`.venv` → `.venv.prev`, `.venv.new` → `.venv`). A failure stops before the swap:
   the old code and the old `.venv` keep serving, `.venv.new` is removed, the workflow goes red.
   `.venv.prev` is **not a rollback** (rollback = revert on `main`, below). The unit runs
   `.venv/bin/python -m gunicorn`: a renamed venv keeps stale console-script shebangs.
   No `collectstatic`: no admin, no static files to serve.
5. Root restarts `flashcards-gunicorn`, checks `/health/` locally, then re-applies the
   permissions of the code tree (`chown -R -h`, `chmod -R g-w,o-rwx`), then CI checks
   `https://flashcards-api.foxugly.com/health/` returns the SHA.

**Card images survive every deploy**: `/srv/flashcards/media` is outside the code tree, so the
bundle swap and the pipeline's `chown`/`chmod` never reach it; the privileged step only
(re)asserts the top directory (`install -d -o flashcards -g www-data -m 2750`, refused if it is
a symlink). New files are 640 / dirs 750 (`UMask=0027`) and inherit `www-data` through setgid,
so nginx reads them and nothing else does. gunicorn may write there (`ReadWritePaths=`) under
`ProtectSystem=full`.

Root never runs anything from `/srv/flashcards/Flashcards_server` and installs nothing from it
(OPERATIONS.md §3.10/§3.11). `flashcards` has no sudo grant: root does every restart.

## One-time bootstrap (plan Part B)

Every step touches production: do it with Renaud's go, in this order.

### 0. Preflight (read-only, on the box)

```bash
ss -lntp | grep -c ':8015 '                        # 0
sudo nginx -T 2>/dev/null | grep -c flashcards-api # 0
/usr/bin/python3.14 --version                     # 3.14.x
redis-cli -n 13 dbsize                             # 0
id flashcards                                      # "no such user" before step 3
free -m                                            # room for MemoryMax=512M
```

### 1. DNS (admin, CloudShell)

```bash
ZONE=$(aws route53 list-hosted-zones-by-name --dns-name foxugly.com --query 'HostedZones[?Name==`foxugly.com.`].Id' --output text)
for h in flashcards-api flashcards; do
  aws route53 change-resource-record-sets --hosted-zone-id "$ZONE" --change-batch \
    '{"Comment":"Flashcards","Changes":[{"Action":"CREATE","ResourceRecordSet":{"Name":"'"$h"'.foxugly.com","Type":"A","TTL":300,"ResourceRecords":[{"Value":"54.229.220.110"}]}}]}'
done
```

TLS: the wildcard `foxugly.com` lineage already covers both names.

### 2. IAM (admin, CloudShell, never from the box)

```bash
bash deploy/iam-cloudshell.sh
```

Creates or updates `flashcards-deploy` (repo id 1485791648) and `flashcards-frontend-deploy`
(repo id 1485791719), both `sub` forms, environment `production`, and extends
`SsmReadFleetAppConfig` in `foxugly-fleet-app-config` (role `foxugly-fleet-ec2`) with
`/flashcards/prod`, `/flashcards/prod/*`, `/flashcards-frontend/prod`, `/flashcards-frontend/prod/*`.
The previous policy is saved to `~/foxugly-fleet-app-config.<timestamp>.json`. Copy the two
printed ARNs for step 6.

### 3. Unix user and PostgreSQL (root, on the box)

```bash
# System user, its own group `flashcards` (NOT www-data, which reads every other site's
# .env), no login shell and no home.
adduser --system --group --home /nonexistent --no-create-home --shell /usr/sbin/nologin flashcards
install -d -o root -g root -m 755 /srv/flashcards
install -d -o flashcards -g flashcards -m 750 /srv/flashcards/Flashcards_server   # the deploy does it too
install -d -o flashcards -g www-data -m 2750 /srv/flashcards/media                # the deploy does it too

openssl rand -base64 33 | tr -d '\n' > /root/flashcards-db-password && chmod 600 /root/flashcards-db-password
sudo -u postgres psql <<SQL
CREATE ROLE flashcards LOGIN PASSWORD '$(cat /root/flashcards-db-password)';
CREATE DATABASE flashcards OWNER flashcards;
\c flashcards
ALTER SCHEMA public OWNER TO flashcards;
SQL
```

The weekly `fleet-db-backup.timer` (§3.23) picks the new database up by itself. Redis db 13
needs nothing. Card images are on the prod volume, covered by the weekly DLM snapshot.

### 4. SSM `/flashcards/prod/*` and `/flashcards-frontend/prod/*` (admin, CloudShell)

Needs the Turnstile keys (Cloudflare), the Entra app « Flashcards » (tenant id, client id,
client secret) and, when they exist, the two Sentry DSNs. Copy `/root/flashcards-db-password`
into a CloudShell file, then:

```bash
bash deploy/ssm-cloudshell.sh ~/flashcards-db-password && rm ~/flashcards-db-password
sudo rm /root/flashcards-db-password    # on the box, once the deploy works
```

The script generates `SECRET_KEY` and `FLASHCARDS_MFA_ENCRYPTION_KEY` inside AWS (never
replaced), writes `DB_PASSWORD`, asks (no echo) for `GRAPH_CLIENT_SECRET` and
`TURNSTILE_SECRET_KEY`, and for the Graph ids, the Turnstile site key and the DSNs (skipped
when empty). It prints names and types only. A re-run (`bash deploy/ssm-cloudshell.sh`, no file)
only writes what is missing or different: Enter keeps every existing value.

**Graph (mail) is scripted, run it first, from the PC:** `pwsh -ExecutionPolicy Bypass -File
.\deploy\m365-setup.ps1 -Expediteur hello@foxugly.com` creates the Entra app « Flashcards » and
its client secret (24 months; note the printed expiry in OPERATIONS.md), registers it in Exchange
with `Application Mail.Send` limited to that mailbox, and writes `GRAPH_*`, `DEFAULT_FROM_EMAIL`
and `EMAIL_BACKEND` to SSM. In `ssm-cloudshell.sh`, press Enter on those lines.

**Turnstile: set both keys or neither.** Secret without site key → register / forgot / resend
always fail the check; site key without secret → the widget shows but nothing is verified.

| `/flashcards/prod/` | Type | Value |
|---|---|---|
| `STATE` | String | `PROD` |
| `SECRET_KEY`, `FLASHCARDS_MFA_ENCRYPTION_KEY` | SecureString | generated, never replaced |
| `DB_PASSWORD` | SecureString | step 3 |
| `GRAPH_CLIENT_SECRET`, `TURNSTILE_SECRET_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY` | SecureString | prompts (the last three: optional, their features answer 503 without them) |
| `IMAGE_AI_PROVIDER` | String | by hand: `gemini` (default) or `openai` (Gemini then draws what OpenAI cannot). Compare first with `manage.py try_image` |
| `ALLOWED_HOSTS` | String | `flashcards-api.foxugly.com` |
| `CSRF_TRUSTED_ORIGINS`, `CORS_ALLOWED_ORIGINS`, `FRONTEND_URL` | String | `https://flashcards.foxugly.com` |
| `DB_ENGINE` / `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` | String | `postgresql` / `127.0.0.1` / `5432` / `flashcards` / `flashcards` |
| `REDIS_URL` | String | `redis://127.0.0.1:6379/13` |
| `MEDIA_ROOT` | String | `/srv/flashcards/media` |
| `EMAIL_BACKEND` | String | `apps.accounts.mail.GraphEmailBackend` |
| `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID` | String | prompts |
| `GRAPH_SENDER`, `DEFAULT_FROM_EMAIL` | String | `hello@foxugly.com` |
| `SENTRY_ENVIRONMENT` | String | `production` |
| `SENTRY_DSN` | String | optional, project `flashcards-backend` |

`/flashcards-frontend/prod/`: `API_BASE_URL=https://flashcards-api.foxugly.com`,
`TURNSTILE_SITE_KEY`, `SENTRY_ENV=production`, `SENTRY_DSN` (optional, project
`flashcards-frontend`), all String (public, served in `index.html`).
**Do not set** `SENTRY_RELEASE` (the `RELEASE` file carries it) nor `DB_CONN_MAX_AGE` (60 is in
the gunicorn unit only).

### 5. Sentry (Renaud, org owner)

Create `flashcards-backend` and `flashcards-frontend` in `foxugly-srl`, then re-run step 4
(Enter at every prompt but the DSNs) if they were skipped.

### 6. GitHub (`gh`)

Environment `production` (protected branches only) on `Foxugly/Flashcards_server`, with secrets
`AWS_DEPLOY_ROLE_ARN` (the `flashcards-deploy` ARN of step 2) and
`EC2_INSTANCE_ID=i-0fe664678563bae5f`. Required checks on `main` (`test`, `pip-audit`),
Dependabot alerts and security updates, `DEPENDABOT_AUTOMERGE_TOKEN`.

### 7. First deploy

Merge to `main`. The pipeline creates the mirror, `/usr/local/sbin` scripts, units, vhost,
media directory and `.venv`; there is no separate bootstrap. If it fails on a missing
prerequisite, fix it and re-run the failed jobs. Deploy the API before the SPA (CORS, cookies).

### 8. After going live

```bash
curl -sS https://flashcards-api.foxugly.com/health/   # 200, "version" = deployed SHA
systemctl show flashcards-gunicorn -p NoNewPrivileges -p ProtectSystem -p PrivateTmp   # yes / full / yes
sudo stat -c '%a %U:%G %n' /run/flashcards /run/flashcards/.env /srv/flashcards/media
#   750 root:flashcards, 640 flashcards:flashcards, 2750 flashcards:www-data
sudo -u www-data cat /run/flashcards/.env             # must fail: Permission denied
sudo find /srv/flashcards/Flashcards_server ! -type l \( -perm /020 -o -perm /004 \)   # empty
sudo -l -U flashcards                                 # no grant
# After an image upload through the SPA: served with the sandbox CSP.
curl -sSI https://flashcards-api.foxugly.com/media/<path-of-an-uploaded-image> \
  | grep -i -E 'content-security-policy|x-content-type-options|cache-control'
```

Then UptimeRobot on `https://flashcards-api.foxugly.com/health/` (keyword `"status": "ok"`), the
two repos in Fleet's « Inventaire » and the `fleet-read` token, and the docs (OPERATIONS.md §2,
§3.4 port 8015 / Redis 13 taken, §3.11 repo table, §3.14).

## Operations

Commands that need the production configuration run as `flashcards` through `systemd-run`,
which reads `/run/flashcards/.env` the way the unit does (never `source` it in a shell).
Interactive ones need a terminal: `ssh -t …`.

```bash
flashcards_manage() {
  sudo systemd-run --quiet --pty --wait --collect --uid=flashcards --gid=flashcards \
    -p EnvironmentFile=/run/flashcards/.env -p WorkingDirectory=/srv/flashcards/Flashcards_server \
    -p UMask=0027 \
    /srv/flashcards/Flashcards_server/.venv/bin/python manage.py "$@"
}
flashcards_manage createsuperuser --email <renaud-email>   # once; prompts for the password (ssh -t)
flashcards_manage create_collection --slug reglement-wp --prefix WP \
  --owner <owner-email> --name-fr "Règlement WP"           # or POST /api/v1/collections/ as superadmin
flashcards_manage set_collection_limit <email> 3           # how many collections an account may own
flashcards_manage reset_mfa <email>                        # lost phone or lockout: re-enrol at next sign-in
```

The superadmin and every collection member enrol TOTP at their first sign-in.

**Secret rotation.** Change the value in SSM (`/flashcards/prod/<NAME>`), then:

```bash
sudo systemctl restart flashcards-env-fetch
sudo stat -c '%a %U:%G %s %y %n' /run/flashcards /run/flashcards/.env  # 750 root:flashcards, 640 flashcards:flashcards, fresh mtime
sudo test -s /run/flashcards/.env && echo ok                           # stop here if this fails
sudo systemctl restart flashcards-gunicorn
```

The app unit only `Want`s the oneshot (no `Requires=`): restarting it does not touch gunicorn,
and a failed fetch keeps the current `.env` and leaves gunicorn running on the old values (check
`journalctl -u flashcards-env-fetch -n 50`). At boot the oneshot retries (`Restart=on-failure`,
5 tries in 5 min), and gunicorn refuses to start without `/run/flashcards/.env`.
A deploy does not re-read SSM (`enable --now` starts the oneshot only once).
`flashcards-env-fetch` refuses (and keeps the current `.env`) a parameter whose name is not
`^[A-Z][A-Z0-9_]*$` or is `PATH`, `LD_*`, `PYTHON*`, `BASH_ENV`, `ENV`, `IFS`, `HOME`, `SHELL`,
and a value holding a line break, a quote or a backslash.
`SECRET_KEY` rotation signs everyone out. **Never rotate `FLASHCARDS_MFA_ENCRYPTION_KEY`**
without running `reset_mfa` for every enrolled user afterwards: their TOTP secrets become
unreadable. The Entra client secret expires: note the date in OPERATIONS.md.

**Logs.**

```bash
journalctl -u flashcards-gunicorn --since -1h
journalctl -u flashcards-env-fetch -b
sudo tail -f /var/log/nginx/flashcards-api-access.log /var/log/nginx/flashcards-api-error.log
```

**Rollback.** Revert the commit on `main` and let the pipeline deploy it; that is the only
rollback (`.venv.prev` is not one). Migrations are not reversed automatically, so **every
migration must stay backward-compatible with the previous release**: the deploy migrates
before the swap (old code keeps serving the new schema) and a revert runs the old code on it.
Add columns nullable or with a default, drop or rename in a later release.

A broken vhost never stays installed: the privileged step restores
`/etc/nginx/sites-available/flashcards-api.foxugly.com.deploybak` when `nginx -t` fails. But a
deploy that fails **after** the privileged step (bundle, venv, `check --deploy`, migrate,
health) leaves the new units, `/usr/local/sbin` scripts and vhost installed while the old code
and `.venv` keep running. Fix forward or revert on `main`; the next green deploy reinstalls all
of them from the mirror.

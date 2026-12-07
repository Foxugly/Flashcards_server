# flashcards-api.foxugly.com: nginx reverse proxy to gunicorn (127.0.0.1:8015),
# plus the uploaded card images under /media/.
#
# Installed by the deploy from root's mirror (flashcards-deploy-privileged.sh) as
# /etc/nginx/sites-available/flashcards-api.foxugly.com, symlinked into
# sites-enabled, checked by `nginx -t` before the reload (rollback to .deploybak
# otherwise). Edit this file in the repo, never on the box.
#
# Ported from Fleet_server's fleet-api.foxugly.com. TLS uses the shared wildcard
# lineage `foxugly.com`, never a per-subdomain certbot cert (§3.6).
# No /static/, no /admin/: Flashcards_server has neither admin nor static files,
# and its tree (/srv/flashcards/Flashcards_server, flashcards:flashcards 750) is
# not readable by nginx on purpose. /media/ is /srv/flashcards/media
# (flashcards:www-data 2750), outside the code tree.

# --- http context (this file is included through sites-enabled) --------------
# Names prefixed `flashcards_`: zones are global to nginx (FoxHouse style, so the
# vhost and its zone are installed and rolled back as one file).
# /api/v1/auth/ (login, TOTP, refresh, register, password reset...): a coarse
# per-IP ceiling in front of the DRF throttles, which stay the fine-grained
# guard. 30 r/min with a burst of 20 never bites a human.
limit_req_zone $binary_remote_addr zone=flashcards_auth:10m rate=30r/m;

server {
    listen 80;
    server_name flashcards-api.foxugly.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name flashcards-api.foxugly.com;

    ssl_certificate     /etc/letsencrypt/live/foxugly.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/foxugly.com/privkey.pem;
    include             /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam         /etc/letsencrypt/ssl-dhparams.pem;

    # The only source of HSTS for this vhost: Django sends none
    # (SECURE_HSTS_SECONDS = 0, config/settings.py), so the header goes out once.
    # nginx does not merge add_header across levels: a location that sets one
    # must repeat both (OPERATIONS.md §3.19). /media/ does.
    add_header Strict-Transport-Security "max-age=63072000; includeSubDomains; preload" always;
    add_header X-Content-Type-Options "nosniff" always;

    # JSON API plus card image uploads (the app caps an image at 5 MB; 6m
    # leaves room for the multipart envelope).
    client_max_body_size 6m;

    gzip on;
    gzip_vary on;
    gzip_proxied any;
    gzip_comp_level 6;
    gzip_min_length 1024;
    gzip_types text/plain application/json application/vnd.oai.openapi;

    # Card images, served by nginx straight from disk (Django serves media only
    # in DEBUG). Names are random UUIDs, so a day of caching is safe. The images
    # are re-encoded by Pillow on upload (JPEG/PNG/WebP) or allow-list re-serialised (SVG); the sandbox CSP and
    # nosniff still make sure nothing under /media/ can ever run as a page.
    location /media/ {
        alias /srv/flashcards/media/;
        disable_symlinks on;
        autoindex off;
        limit_except GET HEAD { deny all; }

        add_header Strict-Transport-Security "max-age=63072000; includeSubDomains; preload" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Content-Security-Policy "default-src 'none'; sandbox" always;
        add_header Cache-Control "public, max-age=86400";
    }

    location ^~ /api/v1/auth/ {
        limit_req zone=flashcards_auth burst=20 nodelay;
        limit_req_status 429;

        proxy_pass http://127.0.0.1:8015;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_redirect off;
    }

    # Reference documents (rulebook PDFs): the app caps a file at 30 MB. Only this
    # route takes large bodies; Claude transcribes them on a background thread.
    location ~ ^/api/v1/collections/[^/]+/documents/$ {
        client_max_body_size 31m;

        proxy_pass http://127.0.0.1:8015;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_redirect off;
    }

    # API (/api/v1/), /health/. No Celery: mails leave on a background thread,
    # never in the request. The slowest request is a Claude translation, one
    # attempt capped at ANTHROPIC_TIMEOUT_SECONDS (40 s): the default 60 s proxy
    # timeout (= gunicorn's) is enough.
    location / {
        proxy_pass http://127.0.0.1:8015;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_redirect off;
    }

    access_log /var/log/nginx/flashcards-api-access.log;
    error_log  /var/log/nginx/flashcards-api-error.log;
}

from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

from config.health import health

urlpatterns = [
    path("health/", health, name="health"),
    path("api/v1/auth/", include("apps.api_auth.urls")),
    path("api/v1/auth/", include("apps.accounts.urls")),
    path("api/v1/", include("apps.api.urls")),
]

if settings.DEBUG:  # nginx serves /media/ in prod
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

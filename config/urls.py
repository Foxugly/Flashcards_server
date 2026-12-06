from django.conf import settings
from django.conf.urls.static import static
from django.urls import path

from config.health import health

urlpatterns = [
    path("health/", health, name="health"),
]

if settings.DEBUG:  # nginx serves /media/ in prod
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

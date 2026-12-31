"""URL configuration for core project."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from core.views import healthz

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("api/accounts/", include("accounts.urls")),
    path("api/boletim/", include("boletim.urls")),
    path("api/cfo/", include("cfo.urls")),
    path("api/events/", include("events.urls")),
    path("api/finance/", include("finance.urls")),
    path("api/library/", include("library.urls")),
    path("api/music/", include("music.urls")),
    path("api/media/", include("media_library.urls")),
    path("api/scheduling/", include("scheduling.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

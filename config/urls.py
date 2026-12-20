"""
URL configuration for config project.
"""
from django.contrib import admin
from django.http import JsonResponse
from django.conf import settings
from django.urls import path, re_path
from django.views.static import serve
from core.main import api


def health_check(request):
    """Endpoint de santé pour Render (et load balancers)."""
    return JsonResponse({"status": "ok"})


def media(request, path):
    return serve(request, path, document_root=settings.MEDIA_ROOT)


urlpatterns = [
    path('admin/', admin.site.urls),
    path("api/", api.urls),
    path("health/", health_check, name="health"),
    # Logos du portail hotspot : publics, ré-encodés à l'envoi (app/gdms/hotspot.py)
    re_path(r"^media/(?P<path>hotspot/[\w\-]+\.webp)$", media),
]
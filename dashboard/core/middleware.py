"""Middleware isolating SuperAdmin routes to local/VPN/SSH-tunneled requests."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpRequest, HttpResponseNotFound

from core.permissions import is_local_admin_request

ADMIN_ONLY_PREFIXES = (
    "/django-admin/",
    "/admin-panel/",
    "/switch-tenant/",
)


class AdminLocalOnlyMiddleware:
    """Return 404 for SuperAdmin routes when accessed via public domains or public IPs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        if getattr(settings, "ADMIN_LOCAL_ONLY", True):
            path = request.path_info or "/"
            if any(path.startswith(prefix) for prefix in ADMIN_ONLY_PREFIXES):
                if not is_local_admin_request(request):
                    return HttpResponseNotFound("Not Found")
        return self.get_response(request)

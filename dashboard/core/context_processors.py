"""Template context processor exposing active tenant and SuperAdmin switcher list."""

from __future__ import annotations

from django.http import HttpRequest

from core.models import Tenant
from core.permissions import is_local_admin_request, is_super_admin, resolve_active_tenant


def tenant_context(request: HttpRequest) -> dict:
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {
            "active_tenant": None,
            "is_super_admin": False,
            "is_local_admin": is_local_admin_request(request),
            "all_tenants": [],
        }

    local_admin = is_local_admin_request(request)
    super_admin = is_super_admin(request.user) and local_admin
    active_tenant = resolve_active_tenant(request)
    all_tenants = list(Tenant.objects.order_by("business_name")) if super_admin else []
    return {
        "active_tenant": active_tenant,
        "is_super_admin": super_admin,
        "is_local_admin": local_admin,
        "all_tenants": all_tenants,
    }

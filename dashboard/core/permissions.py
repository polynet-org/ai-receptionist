"""Role-based access control (`SuperAdmin` vs. `BusinessOwner`) and tenant isolation."""

from __future__ import annotations

import ipaddress
from functools import wraps

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest
from rest_framework import permissions

from core.models import Tenant, UserProfile

TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _extract_client_ip(request: HttpRequest) -> str:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return (request.META.get("REMOTE_ADDR") or "").strip()


def is_local_admin_request(request: HttpRequest) -> bool:
    """Return True only when request originates locally/VPN on an allowed admin host."""
    if not getattr(settings, "ADMIN_LOCAL_ONLY", True):
        return True

    raw_host = request.META.get("HTTP_HOST", "") or request.get_host()
    hostname = raw_host.split(":")[0].strip().lower()
    allowed_hosts = getattr(
        settings, "ADMIN_ALLOWED_HOSTS", ["localhost", "127.0.0.1", "0.0.0.0", "admin.localhost"]
    )
    if hostname not in allowed_hosts:
        return False

    ip_str = _extract_client_ip(request)
    if not ip_str:
        return False
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    return bool(ip_obj.is_loopback or ip_obj.is_private or ip_obj in TAILSCALE_CGNAT)


def is_super_admin(user: AbstractBaseUser) -> bool:
    if not user or not user.is_authenticated:
        return False
    if getattr(user, "is_superuser", False):
        return True
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role == UserProfile.Role.SUPER_ADMIN)


def resolve_active_tenant(request: HttpRequest) -> Tenant | None:
    """Resolve the active tenant with strict isolation for `BusinessOwner` accounts."""
    user = request.user
    if not user.is_authenticated:
        return None

    if is_super_admin(user) and is_local_admin_request(request):
        requested_id = request.GET.get("tenant_id") or request.session.get("active_tenant_id")
        if requested_id:
            tenant = Tenant.objects.filter(id=requested_id).first()
            if tenant:
                request.session["active_tenant_id"] = str(tenant.id)
                return tenant
        first_tenant = Tenant.objects.order_by("business_name").first()
        if first_tenant:
            request.session["active_tenant_id"] = str(first_tenant.id)
        return first_tenant

    profile = getattr(user, "profile", None)
    if profile and profile.tenant_id:
        return profile.tenant
    return None


def super_admin_required(view_func):
    """Decorator restricting view access strictly to local SuperAdmin users."""

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args, **kwargs):
        if not is_local_admin_request(request):
            raise Http404("Not Found")
        if not is_super_admin(request.user):
            raise PermissionDenied("SuperAdmin privileges required.")
        return view_func(request, *args, **kwargs)

    return _wrapped


class IsSuperAdminDRF(permissions.BasePermission):
    """DRF permission allowing only local SuperAdmin users."""

    def has_permission(self, request, view) -> bool:
        return is_local_admin_request(request) and is_super_admin(request.user)

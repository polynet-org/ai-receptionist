"""DRF ViewSets enforcing strict `tenant_id` isolation on every query."""

from __future__ import annotations

from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.models import Appointment, CallLog, Tenant
from core.permissions import (
    IsSuperAdminDRF,
    is_local_admin_request,
    is_super_admin,
    resolve_active_tenant,
)
from core.serializers import AppointmentSerializer, CallLogSerializer, TenantSerializer
from core.services import invalidate_voice_cache, trigger_test_call


class TenantViewSet(viewsets.ModelViewSet):
    serializer_class = TenantSerializer

    def get_permissions(self):
        if self.action in ("create", "destroy"):
            return [IsSuperAdminDRF()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        if is_super_admin(self.request.user) and is_local_admin_request(self.request):
            return Tenant.objects.all()
        tenant = resolve_active_tenant(self.request)
        if not tenant:
            return Tenant.objects.none()
        return Tenant.objects.filter(id=tenant.id)

    def perform_update(self, serializer):
        tenant = serializer.save()
        invalidate_voice_cache(tenant)

    def perform_create(self, serializer):
        tenant = serializer.save()
        invalidate_voice_cache(tenant)

    @action(detail=True, methods=["post"])
    def test_call(self, request, pk=None):
        tenant = self.get_object()
        target_phone = request.data.get("phone") or tenant.owner_whatsapp
        result = trigger_test_call(tenant, str(target_phone))
        return Response(result, status=200 if result.get("ok") else 400)


class AppointmentViewSet(viewsets.ModelViewSet):
    serializer_class = AppointmentSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        tenant = resolve_active_tenant(self.request)
        if not tenant:
            return Appointment.objects.none()
        return Appointment.objects.filter(tenant_id=tenant.id)

    def perform_create(self, serializer):
        tenant = resolve_active_tenant(self.request)
        serializer.save(tenant=tenant)


class CallLogViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = CallLogSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        tenant = resolve_active_tenant(self.request)
        if not tenant:
            return CallLog.objects.none()
        return CallLog.objects.filter(tenant_id=tenant.id)

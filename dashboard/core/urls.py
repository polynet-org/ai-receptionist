"""URL routing for HTML/HTMX dashboard views and DRF REST API."""

from __future__ import annotations

from django.contrib.auth import views as auth_views
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from core import api_views, views

router = DefaultRouter()
router.register("tenants", api_views.TenantViewSet, basename="api-tenant")
router.register("appointments", api_views.AppointmentViewSet, basename="api-appointment")
router.register("call-logs", api_views.CallLogViewSet, basename="api-calllog")

urlpatterns = [
    path("login/", views.ClientAwareLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", views.overview_view, name="overview"),
    path("agent/", views.agent_config_view, name="agent_config"),
    path("agent/test-call/", views.test_call_view, name="test_call"),
    path("bookings/", views.bookings_view, name="bookings"),
    path("bookings/<uuid:pk>/status/", views.booking_status_view, name="booking_status"),
    path("calls/", views.calls_view, name="calls"),
    path("switch-tenant/", views.switch_tenant_view, name="switch_tenant"),
    path("admin-panel/tenants/", views.superadmin_tenants_view, name="superadmin_tenants"),
    path("api/v1/", include(router.urls)),
]

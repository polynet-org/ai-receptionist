"""Django + HTMX control plane views for VaniAI multi-tenant dashboard."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.db.models import Q, Sum
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from core.models import Appointment, CallLog, Tenant, UserProfile
from core.permissions import (
    is_local_admin_request,
    is_super_admin,
    resolve_active_tenant,
    super_admin_required,
)


class ClientAwareLoginView(auth_views.LoginView):
    """Allow BusinessOwner logins everywhere; restrict SuperAdmin logins to local/VPN hosts."""

    template_name = "login.html"

    def form_valid(self, form):
        user = form.get_user()
        if is_super_admin(user) and not is_local_admin_request(self.request):
            form.add_error(
                None,
                "Admin accounts can only sign in from the internal localhost/VPN admin portal.",
            )
            return self.form_invalid(form)
        return super().form_valid(form)
from core.services import (
    SEED_TEMPLATES,
    invalidate_voice_cache,
    normalize_phone,
    trigger_test_call,
)

WEEKDAYS = [
    ("mon", "Monday"),
    ("tue", "Tuesday"),
    ("wed", "Wednesday"),
    ("thu", "Thursday"),
    ("fri", "Friday"),
    ("sat", "Saturday"),
    ("sun", "Sunday"),
]


@login_required
def overview_view(request: HttpRequest) -> HttpResponse:
    tenant = resolve_active_tenant(request)
    if not tenant:
        return render(request, "no_tenant.html")

    now = timezone.localtime()
    week_start = (now - timedelta(days=now.weekday())).date()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    calls_qs = CallLog.objects.filter(tenant_id=tenant.id)
    appts_qs = Appointment.objects.filter(tenant_id=tenant.id)

    total_calls = calls_qs.count()
    total_voice_cost = calls_qs.aggregate(total=Sum("estimated_cost_inr"))["total"] or Decimal("0.00")

    bookings_this_week = appts_qs.filter(
        appointment_date__gte=week_start,
        status__in=[Appointment.Status.CONFIRMED, Appointment.Status.COMPLETED],
    ).count()

    bookings_this_month = appts_qs.filter(
        created_at__gte=month_start,
        status__in=[Appointment.Status.CONFIRMED, Appointment.Status.COMPLETED],
    ).count()

    estimated_revenue_inr = Decimal(bookings_this_month * tenant.consultation_fee_inr)
    estimated_roi_inr = estimated_revenue_inr - total_voice_cost

    recent_calls = calls_qs[:6]
    upcoming_appointments = appts_qs.filter(
        appointment_date__gte=now.date(),
        status=Appointment.Status.CONFIRMED,
    ).order_by("appointment_date", "time_slot")[:6]

    return render(
        request,
        "overview.html",
        {
            "tenant": tenant,
            "total_calls": total_calls,
            "bookings_this_week": bookings_this_week,
            "bookings_this_month": bookings_this_month,
            "total_voice_cost": total_voice_cost,
            "estimated_revenue_inr": estimated_revenue_inr,
            "estimated_roi_inr": estimated_roi_inr,
            "recent_calls": recent_calls,
            "upcoming_appointments": upcoming_appointments,
        },
    )


@login_required
def agent_config_view(request: HttpRequest) -> HttpResponse:
    tenant = resolve_active_tenant(request)
    if not tenant:
        return render(request, "no_tenant.html")

    saved_notice = ""
    error_notice = ""

    if request.method == "POST":
        tenant.business_name = request.POST.get("business_name", tenant.business_name).strip()
        tenant.system_prompt = request.POST.get("system_prompt", tenant.system_prompt).strip()
        tenant.greeting_message = request.POST.get("greeting_message", "").strip()
        tenant.language_code = request.POST.get("language_code", tenant.language_code)
        tenant.tts_voice = request.POST.get("tts_voice", tenant.tts_voice).strip() or "aura-2-thalia-en"
        tenant.owner_whatsapp = normalize_phone(request.POST.get("owner_whatsapp", ""))

        try:
            tenant.slot_duration_mins = max(10, int(request.POST.get("slot_duration_mins", 30)))
            tenant.consultation_fee_inr = max(0, int(request.POST.get("consultation_fee_inr", 300)))
        except ValueError:
            error_notice = "Slot duration and fee must be valid numbers."

        raw_keyterms = request.POST.get("keyterms", "").strip()
        if raw_keyterms.startswith("["):
            try:
                parsed_terms = json.loads(raw_keyterms)
                tenant.keyterms = [str(t).strip() for t in parsed_terms if str(t).strip()]
            except json.JSONDecodeError:
                tenant.keyterms = [t.strip() for t in raw_keyterms.split(",") if t.strip()]
        else:
            tenant.keyterms = [t.strip() for t in raw_keyterms.split(",") if t.strip()]

        updated_hours: dict[str, dict[str, str] | None] = {}
        for day_key, _ in WEEKDAYS:
            is_closed = request.POST.get(f"closed_{day_key}") == "on"
            if is_closed:
                updated_hours[day_key] = None
            else:
                open_t = request.POST.get(f"open_{day_key}", "09:00").strip() or "09:00"
                close_t = request.POST.get(f"close_{day_key}", "19:00").strip() or "19:00"
                updated_hours[day_key] = {"open": open_t, "close": close_t}
        tenant.working_hours = updated_hours

        if not error_notice:
            tenant.save()
            invalidate_voice_cache(tenant)
            saved_notice = "Agent configuration saved and synced to the live voice pipeline."

        if getattr(request, "htmx", False):
            return render(
                request,
                "partials/toast_alert.html",
                {"saved_notice": saved_notice, "error_notice": error_notice},
            )

    hours_rows = []
    for day_key, day_label in WEEKDAYS:
        cfg = (tenant.working_hours or {}).get(day_key)
        hours_rows.append(
            {
                "key": day_key,
                "label": day_label,
                "closed": cfg is None,
                "open": (cfg or {}).get("open", "09:00"),
                "close": (cfg or {}).get("close", "19:00"),
            }
        )

    return render(
        request,
        "agent_config.html",
        {
            "tenant": tenant,
            "hours_rows": hours_rows,
            "keyterms_csv": ", ".join(tenant.keyterms or []),
            "languages": Tenant.LanguageCode.choices,
            "public_base_url": django_settings.PUBLIC_BASE_URL,
            "saved_notice": saved_notice,
            "error_notice": error_notice,
        },
    )


@login_required
@require_POST
def test_call_view(request: HttpRequest) -> HttpResponse:
    tenant = resolve_active_tenant(request)
    if not tenant:
        return HttpResponse('<div class="text-rose-400 text-sm">No active tenant.</div>')

    target_phone = request.POST.get("target_phone", "") or tenant.owner_whatsapp
    public_base_url = request.POST.get("public_base_url", "").strip()
    result = trigger_test_call(tenant, target_phone, public_base_url=public_base_url)
    return render(request, "partials/test_call_result.html", {"result": result})


@login_required
def bookings_view(request: HttpRequest) -> HttpResponse:
    tenant = resolve_active_tenant(request)
    if not tenant:
        return render(request, "no_tenant.html")

    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()

    appointments = Appointment.objects.filter(tenant_id=tenant.id)
    if query:
        appointments = appointments.filter(
            Q(patient_name__icontains=query)
            | Q(caller_phone__icontains=query)
            | Q(service_reason__icontains=query)
        )
    if status_filter:
        appointments = appointments.filter(status=status_filter)

    appointments = appointments.order_by("-appointment_date", "time_slot")[:100]
    context = {
        "tenant": tenant,
        "appointments": appointments,
        "query": query,
        "status_filter": status_filter,
        "status_choices": Appointment.Status.choices,
    }
    if getattr(request, "htmx", False):
        return render(request, "partials/bookings_table.html", context)
    return render(request, "bookings.html", context)


@login_required
@require_POST
def booking_status_view(request: HttpRequest, pk) -> HttpResponse:
    tenant = resolve_active_tenant(request)
    if not tenant:
        return HttpResponse(status=403)

    appointment = get_object_or_404(Appointment, id=pk, tenant_id=tenant.id)
    new_status = request.POST.get("status", "")
    valid_statuses = {choice[0] for choice in Appointment.Status.choices}
    error_msg = ""
    if new_status in valid_statuses:
        appointment.status = new_status
        try:
            appointment.save(update_fields=["status"])
        except IntegrityError:
            error_msg = "Another confirmed booking already holds this slot."
            appointment.refresh_from_db()

    return render(
        request,
        "partials/booking_row.html",
        {"appt": appointment, "error_msg": error_msg},
    )


@login_required
def calls_view(request: HttpRequest) -> HttpResponse:
    tenant = resolve_active_tenant(request)
    if not tenant:
        return render(request, "no_tenant.html")

    query = request.GET.get("q", "").strip()
    booked_only = request.GET.get("booked_only", "") == "1"

    logs = CallLog.objects.filter(tenant_id=tenant.id)
    if query:
        logs = logs.filter(
            Q(caller_phone__icontains=query)
            | Q(ai_summary__icontains=query)
            | Q(plivo_call_uuid__icontains=query)
        )
    if booked_only:
        logs = logs.filter(booking_created=True)

    logs = logs.order_by("-created_at")[:100]
    context = {
        "tenant": tenant,
        "call_logs": logs,
        "query": query,
        "booked_only": booked_only,
    }
    if getattr(request, "htmx", False):
        return render(request, "partials/calls_table.html", context)
    return render(request, "calls.html", context)


@login_required
@super_admin_required
def switch_tenant_view(request: HttpRequest) -> HttpResponse:
    tenant_id = request.POST.get("tenant_id") or request.GET.get("tenant_id")
    if tenant_id and Tenant.objects.filter(id=tenant_id).exists():
        request.session["active_tenant_id"] = str(tenant_id)
    return redirect(request.META.get("HTTP_REFERER") or "/")


@login_required
@super_admin_required
def superadmin_tenants_view(request: HttpRequest) -> HttpResponse:
    created_notice = ""
    error_notice = ""

    if request.method == "POST":
        template_key = request.POST.get("template_key", "dental")
        tpl = SEED_TEMPLATES.get(template_key, SEED_TEMPLATES["dental"])

        business_name = request.POST.get("business_name", "").strip() or tpl["business_name"]
        plivo_number = normalize_phone(request.POST.get("plivo_number", ""))
        owner_whatsapp = normalize_phone(request.POST.get("owner_whatsapp", ""))
        language_code = request.POST.get("language_code", tpl["language_code"])
        monthly_cap = int(request.POST.get("monthly_minute_cap") or 500)
        owner_username = request.POST.get("owner_username", "").strip()
        owner_password = request.POST.get("owner_password", "").strip()

        base_slug = slugify(business_name) or "tenant"
        slug = base_slug
        suffix = 1
        while Tenant.objects.filter(slug=slug).exists():
            suffix += 1
            slug = f"{base_slug}-{suffix}"

        if not plivo_number:
            error_notice = "A valid Plivo E.164 phone number is required."
        elif Tenant.objects.filter(plivo_number=plivo_number).exists():
            error_notice = f"Plivo number {plivo_number} is already assigned to another tenant."
        else:
            system_prompt = tpl["system_prompt"].replace(tpl["business_name"], business_name)
            greeting = tpl["greeting_message"].replace(tpl["business_name"], business_name)
            new_tenant = Tenant.objects.create(
                business_name=business_name,
                slug=slug,
                plivo_number=plivo_number,
                system_prompt=system_prompt,
                greeting_message=greeting,
                language_code=language_code,
                keyterms=tpl["keyterms"],
                tts_voice=tpl["tts_voice"],
                working_hours=tpl["working_hours"],
                slot_duration_mins=tpl["slot_duration_mins"],
                consultation_fee_inr=tpl["consultation_fee_inr"],
                owner_whatsapp=owner_whatsapp,
                monthly_minute_cap=monthly_cap,
                is_active=True,
            )
            invalidate_voice_cache(new_tenant)
            request.session["active_tenant_id"] = str(new_tenant.id)

            if owner_username and owner_password:
                User = get_user_model()
                if not User.objects.filter(username=owner_username).exists():
                    owner_user = User.objects.create_user(
                        username=owner_username, password=owner_password
                    )
                    UserProfile.objects.create(
                        user=owner_user,
                        role=UserProfile.Role.BUSINESS_OWNER,
                        tenant=new_tenant,
                    )
            created_notice = f"Provisioned {new_tenant.business_name} on {new_tenant.plivo_number}."

    tenants = Tenant.objects.all().order_by("business_name")
    return render(
        request,
        "superadmin_tenants.html",
        {
            "tenants": tenants,
            "templates": SEED_TEMPLATES,
            "templates_json": json.dumps(SEED_TEMPLATES),
            "languages": Tenant.LanguageCode.choices,
            "created_notice": created_notice,
            "error_notice": error_notice,
        },
    )

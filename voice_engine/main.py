"""FastAPI application for Plivo XML webhooks and Pipecat bidirectional WebSockets."""

from __future__ import annotations

from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlencode
from xml.sax.saxutils import escape

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from loguru import logger

from voice_engine.cache import TenantCache
from voice_engine.config import get_settings
from voice_engine.db import DatabaseManager
from voice_engine.models import normalize_phone
from voice_engine.pipeline import run_voice_session

settings = get_settings()
db = DatabaseManager(settings)
cache = TenantCache(db, settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init()
    await cache.init()
    if settings.environment == "development":
        seeded = await db.ensure_default_tenant()
        if seeded:
            logger.info(f"Default dev tenant ready: {seeded.business_name} ({seeded.plivo_number})")
    yield
    await cache.close()
    await db.close()


app = FastAPI(
    title="VaniAI Voice Engine",
    version="1.0.0",
    lifespan=lifespan,
)


def _xml_response(xml_body: str, status_code: int = 200) -> Response:
    return Response(content=xml_body, media_type="application/xml", status_code=status_code)


def _unavailable_xml(reason_message: str) -> Response:
    safe_msg = escape(reason_message)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'    <Speak voice="Polly.Aditi" language="en-IN">{safe_msg}</Speak>\n'
        '    <Hangup reason="rejected"/>\n'
        "</Response>"
    )
    return _xml_response(xml)


def _resolve_ws_host(request: Request) -> str:
    forwarded_host = request.headers.get("x-forwarded-host")
    if forwarded_host:
        return forwarded_host.split(",")[0].strip()
    host = request.headers.get("host")
    if host:
        return host.strip()
    if settings.public_base_url:
        return settings.public_base_url.replace("https://", "").replace("http://", "")
    return "localhost:8000"


@app.get("/health")
async def health():
    return JSONResponse(
        {
            "status": "ok",
            "service": "voice_engine",
            "environment": settings.environment,
            "db_backend": "sqlite" if settings.is_sqlite else "postgresql",
        }
    )


async def _extract_plivo_params(request: Request) -> dict[str, str]:
    """Extract Plivo webhook parameters from form-urlencoded, multipart, JSON, or query."""
    params: dict[str, str] = dict(request.query_params)
    if request.method != "POST":
        return params

    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            body = await request.json()
            if isinstance(body, dict):
                params.update({str(k): str(v) for k, v in body.items() if v is not None})
                return params
        except Exception:
            pass

    raw_body = await request.body()
    if raw_body and "multipart/form-data" not in content_type:
        parsed = parse_qs(raw_body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        if parsed:
            params.update({k: v[0] for k, v in parsed.items() if v})
            return params

    try:
        form = await request.form()
        params.update({k: str(v) for k, v in form.items()})
    except Exception as exc:
        logger.warning(f"Failed to parse multipart form payload: {exc}")
    return params


@app.api_route("/", methods=["GET", "POST"])
@app.api_route("/answer", methods=["GET", "POST"])
async def plivo_answer(request: Request):
    """Plivo Answer XML webhook: routes inbound/outbound calls to tenant Stream URL."""
    params = await _extract_plivo_params(request)
    to_number = normalize_phone(params.get("To", ""))
    from_number = normalize_phone(params.get("From", ""))
    call_uuid = params.get("CallUUID", "")
    direction = (params.get("Direction") or "inbound").lower()

    # Inbound calls target `To`; outbound test calls originate from `From`.
    lookup_candidates = (
        [from_number, to_number] if direction == "outbound" else [to_number, from_number]
    )
    tenant = None
    for candidate in lookup_candidates:
        if candidate:
            tenant = await cache.get_by_phone(candidate)
            if tenant is not None:
                break

    if tenant is None:
        logger.warning(f"No tenant configured for Plivo To={to_number} From={from_number}")
        return _unavailable_xml(
            "Sorry, this number is not currently configured for an AI receptionist."
        )

    if not tenant.is_active:
        logger.info(f"[{tenant.slug}] Rejected call: tenant inactive")
        return _unavailable_xml(
            f"Sorry, the receptionist line for {tenant.business_name} is currently unavailable."
        )

    if not tenant.has_quota_remaining:
        logger.warning(
            f"[{tenant.slug}] Rejected call: minute cap reached "
            f"({tenant.minutes_used_current_cycle:.1f}/{tenant.monthly_minute_cap})"
        )
        return _unavailable_xml(
            f"Sorry, the receptionist line for {tenant.business_name} is temporarily unavailable. "
            "Please try again later."
        )

    caller_number = to_number if direction == "outbound" else from_number
    host = _resolve_ws_host(request)
    scheme = "ws" if host.startswith("localhost") or host.startswith("127.0.0.1") else "wss"
    # Plivo production streams require wss://; allow forwarded proto override when proxied.
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").lower()
    if forwarded_proto == "https" or not (
        host.startswith("localhost") or host.startswith("127.0.0.1")
    ):
        scheme = "wss"

    query = urlencode(
        {
            "tenant_id": tenant.id,
            "caller": caller_number,
            "call_uuid": call_uuid,
            "direction": direction,
        }
    )
    ws_url = escape(f"{scheme}://{host}/ws?{query}")

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        '    <Stream bidirectional="true" keepCallAlive="true" '
        'contentType="audio/x-mulaw;rate=8000">\n'
        f"        {ws_url}\n"
        "    </Stream>\n"
        "</Response>"
    )
    logger.info(
        f"[{tenant.slug}] Streaming Plivo call_uuid={call_uuid} caller={caller_number} -> {scheme}://{host}/ws"
    )
    return _xml_response(xml)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """Bidirectional Plivo audio WebSocket bound to a tenant pipeline."""
    await websocket.accept()

    tenant_id = websocket.query_params.get("tenant_id", "")
    caller = websocket.query_params.get("caller", "")
    call_uuid = websocket.query_params.get("call_uuid", "")
    direction = websocket.query_params.get("direction", "inbound")

    if not tenant_id:
        logger.warning("WebSocket rejected: missing tenant_id")
        await websocket.close(code=1008, reason="Missing tenant_id")
        return

    tenant = await cache.get_by_id(tenant_id)
    if tenant is None or not tenant.has_quota_remaining:
        logger.warning(f"WebSocket rejected: invalid or over-quota tenant_id={tenant_id}")
        await websocket.close(code=1008, reason="Tenant unavailable")
        return

    await run_voice_session(
        websocket=websocket,
        tenant=tenant,
        caller_phone=caller,
        call_uuid=call_uuid,
        direction=direction,
        db=db,
        cache=cache,
        settings=settings,
    )


@app.post("/internal/cache/invalidate")
async def invalidate_tenant_cache(
    payload: dict[str, str],
    x_internal_token: str = Header(default=""),
):
    """Called by Django Dashboard when a tenant configuration is updated."""
    if x_internal_token != settings.internal_api_token:
        raise HTTPException(status_code=403, detail="Forbidden")
    await cache.invalidate(
        plivo_number=payload.get("plivo_number", ""),
        tenant_id=payload.get("tenant_id", ""),
    )
    return {"status": "invalidated"}


if __name__ == "__main__":
    uvicorn.run("voice_engine.main:app", host="0.0.0.0", port=8000, reload=settings.debug)

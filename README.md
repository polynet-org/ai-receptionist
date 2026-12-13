# VaniAI — Multi-Tenant AI Voice & WhatsApp Receptionist

Production-grade, multi-tenant B2B SaaS platform tailored for Indian SMEs (clinics, dental centers, salons, coaching institutes, and service agencies).

## Directory Tree

```text
ai-receptionist/
├── .env.example
├── docker-compose.yml
├── caddy/
│   └── Caddyfile
├── voice_engine/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── __init__.py
│   ├── config.py          # Runtime settings & provider credentials
│   ├── models.py          # TenantConfig, AppointmentRecord, CallLogRecord, SQLAlchemy ORMs
│   ├── db.py              # PostgreSQL + SQLite repository with strict tenant_id isolation
│   ├── cache.py           # Sub-5ms Redis tenant lookup with in-memory TTL fallback
│   ├── providers.py       # Deepgram Nova-3/Aura-2, Groq LLM, & modular Sarvam AI adapter
│   ├── tools.py           # check_available_slots, book_appointment, cancel_appointment
│   ├── post_call.py       # Usage metering, CallLog persistence, Celery/async WhatsApp & SMS alerts
│   ├── pipeline.py        # Pipecat Silero VAD + LocalSmartTurnAnalyzerV3 + PlivoFrameSerializer
│   ├── main.py            # FastAPI /answer webhook, /ws bidirectional stream, /health
│   └── seed.py            # Sample SME tenant seeder
├── dashboard/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── manage.py
│   ├── config/
│   │   ├── __init__.py
│   │   ├── celery.py      # Celery worker configuration
│   │   ├── settings.py    # Django 5 + DRF + WhiteNoise + PostgreSQL/SQLite config
│   │   ├── urls.py
│   │   ├── wsgi.py
│   │   └── asgi.py
│   ├── core/
│   │   ├── models.py      # Tenant, Appointment (partial unique slot constraint), CallLog, UserProfile
│   │   ├── migrations/0001_initial.py
│   │   ├── permissions.py # SuperAdmin vs BusinessOwner isolation
│   │   ├── services.py    # Redis cache sync, Plivo Test Call, SME onboarding templates
│   │   ├── tasks.py       # Celery post-call Groq summarizer & WhatsApp/SMS notifications
│   │   ├── serializers.py # DRF serializers
│   │   ├── api_views.py   # Tenant-scoped REST API ViewSets
│   │   ├── views.py       # HTMX + Tailwind SaaS views
│   │   ├── urls.py
│   │   └── management/commands/bootstrap_demo.py
│   └── templates/         # Dark-mode Tailwind + HTMX UI
└── tests/
    └── test_voice_engine.py
```

## Quickstart (Local Voice Engine)

```bash
cp .env.example .env
./venv/bin/python -m voice_engine.seed
./venv/bin/python -m uvicorn voice_engine.main:app --host 0.0.0.0 --port 8000
```

## Production Deployment (Docker Compose + Caddy HTTPS)

```bash
cp .env.example .env
# Populate PLIVO_AUTH_ID, PLIVO_AUTH_TOKEN, DEEPGRAM_API_KEY, GROQ_API_KEY, DOMAIN
docker compose up -d --build
docker compose exec dashboard python manage.py bootstrap_demo
```

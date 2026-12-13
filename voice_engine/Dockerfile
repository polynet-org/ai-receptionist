FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

COPY voice_engine/requirements.txt /app/voice_engine/requirements.txt
RUN pip install --no-cache-dir -r /app/voice_engine/requirements.txt

COPY voice_engine /app/voice_engine

EXPOSE 8000

CMD ["uvicorn", "voice_engine.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

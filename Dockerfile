# ARM64 uyumlu (Oracle Ampere A1). slim imaj + derleme bagimliliklari.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=UTC

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libpq-dev curl tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml alembic.ini ./
COPY src/ ./src/
COPY scripts/ ./scripts/
COPY config/ ./config/

RUN mkdir -p /app/data /app/logs \
    && useradd --create-home --uid 10001 ruki \
    && chown -R ruki:ruki /app
USER ruki

CMD ["python", "-m", "src.orchestrator", "--env", "paper"]

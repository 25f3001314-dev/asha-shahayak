# NOT BUILT OR RUN IN THE ENVIRONMENT WHERE THIS FILE WAS WRITTEN (no Docker daemon was available).
# Treat it as a reviewed starting point and build it once before relying on it:
#   docker build -t asha-shahayak .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /app

# Hash-pinned dependencies first, so this layer is cached until the lock file changes.
COPY requirements.lock ./
RUN python -m pip install --require-hashes --no-deps -r requirements.lock

COPY pyproject.toml alembic.ini ./
COPY asha_shahayak ./asha_shahayak
COPY demo_test_bot ./demo_test_bot
RUN python -m pip install --no-deps . && python -m pip check

# Least privilege: the application runs as an unprivileged user and writes only under /data.
RUN useradd --system --uid 10001 --home-dir /data --create-home asha
USER asha
WORKDIR /data
ENV ASHA_DATABASE_PATH=/data/asha_shahayak.sqlite3

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/dashboard/login').status < 500 else 1)" || exit 1

# One process: the in-process rate limiter and retention loop assume it (see docs/integration/INTEGRATION_SECURITY.md).
CMD ["uvicorn", "asha_shahayak.api:app", "--host", "0.0.0.0", "--port", "8000"]

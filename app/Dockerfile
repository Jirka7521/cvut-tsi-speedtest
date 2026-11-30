# syntax=docker/dockerfile:1
#
# Stages:
#   base     python + pinned deps (no browser)
#   dev      base + test deps; code is bind-mounted (fast iteration):
#              docker build --target dev -t tsi-speedtest:dev app/
#              docker run --rm -v "$PWD/app:/app" -w /app tsi-speedtest:dev pytest -q
#   test     dev + code baked in, runs the whole suite (docker build --target test app/)
#   runtime  base + headless Chromium + code (the default target)

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS base
ARG APP_UID=1000
ARG APP_GID=1003
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HOME=/tmp/home \
    XDG_CACHE_HOME=/tmp/.cache \
    TZ=Europe/Prague
RUN apt-get update \
 && apt-get install -y --no-install-recommends wget tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid "${APP_GID}" app \
 && useradd --uid "${APP_UID}" --gid "${APP_GID}" --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

FROM base AS dev
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt

FROM dev AS test
COPY . /app
RUN python -m pytest -q -p no:cacheprovider

FROM base AS runtime
# Only the headless shell build of Chromium (much smaller than full Chromium + Firefox + WebKit).
RUN playwright install --with-deps --only-shell chromium \
 && chmod -R a+rX /ms-playwright \
 && rm -rf /var/lib/apt/lists/*
COPY speedtest ./speedtest
COPY static ./static
ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="cvut-tsi-speedtest" \
      org.opencontainers.image.description="Scheduled nettest.cz measurements with UniFi context, web UI and Excel export" \
      org.opencontainers.image.version="${APP_VERSION}"
ENV APP_VERSION=${APP_VERSION}
USER app
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1/healthz || exit 1
CMD ["uvicorn", "speedtest.main:app", "--host", "0.0.0.0", "--port", "80", "--workers", "1", "--no-access-log"]

FROM python:3.12.16-alpine3.24@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89 AS api-build

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy

WORKDIR /app
RUN apk add --no-cache --virtual .build-deps build-base cmake
RUN python -m pip install --no-cache-dir uv==0.13.7
COPY pyproject.toml uv.lock README.md ./
COPY packages/core ./packages/core
RUN uv sync --locked --no-dev --extra server --no-editable

FROM python:3.12.16-alpine3.24@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89 AS api

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GROUNDED_POLICY_STORE_DIR=/var/lib/grounded/policies \
    GROUNDED_MAX_REQUEST_BYTES=16777216

WORKDIR /app
COPY --from=api-build /opt/venv /opt/venv
RUN apk upgrade --no-cache \
    && apk add --no-cache libstdc++ \
    && addgroup -S -g 10001 grounded \
    && adduser -S -u 10001 -G grounded -h /app grounded \
    && mkdir -p /var/lib/grounded/policies \
    && chown -R 10001:10001 /var/lib/grounded

USER 10001:10001
EXPOSE 18091
HEALTHCHECK --interval=30s --timeout=4s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18091/health/ready', timeout=3)"]
CMD ["uvicorn", "grounded.api:app", "--host", "0.0.0.0", "--port", "18091"]

FROM node:22.24.0-alpine3.25@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498 AS dashboard-build

WORKDIR /workspace/apps/dashboard
COPY apps/dashboard/package.json apps/dashboard/package-lock.json ./
RUN npm ci
COPY apps/dashboard ./
COPY schemas /workspace/schemas
COPY packages/core/grounded/sample_report.json /workspace/packages/core/grounded/sample_report.json
RUN npm run build

FROM nginx/nginx-unprivileged:1.30.7-alpine3.24@sha256:0c53a1f2890c3526bfd201440f0fd3970e5b78f80630f58284aad0d34b5ec7bd AS dashboard

USER root
RUN apk upgrade --no-cache

COPY deploy/docker/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=dashboard-build /workspace/apps/dashboard/dist /usr/share/nginx/html
USER 101
EXPOSE 8080

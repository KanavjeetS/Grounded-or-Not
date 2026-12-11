FROM registry.access.redhat.com/ubi9/python-312:9.9-1796235315@sha256:fe8ca882d4a0168b1761ce4baaccd85c800eaffef63f9a130d0d4a74ea26424a AS api-build

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON=python3.12

WORKDIR /app
USER 0
RUN python3.12 -m pip install --no-cache-dir uv==0.13.7
COPY pyproject.toml uv.lock README.md ./
COPY packages/core ./packages/core
RUN uv sync --locked --no-dev --extra server --no-editable

FROM registry.access.redhat.com/ubi9/python-312-minimal:9.9-1796252975@sha256:3de78e07a8dd91d26b5167bbbf8a3156b9d4c803ed694a1bfc59ac1c9593aeeb AS api

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GROUNDED_POLICY_STORE_DIR=/var/lib/grounded/policies \
    GROUNDED_MAX_REQUEST_BYTES=16777216

WORKDIR /opt/app-root/src
COPY --from=api-build --chown=1001:0 /opt/venv /opt/venv
USER 0
RUN microdnf -y update \
    && microdnf -y remove python3.12-pip-wheel \
    && microdnf -y clean all --enablerepo='*' \
    && mkdir -p /var/lib/grounded/policies \
    && chown -R 1001:0 /var/lib/grounded

USER 1001:0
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

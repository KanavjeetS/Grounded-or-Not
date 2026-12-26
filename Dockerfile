FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS api-build

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON=python3.12

WORKDIR /app
ARG INSTALL_RETRIEVAL_EXTRA=false
USER 0
RUN apt-get update \
    && apt-get -y upgrade \
    && apt-get install -y --no-install-recommends python3.12 python3.12-venv python3-pip ca-certificates \
    && python3.12 -m venv /opt/uv \
    && /opt/uv/bin/pip install --no-cache-dir uv==0.13.7 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock README.md ./
COPY packages/core ./packages/core
COPY apps/mcp_server ./apps/mcp_server
RUN if [ "$INSTALL_RETRIEVAL_EXTRA" = "true" ]; then \
      /opt/uv/bin/uv sync --locked --no-dev --extra server --extra backup --extra retrieval --no-editable; \
    else \
      /opt/uv/bin/uv sync --locked --no-dev --extra server --extra backup --no-editable; \
    fi

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS api

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GROUNDED_POLICY_STORE_DIR=/var/lib/grounded/policies \
    GROUNDED_MAX_REQUEST_BYTES=16777216

WORKDIR /opt/app-root/src
COPY --from=api-build --chown=1001:0 /opt/venv /opt/venv
USER 0
RUN apt-get update \
    && apt-get -y upgrade \
    && apt-get install -y --no-install-recommends python3.12-minimal libpython3.12-stdlib ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /var/lib/grounded/policies /var/lib/grounded-batches \
    && chown -R 1001:0 /var/lib/grounded /var/lib/grounded-batches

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
ARG VITE_OIDC_ISSUER=
ARG VITE_OIDC_CLIENT_ID=
ARG VITE_OIDC_SCOPES="openid profile email"
ARG VITE_OIDC_REDIRECT_URI=
ENV VITE_OIDC_ISSUER=${VITE_OIDC_ISSUER} \
    VITE_OIDC_CLIENT_ID=${VITE_OIDC_CLIENT_ID} \
    VITE_OIDC_SCOPES=${VITE_OIDC_SCOPES} \
    VITE_OIDC_REDIRECT_URI=${VITE_OIDC_REDIRECT_URI}
RUN npm run build

FROM nginx/nginx-unprivileged:1.30.7-alpine3.24@sha256:0c53a1f2890c3526bfd201440f0fd3970e5b78f80630f58284aad0d34b5ec7bd AS dashboard

USER root
# The upstream full Alpine image adds curl for DNS service-discovery tools.
# This dashboard uses Nginx proxying and BusyBox wget for readiness, not curl.
# Remove the unneeded vulnerable packages rather than ignoring scanner findings;
# fail the build if an upstream dependency still requires either one.
RUN apk upgrade --no-cache \
    && apk del --no-network curl \
    && ! apk info -e curl \
    && ! apk info -e libcurl \
    && command -v wget

COPY deploy/docker/default.conf.template /etc/nginx/templates/default.conf.template
COPY deploy/docker/10-read-grounded-api-key.sh /docker-entrypoint.d/10-read-grounded-api-key.sh
COPY --from=dashboard-build /workspace/apps/dashboard/dist /usr/share/nginx/html
USER 101
EXPOSE 8080

# Grounded or Not Helm chart

This chart installs the Grounded or Not API and dashboard, with optional stateless MCP, batch-worker services, and tenant-scoped API-key authentication, into an existing Kubernetes cluster. The API and MCP service can validate OIDC bearer tokens and scope policy access by tenant claim; the API also supports a mounted versioned tenant-key file for scoped API keys. The API defaults to one replica. Multiple replicas can use shared ReadWriteMany policy storage, or a database-only configuration with both policy history and impact reviews in PostgreSQL and filesystem-dependent batch, MCP, and scheduled policy backups disabled. Multi-replica batch processing additionally requires PostgreSQL and the external worker. Candidate impact reviews use a separate PostgreSQL database with forced row-level security for multi-replica access. The chart remains a deployment baseline, not the PRD's complete SaaS platform: managed key custody and remote backup control are not provided.

## Build and publish images

The default image names are local placeholders. Build the API and dashboard images from the repository root, push them to a registry available to the cluster, then set each repository and either an immutable tag or digest in a protected values file. A `sha256:` digest takes precedence over the tag:

```powershell
docker build --target api -t registry.example.com/grounded/api:0.1.0 .
docker build --target dashboard -t registry.example.com/grounded/dashboard:0.1.0 .
docker push registry.example.com/grounded/api:0.1.0
docker push registry.example.com/grounded/dashboard:0.1.0
```

For a private registry, create an `imagePullSecret` in the release namespace and set `imagePullSecrets` in the values file. Use immutable release tags and record the image digests in the deployment record.

## Install

API and external worker telemetry is opt-in through `api.telemetry`. Set `tracesExporter: none` and `metricsExporter: none` to disable both signals. When enabling OTLP, configure `otlpEndpoint` or the signal-specific endpoint (`tracesEndpoint` / `metricsEndpoint`). Metrics include HTTP request counts and duration plus batch item counts and durations, terminal job states, queue claim outcomes, and lease events. Attributes use only route templates, HTTP status codes, and fixed outcome labels; they do not contain tenant, batch, or answer identifiers. Store collector credentials as a Kubernetes Secret and set `api.telemetry.existingHeadersSecret.name` plus its key to expose the standard `OTEL_EXPORTER_OTLP_HEADERS` value to both services.

Create the namespace, a Kubernetes Secret containing a 32–512 character URL-safe API key under key `api-key`, and (if using Ingress) a TLS Secret. Do not put secret values in Helm values, command-line `--set` arguments, or source control. Set the secret's name in `api.existingApiKeySecret.name`.

To scale the API, set `api.replicas` above `1`. With filesystem policy history, provision the policy PVC with a ReadWriteMany storage class that supports the filesystem locking and atomic rename operations used by the policy store. Alternatively, configure both `api.policyStore.database.enabled` and `api.impactReviews.database.enabled` and disable filesystem-dependent batch jobs, MCP, and scheduled policy backups to use the database-only mode without a shared policy PVC. When batch jobs are enabled, configure the PostgreSQL runtime and worker credentials and enable `api.batchJobs.worker`; the chart rejects multi-replica SQLite-backed batch execution. Use shared Redis/Valkey-backed quota or idempotency settings when those features are enabled across replicas.

### Network isolation

Network policies are disabled by default because enforcement and permitted external destinations depend on the cluster's CNI and services. Set `networkPolicy.enabled: true` to isolate every pod created by this chart for both ingress and egress. The chart applies only the allow rules supplied in `networkPolicy.ingress` and `networkPolicy.egress`; an empty list denies that direction. Rules use standard Kubernetes `NetworkPolicy` syntax. For example, this permits same-namespace dashboard-to-API traffic and DNS egress to a common CoreDNS label set:

```yaml
networkPolicy:
  enabled: true
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/component: dashboard
      ports:
        - protocol: TCP
          port: 18091
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/component: api
      ports:
        - protocol: TCP
          port: 18091
```

Adapt selectors, ports, and destinations for the cluster. Add ingress-controller rules for dashboard or MCP access and egress rules for PostgreSQL, Redis/Valkey, object storage, telemetry, and identity-provider endpoints that are enabled in the deployment. Standard Kubernetes policies cannot allow FQDNs, so resolve external services to maintained CIDR ranges or use a CNI-specific policy mechanism. Verify that the CNI enforces `NetworkPolicy` and that node-originated readiness and liveness probes still work before applying the policy to production workloads.

Example `site-values.yaml`:

```yaml
api:
  image:
    repository: registry.example.com/grounded/api
    tag: 0.1.0
    # Prefer digest: sha256:<64-lowercase-hex-from-registry> for immutable pinning.
  existingApiKeySecret:
    name: grounded-api-key
dashboard:
  image:
    repository: registry.example.com/grounded/dashboard
    tag: 0.1.0
```

To enable shared API budgets, also set `api.quota.maxRequestsPerWindow` and `api.quota.windowSeconds`, then reference an existing Kubernetes Secret containing a Redis- or Valkey-compatible URL:

```yaml
api:
  quota:
    maxRequestsPerWindow: 300
    windowSeconds: 60
    existingRedisSecret:
      name: grounded-quota-backend
      key: redis-url
```

When quotas are enabled, the chart requires the named Secret. API requests receive `503` with `Retry-After` while the quota service is unavailable. Use a TLS URL and externally managed Redis/Valkey in deployed environments.

Optional per-tenant tiers use both `api.quota.tierLimits` and `api.quota.tenantTiers`. The first maps trusted tier names to per-window budgets; the second assigns authenticated tenant IDs to those tiers. Unmapped tenants retain `api.quota.maxRequestsPerWindow`. Set `api.quota.routeCosts` to charge selected API paths more than one budget unit per request.

To enable idempotent batch submission/cancellation/deletion and policy install, activation, and restore writes, configure `api.idempotency.existingRedisSecret.name` and `.key` with a Redis/Valkey URL Secret. The quota and idempotency features can reference the same Secret. Idempotency records are tenant-scoped and retained for 24 hours by default; set `api.idempotency.ttlSeconds` between 60 and 604800 seconds. API clients send an `Idempotency-Key` and reuse it only for retries of the same request.

For OIDC API or MCP bearer validation, set `api.oidc.issuer`, `api.oidc.audience`, and `api.oidc.jwksUrl` together in protected values. The services validate signed bearer tokens and map configured tenant and scope claims. Optionally set `api.oidc.roleClaim` and `api.oidc.roleScopeMap` to map signed identity-provider group/role values onto the API's existing least-privilege scopes; the same map is applied by the API and MCP. Do not also configure `api.existingApiKeySecret` when API OIDC is enabled; the chart rejects mixed auth modes. The dashboard image can include its public-client PKCE settings using `VITE_OIDC_ISSUER` and `VITE_OIDC_CLIENT_ID` build arguments; register its same-origin redirect URI with the identity provider. These settings are public and must not include a client secret.

```yaml
api:
  oidc:
    issuer: https://identity.example.com/
    audience: grounded-api
    jwksUrl: https://identity.example.com/.well-known/jwks.json
    tenantClaim: tenant_id
    scopesClaim: grounded_scopes
    # Optional: map exact signed role/group claims onto existing API scopes.
    roleClaim: groups
    roleScopeMap:
      support-analyst:
        - verification:run
        - evaluation:run
        - review:read
      policy-publisher:
        - policy:read
        - policy:prepare
        - policy:install
        - policy:publish
        - policy:activate
    algorithms: RS256
    jwksCacheSeconds: 300
```

Ensure the cluster's outbound policy allows the API pods and, when enabled, MCP pods to reach the configured JWKS endpoint over HTTPS.

Install the release:

```powershell
helm upgrade --install grounded deploy/helm/grounded-or-not `
  --namespace grounded --create-namespace `
  --values site-values.yaml
```

## Upgrade and rollback

Keep the same Helm release name and namespace, and keep the API and dashboard image digests pinned in the protected values file. Before upgrading, confirm that any database migration is compatible with the current and previous application versions, each configured database has a restorable backup, and the policy-store PVC has a rehearsed snapshot and restore procedure. See the [database operations guides](../../../docs/operations) for backend-specific migration and recovery steps.

Upgrade the existing release with the reviewed values file:

```powershell
helm upgrade grounded deploy/helm/grounded-or-not `
  --namespace grounded `
  --values site-values.yaml `
  --atomic --wait --timeout 15m
```

`--atomic` rolls Kubernetes resources back if Helm cannot complete the upgrade; it does not undo successful database migrations or restore application data. Follow the [deployment and rollback runbook](../../../docs/operations/release-rollback.md) for preflight, health checks, recovery, and incident recording.

The API is a ClusterIP service and has exactly one replica because the local policy store is single-writer. Its persistent volume claim defaults to 10 GiB and ReadWriteOnce. Confirm the cluster's default StorageClass or set `api.persistence.storageClassName` explicitly. Plan and rehearse storage snapshots and restores outside this chart.

The API's `/v1/guardrail/active` route is available to tenant-scoped tokens with `verification:run` and `policy:read`. Configure `api.trustedPolicyKeyrings` with one tenant ID and existing Secret name per tenant; each Secret must contain that tenant's trusted public `keyring.json`. The chart mounts those files read-only at `/var/lib/grounded/keyrings/<tenant-id>/keyring.json`. The endpoint resolves the signed active publication from that tenant's policy-store directory and returns its hash with the provisional decision. It currently checks signed clause text through the provisional verifier; structured-rule evaluation and tenant intent defaults remain open.

For example, create the API keyring Secret and add the matching entry to the release values:

```powershell
kubectl create secret generic grounded-acme-policy-keyring `
  --namespace grounded `
  --from-file=keyring.json=acme-keyring.json
```

```yaml
api:
  trustedPolicyKeyrings:
    - tenantId: acme
      existingSecretName: grounded-acme-policy-keyring
```

Durable batch jobs are optional. Enable `api.batchJobs.enabled` to use either tenant-scoped SQLite on a separate PVC or PostgreSQL through `api.batchJobs.database.existingSecret.name`. The Secret must contain the restricted runtime URL under `runtimeUrlKey` and the worker URL under `workerUrlKey`; the distinct worker role is granted a table-specific RLS policy for cross-tenant queue recovery and webhook delivery and does not need `BYPASSRLS`. Apply schema changes separately with the migration command and a schema-owner credential; do not put migration credentials in the API deployment. PostgreSQL enables and forces row-level security on batch, item, and webhook tables. Without the database Secret, configure `api.batchJobs.persistence.size`, `.storageClassName`, and `.accessModes` for SQLite. Jobs contain submitted answers and verification reports; the retention period defaults to 14 days and is configurable from 1 to 365.

See the [PostgreSQL batch operations guide](../../../docs/operations/postgres-batch.md) for database role provisioning and the separate migration procedure.

Candidate impact reviews can use PostgreSQL independently of batch storage. Enable `api.impactReviews.database.enabled`, set `api.impactReviews.database.existingSecret.name` to a Secret containing the restricted tenant-scoped runtime URL, and apply `python -m grounded.impact_store_postgres migrate` with a separate schema-owner credential before routing traffic. The optional Helm migration hook uses its own migration Secret and requires the distinct runtime role name. When disabled, the API uses tenant-separated SQLite files on the policy PVC. PostgreSQL uses forced tenant row-level security for review and audit data. See the [impact review PostgreSQL operations guide](../../../docs/operations/postgres-impact-reviews.md).

Signed policy history can also use PostgreSQL. Configure `api.policyStore.database.enabled` and a runtime Secret; the API sets the database tenant context only from authenticated tenant identity. Apply `python -m grounded.policy_store_postgres migrate` with separate migration credentials, or enable the chart's pre-install/pre-upgrade migration hook with its own Secret. The PostgreSQL policy backend preserves the signed publication and hash-chain checks, denies runtime updates and deletes, and accepts a verified restore only into an empty tenant store. See the [policy store PostgreSQL operations guide](../../../docs/operations/postgres-policy-store.md) for role setup, backup, restore, and multi-replica requirements.

## Scheduled impact-review retention

Optional scheduled impact-review retention uses `api.tenantKeys.existingSecret` to mount the API's versioned tenant-key JSON file and one `api.impactReviews.retention.tenants` entry per tenant schedule. The file uses the [`tenant-api-keys.schema.json`](../../../schemas/tenant-api-keys.schema.json) format; grant each retention token `policy:prepare` only. Store each plaintext token in a separate Kubernetes Secret and list its name in that tenant's schedule. Do not put token values or digests in Helm values or `--set` arguments.

Example protected values:

```yaml
api:
  tenantKeys:
    existingSecret:
      name: grounded-tenant-api-keys
      key: tenant-keys.json
  impactReviews:
    retention:
      tenants:
        - name: tenant-alpha
          schedule: "0 3 * * *"
          maxAgeDays: 90
          batchLimit: 10000
          maxPagesPerRun: 11
          tokenSecretName: tenant-alpha-retention-token
          tokenSecretKey: token
```

The chart rejects retention schedules when tenant-key-file authentication is absent or combined with OIDC/shared-key authentication. Each CronJob uses UTC scheduling, derives its UTC cutoff from `maxAgeDays`, deletes at most `batchLimit` rows per API request, and stops after `maxPagesPerRun`; if the last page is full, the Job fails because more records may remain. The next scheduled run retries the same cutoff policy idempotently. Set `schedule`, `maxAgeDays` (1–36500), `batchLimit` (1–10000), and `maxPagesPerRun` (1–100) independently per tenant. Use Kubernetes Secret rotation and rollout procedures to rotate the tenant key file and job token together. Legal holds require `policy:retention` and are excluded from retention; placement and release are recorded in append-only audit history.

### Scheduled impact review audit export

Configure `api.impactReviews.auditExport.s3.enabled: true`, require Object Lock, and supply either an existing AWS credentials Secret (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN`) or a workload identity service account. Add one `api.impactReviews.auditExport.tenants` entry per tenant with a UTC cron `schedule`, the expected API `tenantId`, a tenant-scoped `tokenSecretName` (scope `policy:retention`), and tenant-specific `s3Prefix` such as `s3://audit-bucket/tenant-alpha`. Before each page export, the CLI reads authenticated identity and fails if the token tenant does not match `tenantId`; each immutable page records its tenant ID. The CronJob exports both hold and deletion audit histories into separate prefixes, using content-addressed objects and verifying the bucket's default Object Lock retention and each uploaded object's active retention. Optional `pageLimit` (1–1000) and `maxPagesPerRun` (1–1000) bound each run, with a combined ceiling of one million rows. A full final page fails the Job; because each run starts at offset zero, this signals that the configured page budget needs adjustment or the audit history needs operator reconciliation. Audit page contents are not printed to logs.

This is a repeated offset-based scan of append-only history, not a transactional snapshot or independently monitored audit service. Concurrent event creation can cause overlap between pages; content addressing makes identical page retries safe, and later scheduled scans revisit the history. The API currently limits offsets to one million, so larger audit histories require a future cursor API. Operators must alert on failed Jobs, verify Object Lock retention remains effective for the required period, and reconcile exported pages against the source audit API. For a manual one-off export, use `grounded impact-review-hold-audit` and `grounded impact-review-retention-audit` with `--s3-prefix`.

Validate a downloaded local page with `grounded verify-impact-review-audit page.json --expected-tenant-id tenant-alpha`. Pass the content-addressed `s3://` object URI instead to verify its filename hash, S3 metadata hash, active Object Lock retention, page contents, and tenant ID.

An optional Helm pre-install/pre-upgrade hook can run the idempotent batch migration. Create a separate migration Secret containing the schema-owner URL under `migrationUrlKey`, set `api.batchJobs.database.migration.enabled: true` and `api.batchJobs.database.migration.existingSecretName`, then install or upgrade. The hook passes only the migration role names and migration URL to its short-lived Job; neither the API nor worker receives the schema-owner URL. Leave this disabled when migrations are managed by a separate deployment pipeline.

Signed completion hooks are optional. Put the protected per-tenant configuration JSON in a Kubernetes Secret under the `batch-webhooks.json` key, enable batch jobs, and set `api.batchJobs.webhooks.existingSecret.name`. The API mounts the file read-only, signs bounded completion metadata with each tenant's key, and retries from the durable SQLite outbox. The cluster must allow egress only to the intended HTTPS destinations. See the root README for the payload, signature, and receiver guidance.

For PostgreSQL-backed execution, enable `api.batchJobs.worker.enabled` to deploy the external worker. This also switches the API to external worker mode. Configure the PostgreSQL Secret as above and use a policy-store StorageClass with `api.persistence.accessModes: [ReadWriteMany]`; the worker mounts signed policy data read-only. Set `api.batchJobs.worker.replicas` (1–100), `leaseSeconds` (30–3600), and its resource requests/limits for your workload. If retrieval models are enabled, their PVCs must be mountable read-only by both API and worker pods. The worker uses the same tenant keyring and webhook Secret references as the API. Keep migration credentials out of both workloads.

## MCP service

Enable `mcp.enabled` to deploy the stateless `grounded-mcp` entry point from the API image. MCP requires the API's signed policy store to be shared read-only, so configure the policy PVC with a storage class that supports `ReadWriteMany`. The chart fails rendering if persistence, RWX access, OIDC issuer/audience/JWKS, a public HTTPS resource URL, or tenant keyrings are missing. MCP defaults to the API OIDC audience; set `mcp.audience` only when the identity provider issues a distinct audience. The service has no policy-write tools. Optional Tasks support is enabled with `mcp.batchTasks.enabled: true`; it also requires `api.batchJobs.enabled` and the API audience, because the MCP service forwards the caller's bearer token to the API. Task IDs map to durable API batch IDs and results are paged through the existing tenant-scoped batch endpoint.

Create one Kubernetes Secret per tenant containing the trusted public `keyring.json`. The secret must not contain signing/private keys:

```powershell
kubectl create secret generic grounded-acme-keyring `
  --namespace grounded `
  --from-file=keyring.json=acme-keyring.json
```

Add the tenant-scoped Secret reference to protected values. The projected read-only volume places each keyring under its tenant ID, matching the tenant claim validated from the OIDC token:

```yaml
api:
  persistence:
    accessModes:
      - ReadWriteMany
mcp:
  enabled: true
  resourceUrl: https://mcp.example.com/mcp
  tenantKeyrings:
    - tenantId: acme
      existingSecretName: grounded-acme-keyring
  ingress:
    enabled: true
    host: mcp.example.com
    tlsSecretName: grounded-mcp-tls
```

MCP is ClusterIP-only by default. For external clients, enable its dedicated TLS Ingress and point `mcp.resourceUrl` to the same host and `/mcp` path. This Ingress has no external-auth proxy annotation: MCP performs OAuth bearer-token validation itself. Keep it on a dedicated host and allow only the required routes at the cluster gateway. The existing dashboard Ingress continues to use its separate external-auth configuration.

MCP telemetry is opt-in. Set `mcp.telemetry.otlpEndpoint` or `mcp.telemetry.tracesEndpoint` to a reachable OTLP collector to export request spans. Spans contain only the normalized HTTP method, `/mcp` route, response status, and valid W3C parent context; tool arguments, answers, policy text, tenant IDs, and report contents are not recorded.

## External access

The dashboard Service is cluster-internal by default. To use this chart's NGINX Ingress, configure all of the following:

- A TLS Secret in the release namespace.
- An authenticated external-auth service supported by the NGINX Ingress controller.
- An API key Secret referenced by `api.existingApiKeySecret.name`.
- `ingress.enabled`, `ingress.host`, `ingress.tlsSecretName`, and `ingress.authUrl` using HTTPS in the protected values file.

The template refuses to render an Ingress without TLS and an external-auth URL. If a different gateway is used, leave chart Ingress disabled and route through that gateway. The dashboard does not authenticate users; the API key is a shared service credential, not user identity or tenant isolation.

## Scheduled policy backups

The chart can run a scheduled backup job using the same versioned API image. Create a ConfigMap in the release namespace with only the trusted public reviewer keyring:

```powershell
kubectl create configmap grounded-policy-keyring `
  --namespace grounded `
  --from-file=keyring.json=trusted-keyring.json
```

Enable scheduled verified backups in the protected values file:

```yaml
api:
  backups:
    enabled: true
    schedule: "0 2 * * *"
    retentionCount: 14
    existingKeyringConfigMap:
      name: grounded-policy-keyring
      key: keyring.json
    persistence:
      size: 20Gi
```

The job verifies the full ledger and every signed publication before writing a content-hashed JSON backup, then runs the restore validator against its local copy. It also creates and locally verifies a checkpoint for the previous completed UTC day. With S3 enabled it uploads and verifies the checkpoint under the `policy-anchors/` sub-prefix and verifies the remote backup as well; both use content-addressed keys and conditional writes. It keeps the newest `retentionCount` local backup and anchor files on its own PVC and never mounts private signing keys. Select a suitable storage class and monitor job failures and PVC capacity. Configure `api.policyStoreRestoreDir` separately to stage a dashboard restore.

For off-cluster recovery, enable `api.backups.s3` with an S3 prefix such as `s3://company-recovery/grounded/policy/`. The job uploads each content-addressed backup to that prefix and each daily anchor to its `policy-anchors/` sub-prefix, in addition to local PVC copies. Boto3 uses the workload's standard credential chain; for EKS workload identity, set `serviceAccountName` to a preconfigured annotated service account. Alternatively set `existingCredentialsSecret.name` to a namespace Secret with `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. Set `endpointUrl` and `region` for compatible object stores as needed. Configure storage-side lifecycle/Object Lock and least-privilege bucket policies; local retention does not delete remote objects and the chart does not set retention policy. Restore from an exact object URI with `grounded restore-policy-store s3://bucket/prefix/policy-store-<sha256>.json ...` from an environment with the backup extra installed. Verify a daily anchor from an exact URI with `grounded verify-policy-store-anchor s3://bucket/prefix/policy-anchors/policy-anchor-<date>-<sha256>.json --keyring keyring.json --store ./policy-store`. Remote artifacts are checked against their content hashes, signed publications, and event ledger. When S3 is enabled, the job requires bucket Object Lock with a positive default retention period by default and verifies retention on each uploaded artifact; the S3 identity needs GetBucketObjectLockConfiguration and GetObjectRetention permissions. Set requireObjectLock to false only for compatible stores where retention is managed and verified separately.

## Operational behavior

### Optional local retrieval model

The API image omits the large PyTorch retrieval extra by default. Build a compatible API image with Docker build argument `INSTALL_RETRIEVAL_EXTRA=true`, then preload the pinned Qwen3 artifact and `grounded-model.json` sidecar onto a PVC. Configure the chart with:

```yaml
api:
  embeddingModel:
    enabled: true
    existingClaim: grounded-qwen3-model
    mountPath: /models/qwen3
    modelPath: /models/qwen3
```

The chart mounts the embedding model PVC read-only and configures `GROUNDED_EMBEDDING_MODEL_DIR`. BM25 indexes continue to work without this image or volume. For optional candidate ordering, build the API image with `INSTALL_RETRIEVAL_EXTRA=true`, set `api.rerankerModel.enabled: true`, point `api.rerankerModel.existingClaim` to a read-only model PVC, and configure its mount/model paths. This sets `GROUNDED_RERANKER_MODEL_DIR`; the model loads on CPU and reorders at most 100 retrieved clauses. Both model paths require API memory sized for the model and workload. Dense, hybrid, and reranker evaluation remains a candidate-quality signal and needs reviewed retrieval labels.

- API and dashboard pods use non-root UIDs, read-only root filesystems, dropped capabilities, RuntimeDefault seccomp, no service-account token, resource requests/limits, and HTTP health probes.
- The API uses a Recreate update strategy with one replica and a zero-unavailable RollingUpdate strategy with multiple replicas; the chart enforces the shared-storage or database-only requirements above.
- API and dashboard write scratch/configuration data only to bounded memory-backed `emptyDir` mounts. The policy-store lock wait defaults to 5 seconds (`api.policyStoreLockTimeoutSeconds`); API lock timeouts return HTTP 503 with `Retry-After: 1`.
- The chart exposes staged policy-store restore through `api.policyStoreRestoreDir` and optional scheduled verified backups on a separate PVC and S3-compatible object storage. Remote retention and immutability policies are configured in the storage account. Before production, qualify the CNI-enforced network policy rules, external telemetry, SAML, tenant isolation, and other controls required by the deployment.
- The chart does not publish images. On a published `v<project-version>` GitHub release, the repository release workflow builds the API and dashboard images, attaches SBOM and maximum-mode provenance attestations, signs each image digest with Cosign keyless signing, and verifies the signature. Pin the resulting immutable digest in Helm values and verify it against the `release-images.yml` GitHub Actions identity before deployment. The image release workflow requires the tagged commit to be on `main` and its CI, CodeQL, and secret-scan runs to pass. This release automation establishes artifact provenance; it does not replace pilot acceptance, production qualification, or an operator's image approval process.

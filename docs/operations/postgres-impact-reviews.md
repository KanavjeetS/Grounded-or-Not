# PostgreSQL impact review operations

Use this backend when API replicas need tenant-isolated candidate impact reviews without sharing a filesystem for those records. The signed policy store and indexes still need their separately configured shared storage for multi-replica deployments. The API verifies its schema on connection and then uses the authenticated tenant ID with forced row-level security. The database stores only validated dependency projections, not answer text, model evidence, or the full verification report. Tenant users can delete records at or before a UTC cutoff, place and release legal holds, and list hold history through authenticated API routes. Optional per-tenant Helm CronJobs can schedule the same bounded deletion API for tenants using the API tenant-key-file authentication mode; scheduled and manual retention preserve active holds. Audit events remain in the database, so external immutable audit export is still an operator responsibility.

## Provision the database

Use a dedicated database and separate migration and runtime login roles. Set passwords through the database platform or a protected secret manager; do not put them in Helm values or source control.

```sql
CREATE ROLE grounded_impact_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE grounded_impact_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE DATABASE grounded_impact_reviews OWNER grounded_impact_migrator;
REVOKE CONNECT ON DATABASE grounded_impact_reviews FROM PUBLIC;
GRANT CONNECT ON DATABASE grounded_impact_reviews TO grounded_impact_runtime;
```

Connect to `grounded_impact_reviews` as the database administrator and assign its public schema to the migration role:

```sql
ALTER SCHEMA public OWNER TO grounded_impact_migrator;
```

The runtime role must be distinct from the migration role, must not own the tables, and must not be superuser or have `BYPASSRLS`. The migration creates the review, quota, retention-audit, active-hold, and hold-audit tables, applies `ENABLE` and `FORCE ROW LEVEL SECURITY`, installs tenant policies and append-only triggers, and grants the runtime role only the access required by the service. The runtime role cannot directly update or delete review records or mutate hold records; it can call bounded security-definer functions that take the authenticated tenant context from the database session, retain audit events, and enforce holds during pruning. These functions use fixed search paths and table-qualified names.

## Apply schema changes

The API does not run migrations on startup. Run this command as a deployment step with migration credentials and the runtime role name:

```powershell
$env:GROUNDED_IMPACT_REVIEW_MIGRATION_DATABASE_URL = '<migration-role URL>'
$env:GROUNDED_IMPACT_REVIEW_RUNTIME_DATABASE_ROLE = 'grounded_impact_runtime'
uv run --locked --extra server python -m grounded.impact_store_postgres migrate
```

The migration is idempotent and uses a PostgreSQL advisory lock. Give the API only the runtime URL through `GROUNDED_IMPACT_REVIEW_DATABASE_URL`; do not expose the migration URL to the API or worker.

## Deploy

For Docker Compose, place the runtime URL in the protected `.env` file and set `GROUNDED_IMPACT_REVIEW_DATABASE_URL`. Apply migrations separately using the repository's locked environment or a short-lived application container supplied with the migration URL. If the PostgreSQL URL is unset, the API uses `GROUNDED_IMPACT_REVIEW_STORE_DIR` and tenant-specific SQLite files.

For Helm, create a Secret with the runtime URL under `api.impactReviews.database.existingSecret.runtimeUrlKey`; enable `api.impactReviews.database.enabled`. The optional `api.impactReviews.database.migration` hook requires a separate migration Secret and is disabled by default. Keep PostgreSQL TLS verification enabled for remote database services.

The backend serializes same-tenant insert, retention, and hold mutations with transaction-scoped advisory locks. It caps each tenant at 100,000 records and 256 MB of dependency payload, individual artifacts at 2 MB, and a snapshot read at 8 MB/1,000 artifacts. Repeated identical content is deduplicated by tenant and SHA-256 digest. The append-only retention table records tenant, digest, snapshot, original timestamp, and deletion time; the runtime role cannot read or alter it directly. The active legal-hold table is visible only within the tenant RLS context, while the runtime role has no direct mutation permissions. Restricted security-definer functions place and release holds and append hold audit events with reason and credential ID. Separate restricted functions expose bounded tenant-scoped hold and deletion history while the runtime role still cannot query either audit table directly. Both manual pruning and scheduled retention exclude held digests. A delete request removes at most 10,000 eligible rows. Continue with another authenticated request if more rows meet the cutoff. The CLI can export bounded hold and deletion audit pages to content-addressed S3 objects after verifying bucket Object Lock defaults and active object retention; operators remain responsible for scheduling and reconciling each tenant's pages. The source audit tables remain in the application database, so this is not a remote audit service with independent operation. The signed policy store remains on its own persistent filesystem path.

For an operator audit query, connect with the trusted database administration role and scope the transaction to the tenant before selecting events:

```sql
BEGIN;
SELECT set_config('grounded.tenant_id', 'acme', true);
SELECT digest, snapshot_id, recorded_at, deleted_at
FROM grounded_impact_review_retention_audit
WHERE tenant_id = 'acme'
ORDER BY deleted_at, event_id;
COMMIT;
```

Replace `acme` with the tenant ID under investigation. This table-level log is protected by database privileges and append-only triggers; exporting it to an independently managed audit service remains a separate deployment requirement.

## Verification and recovery

After migration, deploy the API with the runtime URL and confirm `/health/ready` succeeds. The startup schema check verifies all five tables have forced RLS and the expected policies, retention and hold function privileges, and triggers. Back up and restore this database using the platform's documented procedures, independently from the policy-store backup workflow.

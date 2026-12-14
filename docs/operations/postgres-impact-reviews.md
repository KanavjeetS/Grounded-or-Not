# PostgreSQL impact review operations

Use this backend when API replicas need tenant-isolated candidate impact reviews without sharing a filesystem for those records. The signed policy store and indexes still need their separately configured shared storage for multi-replica deployments. The API verifies its schema on connection and then uses the authenticated tenant ID with forced row-level security. The database stores only validated dependency projections, not answer text, model evidence, or the full verification report. This store does not provide retention scheduling, external audit export, or legal hold management.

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

The runtime role must be distinct from the migration role, must not own the tables, and must not be superuser or have `BYPASSRLS`. The migration creates two tables, applies `ENABLE` and `FORCE ROW LEVEL SECURITY`, installs tenant policies and append-only triggers, and grants the runtime role only the access required by the service. The runtime role cannot update or delete review records. The metadata trigger uses a fixed search path and table-qualified names.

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

The backend serializes same-tenant insert quota checks with transaction-scoped advisory locks. It caps each tenant at 100,000 records and 256 MB of dependency payload, individual artifacts at 2 MB, and a snapshot read at 8 MB/1,000 artifacts. Repeated identical content is deduplicated by tenant and SHA-256 digest. Store backups, retention, residency, recovery, and access monitoring are managed by the database operator. The signed policy store remains on its own persistent filesystem path.

## Verification and recovery

After migration, deploy the API with the runtime URL and confirm `/health/ready` succeeds. The startup schema check verifies both tables have forced RLS and the expected policies and triggers. The PostgreSQL integration job runs the migration twice, checks tenant isolation and append-only permissions, and exercises deduplication and tenant quotas. Back up and restore this database using the platform's documented procedures, independently from the policy-store backup workflow.

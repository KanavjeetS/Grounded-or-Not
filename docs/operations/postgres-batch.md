# PostgreSQL batch operations

Use PostgreSQL when batch jobs must survive API restarts or run on independently scaled workers. Keep the runtime, worker, and migration roles separate. Submitted answers and verification reports are stored in the batch database, so apply the same retention, backup, access, and residency controls as other customer data.

## Provision roles and schema

Create three login roles through the database administrator's secret-management workflow:

- A migration role that owns the dedicated batch database and can run schema migrations.
- A runtime role for tenant-scoped API requests.
- A worker role for queue claiming, webhook delivery, and lease recovery.

The runtime and worker roles must be distinct, non-superuser roles without `BYPASSRLS`. Do not grant either role ownership of the database, schema, or tables. The migration command creates and owns the batch tables, forces row-level security, installs tenant policies, and grants the runtime and worker table access. The worker policy intentionally permits queue-wide visibility to the worker role; the API still uses the tenant-scoped runtime role for requests and results.

For a dedicated database, an administrator can provision role names and the database like this, then set each password interactively with `\password` in `psql`:

```sql
CREATE ROLE grounded_batch_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE grounded_batch_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE grounded_batch_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE DATABASE grounded_batches OWNER grounded_batch_migrator;
GRANT CONNECT ON DATABASE grounded_batches TO grounded_batch_runtime, grounded_batch_worker;
```

Connect to `grounded_batches` as the administrator and assign the dedicated schema to the migration role:

```sql
ALTER SCHEMA public OWNER TO grounded_batch_migrator;
```

Use a dedicated PostgreSQL database/schema for this feature. Do not point the migration command at a database where the migration role has ownership of unrelated application tables: it applies the batch schema and policies in `public`. Supply connection URLs through a protected secret manager, with TLS verification enabled for remote databases.

Run the migration as a one-off deployment step, before enabling API batch jobs or workers:

```powershell
$env:GROUNDED_BATCH_MIGRATION_DATABASE_URL = '<migration-role URL>'
$env:GROUNDED_BATCH_RUNTIME_DATABASE_ROLE = 'grounded_batch_runtime'
$env:GROUNDED_BATCH_WORKER_DATABASE_ROLE = 'grounded_batch_worker'
uv run --locked --extra server python -m grounded.batch_postgres migrate
```

Do not pass the migration URL through Helm values, command-line arguments, or the API/worker deployment. The migration is idempotent and uses a database advisory lock. Validate schema readiness with the application image or integration checks before routing batch requests.

## Deploy API and workers

Create a runtime Secret containing two keys: `database-url` for the runtime role and `worker-database-url` for the worker role. With Helm, enable `api.batchJobs.enabled` and set `api.batchJobs.database.existingSecret.name`. Optionally configure a separate Secret containing `migration-database-url`, set `api.batchJobs.database.migration.enabled: true`, and set `api.batchJobs.database.migration.existingSecretName` to run migration as a pre-install/pre-upgrade hook. Keep the migration URL in its own Secret; the API and worker never receive it. To enable external workers, also set `api.batchJobs.worker.enabled: true`, use `api.persistence.accessModes: [ReadWriteMany]`, and configure shared model PVCs if local models are enabled. The chart configures the API for external mode and deploys the requested number of workers.

For Compose, create a network with database egress restricted by the host or network policy, set the runtime/worker URLs and `GROUNDED_BATCH_NETWORK`, then run:

```powershell
docker compose --profile batch-worker -f compose.yaml -f compose.batch-worker.yaml up --build
```

Add the webhook, keyring, retrieval, or reranker Compose overlays to make those same protected files and local model artifacts available to workers. Do not connect an external worker to a SQLite batch store; it requires PostgreSQL and the worker URL.

## Recovery and operations

Workers reserve one batch at a time. Their lease defaults to 120 seconds, is refreshed during processing, and can be tuned from 30 to 3600 seconds. A replacement worker can recover a batch after its lease expires; a previous owner cannot write after handoff. Cancellation is durable and observed between verification requests, while an in-flight request is allowed to finish. Monitor queued/running age, worker restarts, lease-recovery counts, database connection failures, webhook backlog, and terminal failure rates. Exercise worker termination, database outage, cancellation, migration, and restore in staging before production use.

Do not run concurrent migrations from every API replica. Back up the batch database using the database platform's supported backup process and rehearse retention and restore independently from policy-store backups.

## Process-loss qualification (not a database replica or site failover test)

`python scripts/probe_worker_restart.py` runs locally with a fresh disposable SQLite store and no configured
providers. A spawned process reserves an item durably and signals its checkpoint. The parent kills only
that child, observes the active lease and checks that a second owner cannot claim early. A new process
waits for the real 30-second lease expiry, reclaims, rejects renewal by the old owner, and runs the
normal batch verification turn. The probe checks that the pending item finishes exactly once, another
tenant cannot read it, and replay matches the direct verifier's canonical report hash. It deletes its
test row. It uses a synthetic request, not client data, and bounds all waits.

On the initial local SQLite run this took 31.03 seconds, finished with one success and zero failures,
and matched `sha256:b4c3d942b3216b4cd76898d0c366829e8099c5a23593ac9680ce1adba39a4f5d`.
The normal PostgreSQL CI job runs the same probe before the existing integration tests, against its
disposable local PostgreSQL 17 test-service roles. Read that job's output on the specific commit before
claiming it passed there. Neither probe tests replicated databases, a production deployment, recovery
during actual network partition, or a cross-site failover.

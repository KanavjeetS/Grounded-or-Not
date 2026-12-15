# PostgreSQL policy-store operations

The PostgreSQL backend stores signed publication objects and activation events in tenant-scoped tables. It is intended for API replicas that need durable history without sharing the policy-store filesystem. Each API operation sets `grounded.tenant_id` from authenticated request state; the database enforces that value with forced row-level security. The event chain, publication signatures, content addresses, and timestamp resolution are verified by the same core routines as the local filesystem backend.

The runtime role can select and append rows, but cannot update or delete policy objects or events. Database triggers also reject updates and deletes. The application takes a transaction-scoped advisory lock per tenant while it verifies and appends history. PostgreSQL stores publications and event payloads; trusted public keyrings remain projected from operator-managed secrets.

## Provision the database and roles

Use a dedicated UTF-8 database and separate migration and runtime login roles. Set credentials through the database platform or a protected secret manager. The runtime role must not own the tables, be a member of the migration role, be a superuser, or have `BYPASSRLS`.

```sql
CREATE ROLE grounded_policy_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE grounded_policy_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE DATABASE grounded_policy OWNER grounded_policy_migrator ENCODING 'UTF8';
REVOKE CONNECT ON DATABASE grounded_policy FROM PUBLIC;
GRANT CONNECT ON DATABASE grounded_policy TO grounded_policy_runtime;
```

Connect to `grounded_policy` as the database administrator and set the schema owner:

```sql
ALTER SCHEMA public OWNER TO grounded_policy_migrator;
```

The migration creates the publication and event tables, enables and forces row-level security, installs tenant policies and append-only triggers, and grants the runtime role only `SELECT` and `INSERT`. The runtime connection URL must authenticate as `grounded_policy_runtime` (or the configured equivalent role).

## Apply schema changes

Migrations do not run during API startup. Apply them as a deployment step with the migration URL and the exact runtime role name:

```powershell
$env:GROUNDED_POLICY_STORE_MIGRATION_DATABASE_URL = '<migration-role URL>'
$env:GROUNDED_POLICY_STORE_RUNTIME_DATABASE_ROLE = 'grounded_policy_runtime'
uv run --locked --extra server python -m grounded.policy_store_postgres migrate
```

The migration is idempotent and serializes concurrent runs with a PostgreSQL advisory lock. Supply only the runtime URL to API processes as `GROUNDED_POLICY_STORE_DATABASE_URL`, and set `GROUNDED_POLICY_STORE_RUNTIME_DATABASE_ROLE` to the runtime login role. Do not expose migration credentials to API pods.

For Helm, set `api.policyStore.database.enabled`, reference a Secret containing the runtime URL, and optionally enable `api.policyStore.database.migration` with a separate migration Secret. The pre-install/pre-upgrade hook requires a non-elevated migration URL and the runtime role name. The PostgreSQL policy store requires authenticated tenant-scoped requests. If the database URL is absent, the API continues to use `GROUNDED_POLICY_STORE_DIR` and its tenant-separated filesystem layout.

The chart permits multiple API replicas without a shared policy PVC when both PostgreSQL policy history and PostgreSQL impact-review storage are enabled, their schema hooks are enabled, and batch jobs, MCP, and the filesystem policy-backup CronJob are disabled. Configure database-native backups, point-in-time recovery, and restore drills for both databases before using this topology. MCP and the scheduled filesystem policy-backup job continue to require the local policy-store backend.

## Backup and restore

The authenticated `/v1/policy-store/backup` route returns the normal content-hashed policy-store backup after verifying the complete event chain and every signed publication. The anchor routes produce and verify the same daily ledger checkpoints as the filesystem backend. Retain these artifacts outside the policy database under the organization's immutable-storage policy, and use PostgreSQL-native backups for service recovery.

The authenticated `/v1/policy-store/restore` route validates a backup with the shared restore validator and imports it only when that tenant's PostgreSQL policy store is empty. It rejects a populated store with HTTP 409, so a restore cannot silently replace active history. For a populated tenant, restore a database-level backup into a separately isolated recovery database and perform a controlled operator-led cutover. Test both artifact-level and database-level recovery before production.

Policy snapshots, retrieval indexes, caches, and other audit records remain outside this backend. Multi-replica deployments must separately place those components on an appropriate durable and tenant-isolated store.

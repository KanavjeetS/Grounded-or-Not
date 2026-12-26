# Disposable installed-release upgrade/rollback rehearsal

`python scripts/rehearse_release_rollback.py --store sqlite` checks out the fixed prior reviewed
baseline `26d52965d5fe79c8fbf7e7a58c9a243b9a0b550b` and the current commit by Git archive,
builds actual wheels for each, installs them without changing the existing locked runtime dependencies
into separate throwaway target directories, then imports and runs each release in a fresh Python process.
It verifies the imported module paths, actual package and pipeline versions, and wheel hashes. It uses
synthetic policy inputs and a single fresh, disposable database. On CI only, the same script
(`--store postgres-ci`) accepts the dedicated local service roles and performs the existing migration
against that service in each release phase, with no production endpoints, external model or credentials
copied into the evidence.

The [recorded local SQLite run](release-rollback-sqlite.json) exercised the exact prior baseline and
candidate commit `045dfede6ce8980b7df0c9f991022699239488a0`. It completed in 4.46 seconds. The
baseline created a completed receipt using a minimal valid stored item and a second durable queued
item using the actual old producer's normalized JSON shape. On upgrade, the current binary recovered
that item, returned the same idempotency receipt for the same normalized request, preserved the first
receipt and report, and re-created the exact old report hash. It then processed new lexical-screen and
unavailable-model-screen requests and drained all rows. On rollback to the old installed binary, prior
reports remain replayable, idempotency remains compatible, and the new profile reports are retrieved
unchanged but do **not** reproduce an old-pipeline replay hash. Every new profile remains degraded and
hands off. The inspected persisted batch schema shape matched in all three phases. All four rows
were invisible to the second tenant and deleted at the end. Wheel SHA-256 values identify those actual
builds; timestamps in wheel files can change a later build hash.

## Operational rollback boundaries

1. Stop accepting new batch uploads and model/lexical profile requests before downgrading a worker.
   Drain or preserve all queued profile-bearing work first; do not send a new-profile request to the
   old worker. Back up durable data through your normal approved operator procedure.
2. Use the old service for its compatible prior reports and direct deterministic verification only.
   The earlier baseline has a known producer/worker null-serialization mismatch for its normal
   batch uploads; this rehearsal does **not** qualify reopening legacy batch acceptance during rollback.
   Keep submissions paused until a compatible fixed version is restored.
3. Preserve new-profile report content and use the matching newer release for future replay. The old
   binary's `matched: false` is not a successful replay. Keep such reports in human-review flow; do not
   replace or normalize their provenance. The no-delivery-decision contract remains unchanged.
4. Restore the tested compatible new release before resuming normal batch acceptance; verify receipts,
   idempotency, tenant access and replay again on appropriate staging data.

The PostgreSQL CI job must pass its exact-head rehearsal independently. This exercise demonstrates
compatibility of old and new packaged code with a disposable store and controlled rollback conditions;
it does not establish production-site rollback, replicated database recovery, Redis transport
idempotency, backup restoration, or a live external service SLO. Idempotency is exercised at the
durable store boundary using the actual release-normalized payload bytes, not a fabricated Redis receipt.

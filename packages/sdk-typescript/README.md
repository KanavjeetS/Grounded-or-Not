# Grounded or Not TypeScript SDK

Typed Node.js client for the Grounded or Not verification API. Requires Node.js 22 or later.

```ts
import { GroundedClient } from '@grounded-or-not/sdk';

const client = new GroundedClient({
  baseUrl: 'http://127.0.0.1:18091',
  timeoutMs: 30_000,
});

const report = await client.verify({
  policy_set: 'Refund requests are reviewed within 14 days.',
  question: 'Can I get a refund?',
  answer: 'Refunds are reviewed within 14 days.',
});
console.log(report.answer_verdict);

const replay = await client.replay(report, {
  policy: 'Refund requests are reviewed within 14 days.',
  question: 'Can I get a refund?',
  answer: 'Refunds are reviewed within 14 days.',
});
console.log(replay.matched);
```

Durable JSONL verification batches are available through `submitBatch(blob, filename)`, `listBatches()`, `getBatch(id)`, `getBatchItems(id)`, `cancelBatch(id)`, and `deleteBatch(id)`. The SDK checks filename, upload size, pagination bounds, status values, and result shapes. Batch storage must be enabled on the API; each credential only sees its own tenant's jobs and needs `verification:run`.

`GroundedClient` validates requests and successful reports against the checked-in shared JSON Schemas. `guardrailActive()` also validates exact binding counts, signed source-review completeness, policy-coverage status, and each active diagnostic. The core applies a structured verdict only when the full clause review is signed by publication reviewers, every answer claim has one exact approved phrase binding, and each diagnosis has decisive policy evidence (plus a counterexample for contradictions). Incomplete coverage remains under review. `replay()` validates exact local inputs and checks the result against the report hash, pipeline version, and degraded status. `replayActive(report, inputs)` calls the tenant-authenticated historical signed-policy route; provide the original answer and the `resolved_at`, `publication_hash`, and `snapshot_id` returned by `guardrailActive()`. The SDK verifies those publication fields and the report identity in the replay response. Neither method promises cross-replica identity. `GroundedAPIError` exposes `statusCode`, `detail`, optional `requestId`, and an optional `retryAfter` response header; `GroundedContractError` identifies local or server contract violations; `GroundedTransportError` represents network and timeout failures. `healthLive()` validates the process liveness document. `healthReady()` returns service readiness, which is distinct from production readiness.

`analyzeAction()` sends a structured subject, action, object, context, and optional exception/scenario assumptions to `/v1/action-analysis`. It validates the request's top-level shape and checks the response's draft-analysis marker, but the returned result is not a verdict on natural-language text and does not verify policy coverage.

Policy signing helpers expose the signed publication workflow without handling private keys. `prepareApprovalMessage(snapshot, rules, asOf?)` returns the canonical base64 message for external reviewers to sign. `createPolicyPublication(snapshot, rules, approvals, keyring, asOf?)` creates the artifact and checks it through `/v1/policy-publication/verify` before returning it. `verifyPublication(publication, keyring)` can verify an artifact independently. The supplied keyring is caller-trusted; these helpers do not authenticate key ownership or manage key rotation.

`adjustPolicyClauseSpan(snapshot, rules, clauseId, start, end)` edits a draft clause's source offsets through `/v1/policy-clause-span` and returns the integrity-rebuilt snapshot and citation-adjusted rules. It validates integer offsets and response shape; the API rejects overlaps and any citation that would become dangling.

`runPolicyTests(snapshot, rules, registry, candidateSuite, customerContext?, asOf?)` runs a generated structured test suite through `/v1/policy-tests/run` and validates that the case results, summary, snapshot ID and publication gate agree. Each case needs two distinct caller-supplied reviewer decisions; disagreement requires a separate adjudicator and rationale. Reviewer identities remain unauthenticated, and passing this diagnostic suite does not establish natural-language coverage or policy coverage.

For source-clause coverage review, include `source_coverage_reviews` in the signed Policy IR and pass `{ requireSourceCoverageReview: true }` to `prepareApprovalMessage` or `createPolicyPublication`. Every source clause must have a reviewed governing or non-governing disposition; governing citations must span the full clause, non-governing entries need a rationale, and the publication signers must exactly match each clause review's reviewer IDs. This records signed owner review and does not independently prove that structured rules faithfully represent policy meaning.

To make publication repeat the gate server-side, pass `{ reviewedPolicyTests: { registry, candidateSuite, customerContext? } }` as the final options argument to `createPolicyPublication()`. The API regenerates and reruns the full candidate suite before creating a signed publication.

`createPolicyPublicationProof(publication, keyring, kind, itemId)` creates and verifies an inclusion proof for a `clause`, `rule`, or `claim_binding` leaf against the authenticated publication root. `verifyPolicyPublicationProof(publication, keyring, proof)` verifies a previously exported proof independently. The proof covers the complete leaf value, including the exact reviewed phrase and registry for a claim binding.

The policy-store methods expose the configured local history: `installPolicyPublication`, `inspectPolicyStore`, `backupPolicyStore`, `createPolicyStoreAnchor`, `verifyPolicyStoreAnchor`, `restorePolicyStore`, `activatePolicyPublication`, `resolvePolicyPublication`, `diagnosePublishedClaim`, and `diagnosePublishedPhrase`. Anchor creation and verification require `policy:read`; the artifact binds the last event before the selected completed UTC day ends and can be retained in an external write-once store. Backup export verifies every signed publication. Restore posts a backup and trusted keyring to `/v1/policy-store/restore`, which writes only to the separately configured, non-existent recovery path; an operator must point the API at the restored path and restart it. Grant the caller `policy:read` for export and the separate `policy:restore` scope for restore. Phrase diagnosis accepts a complete single-claim answer and matches it only to a reviewed exact phrase in the verified signed publication; it returns a candidate with `NEEDS_REVIEW` while policy coverage is unverified. They validate object responses and the publication hash input. Pass `idempotency_key` or `{ idempotencyKey: '...' }` to restore, install, or activate calls to reuse a key when retrying the same mutation against an API with Redis idempotency enabled. This store is single-tenant on the API host; the methods do not provide tenant identity or remote-store isolation.

`evaluateSuite(suiteYaml, gatesYaml?)` submits YAML benchmark and optional gate definitions to `/v1/eval`. The SDK validates the full response against the shared `schemas/evaluation-response.schema.json` contract and returns the generated `GroundedOrNotEvaluationResponse` type. The output is descriptive evaluation data; callers still need representative, adjudicated held-out labels and approved release gates before using it as production evidence.

`reviewSnapshot(snapshot, rules, answer, options?)` prepares provisional snapshot-bound evidence, with the same optional action, index, bindings, model diagnostics, customer context, and effective date controls as the API. It does not assign claim or answer verdicts. `compareReviews(left, right)` returns agreement metrics for two supplied review artifacts; reviewer IDs are caller-supplied and are not authenticated by this client.

`saveImpactReview(review)` and `listImpactReviews(snapshotId)` use the tenant-scoped candidate dependency store. Saving requires `policy:prepare`; listing requires `policy:read`. `deleteImpactReviewsBefore(before, limit)` removes a bounded page of old records for the authenticated tenant and requires `policy:prepare`; the API appends a retention audit event for each deletion. The client validates the shared impact-review schema, strips extra fields before saving, and verifies returned responses. Enable the API store with `GROUNDED_IMPACT_REVIEW_STORE_DIR`; its SQLite backend is local single-node storage.

`adjudicateReviews(left, right, adjudicatorId, decisions, answerDecisions?)` creates an adjudication artifact and checks its content hash through `verifyReviewAdjudication(artifact)`. The verification is an unkeyed integrity check only; neither reviewer nor adjudicator identity is authenticated by the SDK or API.

The client accepts custom headers for use behind an authenticated gateway or the API's optional `GROUNDED_API_KEY` bearer-key guard. Verification requests are not retried automatically because the endpoint does not yet define idempotency keys. Callers can pass an `AbortSignal` per request and configure an overall timeout.

## Build and package

Run these commands from this directory:

```sh
npm ci
npm test
npm pack
```

The generated verification and action-analysis types and runtime schemas are copied from the repository's shared contracts. Run `python scripts/sync_sdk_contracts.py` at the repository root after a schema change; CI runs the same command with `--check` to detect drift.

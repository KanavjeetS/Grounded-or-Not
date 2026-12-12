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

`GroundedClient` validates requests and successful reports against the checked-in shared JSON Schemas. `replay()` validates the report and exact original inputs, then validates the replay result against the submitted report's canonical hash, pipeline version, and degraded status. Replay covers the current local pipeline only; it does not promise historical artifacts or replica identity. `GroundedAPIError` exposes `statusCode`, `detail`, and an optional `requestId`; `GroundedContractError` identifies local or server contract violations; `GroundedTransportError` represents network and timeout failures. `healthLive()` validates the process liveness document. `healthReady()` returns service readiness, which is distinct from production readiness.

`analyzeAction()` sends a structured subject, action, object, context, and optional exception/scenario assumptions to `/v1/action-analysis`. It validates the request's top-level shape and checks the response's draft-analysis marker, but the returned result is not a verdict on natural-language text and does not verify policy coverage.

The client accepts custom headers for use behind an authenticated gateway or the API's optional `GROUNDED_API_KEY` bearer-key guard. Verification requests are not retried automatically because the endpoint does not yet define idempotency keys. Callers can pass an `AbortSignal` per request and configure an overall timeout.

## Build and package

Run these commands from this directory:

```sh
npm ci
npm test
npm pack
```

The generated verification and action-analysis types and runtime schemas are copied from the repository's shared contracts. Run `python scripts/sync_sdk_contracts.py` at the repository root after a schema change; CI runs the same command with `--check` to detect drift.

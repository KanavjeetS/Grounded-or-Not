import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { GroundedAPIError, GroundedClient, GroundedContractError, GroundedProtocolError, GroundedTransportError } from '../dist/client.js';

const report = JSON.parse(await readFile(new URL('../../core/grounded/sample_report.json', import.meta.url), 'utf8'));

test('sends a typed request and validates the shared report response', async () => {
  let called = false;
  const client = new GroundedClient({
    baseUrl: 'https://example.test/gateway',
    headers: { authorization: 'Bearer test-token' },
    fetch: async (input, init) => {
      called = true;
      assert.equal(new URL(input).pathname, '/gateway/v1/verify');
      assert.equal(new Headers(init?.headers).get('authorization'), 'Bearer test-token');
      assert.equal(JSON.parse(String(init?.body)).answer, 'A claim.');
      return new Response(JSON.stringify(report), { status: 200, headers: { 'content-type': 'application/json' } });
    },
  });
  const result = await client.verify({ answer: 'A claim.', policy_set: 'A policy.' });
  assert.equal(called, true);
  assert.equal(result.report_id, report.report_id);
});

test('validates requests before making network calls', async () => {
  const client = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => assert.fail('unexpected request') });
  await assert.rejects(client.verify({ policy_set: 'A policy.' }), GroundedContractError);
});

test('deletes old tenant impact reviews through a bounded audited request', async () => {
  const before = '2000-01-01T00:00:00Z';
  let request;
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async (input, init) => {
      request = { url: new URL(input), init };
      return Response.json({ schema_version: '0.1', cutoff: '2000-01-01T00:00:00.000Z', deleted: 3, audit_recorded: true });
    },
  });
  const result = await client.deleteImpactReviewsBefore(before, 3);
  assert.equal(result.deleted, 3);
  assert.equal(request.init.method, 'DELETE');
  assert.equal(request.url.pathname, '/v1/impact-reviews');
  assert.equal(request.url.searchParams.get('before'), '2000-01-01T00:00:00.000Z');
  assert.equal(request.url.searchParams.get('limit'), '3');
  await assert.rejects(client.deleteImpactReviewsBefore('2999-01-01T00:00:00Z'), GroundedContractError);
  await assert.rejects(client.deleteImpactReviewsBefore('2000-01-01', 3), GroundedContractError);
});

test('lists and mutates tenant legal holds with validated audit history', async () => {
  const digest = `sha256:${'a'.repeat(64)}`;
  const paths = [];
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async (input, init) => {
      const url = new URL(input);
      paths.push({ pathname: url.pathname, method: init?.method ?? 'GET', body: init?.body });
      if (url.pathname.endsWith('/audit')) return Response.json({ schema_version: '0.1', count: 1,
        events: [{ digest, action: 'placed', reason: 'Preserve', actor: 'legal-key', occurred_at: '2026-01-01T00:00:00Z' }] });
      if (init?.method === 'GET') return Response.json({ schema_version: '0.1', count: 1,
        holds: [{ digest, held: true, reason: 'Preserve', actor: 'legal-key', occurred_at: '2026-01-01T00:00:00Z' }] });
      const released = url.pathname.endsWith('/release');
      return Response.json({ schema_version: '0.1', digest, held: !released, changed: true,
        reason: JSON.parse(String(init?.body)).reason, actor: 'legal-key', occurred_at: '2026-01-01T00:00:00Z' });
    },
  });
  assert.equal((await client.listImpactReviewHolds()).holds[0].digest, digest);
  assert.equal((await client.placeImpactReviewHold(digest, 'Preserve')).held, true);
  assert.equal((await client.releaseImpactReviewHold(digest, 'Closed')).held, false);
  assert.equal((await client.listImpactReviewHoldAudit()).events[0].action, 'placed');
  assert.deepEqual(paths.map(item => item.pathname), [
    '/v1/impact-reviews/holds', '/v1/impact-reviews/holds',
    `/v1/impact-reviews/holds/${encodeURIComponent(digest)}/release`, '/v1/impact-reviews/holds/audit',
  ]);
  await assert.rejects(client.placeImpactReviewHold(digest, '   '), GroundedContractError);
});

test('lists per-record retention audit history for a tenant', async () => {
  const digest = `sha256:${'b'.repeat(64)}`;
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async input => {
      const url = new URL(input);
      assert.equal(url.pathname, '/v1/impact-reviews/retention/audit');
      assert.equal(url.searchParams.get('limit'), '5');
      assert.equal(url.searchParams.get('offset'), '10');
      return Response.json({ schema_version: '0.1', count: 1, events: [{ digest, snapshot_id: 'snapshot-a',
        recorded_at: '2026-01-01T00:00:00Z', deleted_at: '2026-02-01T00:00:00Z' }] });
    },
  });
  const result = await client.listImpactReviewRetentionAudit(5, 10);
  assert.equal(result.events[0].digest, digest);
});

test('preserves API status, detail, and request ID', async () => {
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async () => new Response(JSON.stringify({ detail: 'answer is required' }), {
      status: 422,
      headers: { 'content-type': 'application/json', 'x-request-id': 'req-123' },
    }),
  });
  await assert.rejects(client.verify({ answer: 'A claim.', policy_set: 'A policy.' }), error => {
    assert.ok(error instanceof GroundedAPIError);
    assert.equal(error.statusCode, 422);
    assert.equal(error.detail, 'answer is required');
    assert.equal(error.requestId, 'req-123');
    return true;
  });
});

test('rejects a successful response that violates the report schema', async () => {
  const client = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => Response.json({ bad: true }) });
  await assert.rejects(client.verify({ answer: 'A claim.', policy_set: 'A policy.' }), GroundedContractError);
});

test('reports malformed response JSON and reads readiness', async () => {
  const badJson = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => new Response('{') });
  await assert.rejects(badJson.healthReady(), GroundedProtocolError);

  const ready = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async input => new URL(input).pathname === '/health/ready'
      ? Response.json({ status: 'ready', production_ready: false })
      : assert.fail('unexpected request'),
  });
  assert.deepEqual(await ready.healthReady(), { status: 'ready', production_ready: false });
});

test('reads and validates process liveness', async () => {
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async input => new URL(input).pathname === '/health/live'
      ? Response.json({ status: 'alive', service: 'grounded-local-api' })
      : assert.fail('unexpected request'),
  });
  assert.deepEqual(await client.healthLive(), { status: 'alive', service: 'grounded-local-api' });

  const malformed = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => Response.json({ status: 'alive' }) });
  await assert.rejects(malformed.healthLive(), /Liveness response must contain string status and service fields/);
});

test('creates and verifies claim-binding inclusion proofs against the signed publication', async () => {
  const publication = { publication_hash: `sha256:${'1'.repeat(64)}`, merkle_root: `sha256:${'2'.repeat(64)}` };
  const proof = { kind: 'claim_binding', item_id: 'refund-v1' };
  const paths = [];
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async (input, init) => {
      const path = new URL(input).pathname;
      paths.push(path);
      if (path.endsWith('/proof/verify')) {
        return Response.json({ valid: true, publication_hash: publication.publication_hash,
          merkle_root: publication.merkle_root, kind: proof.kind, item_id: proof.item_id });
      }
      assert.equal(JSON.parse(String(init?.body)).kind, 'claim_binding');
      return Response.json({ schema_version: '0.1', publication_hash: publication.publication_hash,
        bundle_hash: `sha256:${'3'.repeat(64)}`, merkle_root: publication.merkle_root, proof });
    },
  });
  const result = await client.createPolicyPublicationProof(publication, { reviewers: {} }, 'claim_binding', 'refund-v1');
  assert.deepEqual(result.proof, proof);
  assert.deepEqual(paths, ['/v1/policy-publication/proof', '/v1/policy-publication/proof/verify']);
});

test('adjusts a policy clause span and validates offsets and response shape', async () => {
  const snapshot = { snapshot_id: `sha256:${'1'.repeat(64)}`, clauses: [{ clause_id: 'c1' }] };
  const rules = { rules: [] };
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async (input, init) => {
      assert.equal(new URL(input).pathname, '/v1/policy-clause-span');
      assert.deepEqual(JSON.parse(String(init?.body)), { snapshot, rules, clause_id: 'c1', start: 1, end: 5 });
      return Response.json({ snapshot, rules });
    },
  });
  assert.deepEqual(await client.adjustPolicyClauseSpan(snapshot, rules, 'c1', 1, 5), { snapshot, rules });
  await assert.rejects(client.adjustPolicyClauseSpan(snapshot, rules, 'c1', 5, 5), GroundedContractError);

  const malformed = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => Response.json({ snapshot, rules: {} }) });
  await assert.rejects(malformed.adjustPolicyClauseSpan(snapshot, rules, 'c1', 1, 5), GroundedProtocolError);
});

test('backs up and stages a policy store through the API', async () => {
  const backup = { schema_version: '0.1', backup_hash: `sha256:${'1'.repeat(64)}`, events: [], publications: [] };
  const restored = { schema_version: '0.1', restored: true, configured_store_dir: '/recovery', restart_required: true };
  const paths = [];
  const client = new GroundedClient({
    baseUrl: 'https://example.test',
    fetch: async (input, init) => {
      const path = new URL(input).pathname;
      paths.push(path);
      if (path.endsWith('/restore')) {
        assert.deepEqual(JSON.parse(String(init?.body)), { backup, keyring: { reviewers: {} } });
        assert.equal(new Headers(init?.headers).get('Idempotency-Key'), 'restore-attempt-1');
      }
      return Response.json(path.endsWith('/backup') ? backup : restored);
    },
  });
  assert.deepEqual(await client.backupPolicyStore({ reviewers: {} }), backup);
  assert.deepEqual(await client.restorePolicyStore(backup, { reviewers: {} }, { idempotencyKey: 'restore-attempt-1' }), restored);
  assert.deepEqual(paths, ['/v1/policy-store/backup', '/v1/policy-store/restore']);
});

test('classifies network failures as transport errors', async () => {
  const client = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => { throw new TypeError('offline'); } });
  await assert.rejects(client.healthReady(), GroundedTransportError);
});

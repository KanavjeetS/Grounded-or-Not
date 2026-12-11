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

test('classifies network failures as transport errors', async () => {
  const client = new GroundedClient({ baseUrl: 'https://example.test', fetch: async () => { throw new TypeError('offline'); } });
  await assert.rejects(client.healthReady(), GroundedTransportError);
});

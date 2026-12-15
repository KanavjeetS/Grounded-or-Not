import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

const snapshot = { snapshot_id: 'refunds@draft', clauses: [{ clause_id: 'refunds.txt/1#c1' }] };
const rules = { rules: [{ rule_id: 'refunds/R-4.2' }], claim_bindings: [{ binding_id: 'refunds/phrase-30-days' }] };
const approvals = { schema_version: '0.1', bundle_hash: 'sha256:abc', approvals: [] };
const keyring = { reviewers: {} };
const publication = { publication_hash: 'sha256:def', bundle_hash: 'sha256:abc', merkle_root: 'sha256:123',
  schema_version: '1.1', status: 'published', snapshot: { snapshot_id: 'refunds@draft' }, rules };
let activePublication = 'sha256:old';
let idempotencyEnabled = false;
let expectedHistoricalTimestamp = '';
const history = [
  { sequence: 1, action: 'publish', publication_hash: 'sha256:old', recorded_at: '2026-12-09T12:00:00Z', event_hash: 'sha256:event1' },
];

function storeState() {
  return { schema_version: '0.1', valid: true, event_count: history.length,
    publication_count: new Set(history.map(item => item.publication_hash)).size,
    current_publication_hash: activePublication, current_bundle_hash: 'sha256:abc', current_snapshot_id: 'refunds@draft', events: history };
}

test('shows a configurable OCR language only for Docling policy extraction', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('#policy-pdf-ocr-language')).toHaveCount(0);
  await page.locator('#policy-pdf-parser').selectOption('docling');
  await expect(page.locator('#policy-pdf-ocr-language')).toHaveValue('iso:en');
  await page.locator('#policy-pdf-ocr-language').fill('iso:fr');
  await expect(page.locator('#policy-pdf-ocr-language')).toHaveValue('iso:fr');
  await page.locator('#policy-pdf-parser').selectOption('pypdf');
  await expect(page.locator('#policy-pdf-ocr-language')).toHaveCount(0);
});

test('guided policy rule fields stay synchronized with the raw JSON draft', async ({ page }) => {
  const ruleSet = { schema_version: '0.1', ontology: {}, rules: [{
    rule_id: 'refunds/R-4.2', kind: 'PERMISSION', subject: 'customer', action: 'receive_refund', object: 'item',
    applies_to: {}, conditions: [], exceptions: [], overridden_by: [], materiality: 'eligibility', source: [],
    review: { status: 'proposed', by: [] },
  }] };
  await page.goto('/');
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(ruleSet)) });
  await expect(page.locator('#rule-0-subject')).toHaveValue('customer');
  await page.locator('#rule-0-subject').fill('member');
  await page.getByRole('button', { name: 'Edit raw rules JSON' }).click();
  const rawDraft = JSON.parse(await page.locator('#publication-rules-editor').inputValue()) as typeof ruleSet;
  expect(rawDraft.rules[0]?.subject).toBe('member');
  await page.getByRole('button', { name: 'Use guided rule fields' }).click();
  await expect(page.locator('#rule-0-subject')).toHaveValue('member');
  await page.locator('.guided-rule-advanced summary').click();
  const condition = [{ var: 'days_since_delivery', op: '<=', value: 14 }];
  await page.locator('#rule-0-conditions').fill(JSON.stringify(condition));
  await expect(page.locator('#rule-0-conditions')).toHaveAttribute('aria-invalid', 'false');
  await page.locator('#rule-0-conditions').fill('{');
  await expect(page.locator('#rule-0-conditions')).toHaveAttribute('aria-invalid', 'true');
  await expect(page.getByRole('button', { name: 'Check publication readiness' }).first()).toBeDisabled();
  await page.getByRole('button', { name: 'Edit raw rules JSON' }).click();
  expect(JSON.parse(await page.locator('#publication-rules-editor').inputValue()).rules[0].conditions).toEqual(condition);
  await page.getByRole('button', { name: 'Use guided rule fields' }).click();
  await page.getByRole('button', { name: 'Add rule' }).click();
  await expect(page.locator('#rule-1-rule_id')).toHaveValue('rule-2');
  await page.getByRole('button', { name: 'Remove rule' }).last().click();
  await expect(page.locator('#rule-1-rule_id')).toHaveCount(0);
  await page.getByRole('button', { name: 'Add claim phrase binding' }).click();
  await page.locator('#binding-0-phrase').fill('A refund is available within fourteen days.');
  await page.locator('#binding-0-subject').fill('customer');
  await page.locator('.guided-binding-list .guided-rule-advanced summary').click();
  await page.locator('#binding-0-registry').fill('{"conditions":[],"exception_ids":[]}');
  await page.getByRole('button', { name: 'Add required fact' }).click();
  await page.locator('#binding-0-must-mention-0-id').fill('refunds/required-order-id');
  await page.locator('#binding-0-must-mention-0-rule_id').fill('refunds/R-4.4');
  await page.locator('#binding-0-must-mention-0-fact').fill('Include the order number.');
  await page.locator('#binding-0-must-mention-0-phrases').fill('order number\norder ID');
  const accessibility = await new AxeBuilder({ page }).analyze();
  expect(accessibility.violations).toEqual([]);
  await page.getByRole('button', { name: 'Edit raw rules JSON' }).click();
  const bindingDraft = JSON.parse(await page.locator('#publication-rules-editor').inputValue()) as typeof ruleSet;
  const bindings = (bindingDraft as typeof ruleSet & { claim_bindings?: { phrase: string; claim: { subject: string }; registry: unknown }[] }).claim_bindings;
  expect(bindings?.[0]?.phrase).toBe('A refund is available within fourteen days.');
  expect(bindings?.[0]?.claim.subject).toBe('customer');
  expect(bindings?.[0]?.registry).toEqual({ conditions: [], exception_ids: [], must_mention: [{
    id: 'refunds/required-order-id', rule_id: 'refunds/R-4.4', fact: 'Include the order number.',
    phrases: ['order number', 'order ID'],
  }] });
});

test('prepares, verifies, and downloads a signed policy publication', async ({ page }) => {
  activePublication = 'sha256:old';
  idempotencyEnabled = false;
  history.splice(0, history.length,
    { sequence: 1, action: 'publish', publication_hash: 'sha256:old', recorded_at: '2026-12-09T12:00:00Z', event_hash: 'sha256:event1' });
  await page.route('**/v1/approval-message', async route => {
    expect(route.request().postDataJSON()).toEqual({ snapshot, rules, require_source_coverage_review: true });
    await route.fulfill({ json: { bundle_hash: 'sha256:abc', merkle_root: 'sha256:123', message_base64: 'eyJwdXJwb3NlIjoidGVzdCJ9' } });
  });
  await page.route('**/v1/auth/identity', async route => {
    await route.fulfill({ json: { schema_version: '0.1', tenant_id: 'local', tenant_scoped: false,
      auth_mode: 'local', key_id: 'local', scopes: ['api:admin'], expires_at: null,
      idempotency_enabled: idempotencyEnabled } });
  });
  await page.route('**/v1/policy-publication/verify', async route => {
    expect(route.request().postDataJSON()).toEqual({ publication, keyring });
    await route.fulfill({ json: { valid: true, publication_hash: publication.publication_hash, reviewers: ['reviewer-a', 'reviewer-b'] } });
  });
  await page.route('**/v1/policy-publication', async route => {
    expect(route.request().postDataJSON()).toEqual({ snapshot, rules, approvals, keyring, require_source_coverage_review: true });
    await route.fulfill({ json: publication });
  });
  await page.route('**/v1/policy-publication/proof', async route => {
    const body = route.request().postDataJSON() as { kind: string; item_id: string };
    expect(['clause', 'claim_binding']).toContain(body.kind);
    expect(body.item_id).toBe(body.kind === 'clause' ? 'refunds.txt/1#c1' : 'refunds/phrase-30-days');
    await route.fulfill({ json: { schema_version: '0.1', merkle_root: publication.merkle_root,
      proof: { schema_version: '0.1', kind: body.kind, item_id: body.item_id } } });
  });
  await page.route('**/v1/policy-publication/proof/verify', async route => {
    const body = route.request().postDataJSON() as { proof: { kind: string; item_id: string } };
    await route.fulfill({ json: { valid: true, merkle_root: publication.merkle_root,
      kind: body.proof.kind, item_id: body.proof.item_id } });
  });
  await page.route('**/v1/policy-store/install', async route => {
    expect(route.request().headers()['idempotency-key']).toBeUndefined();
    expect(route.request().postDataJSON()).toEqual({ publication, keyring });
    activePublication = publication.publication_hash;
    history.push({ sequence: history.length + 1, action: 'publish', publication_hash: activePublication,
      recorded_at: '2026-12-10T12:00:00Z', event_hash: 'sha256:event2' });
    await route.fulfill({ json: { action: 'publish', current_publication_hash: activePublication } });
  });
  await page.route('**/v1/policy-store/inspect', async route => {
    expect(route.request().postDataJSON()).toEqual({ keyring });
    await route.fulfill({ json: storeState() });
  });
  await page.route('**/v1/policy-store/backup', async route => {
    expect(route.request().postDataJSON()).toEqual({ keyring });
    await route.fulfill({ json: { schema_version: '0.1', backup_hash: `sha256:${'b'.repeat(64)}`,
      events: history, publications: [{ publication_hash: publication.publication_hash, publication }] } });
  });
  await page.route('**/v1/policy-store/restore', async route => {
    expect(route.request().headers()['idempotency-key']).toMatch(/^[0-9a-f-]{36}$/);
    expect(route.request().postDataJSON()).toMatchObject({ keyring,
      backup: { backup_hash: `sha256:${'b'.repeat(64)}` } });
    await route.fulfill({ json: { restored: true, configured_store_dir: '/var/lib/grounded/policy-recovery', restart_required: true } });
  });
  await page.route('**/v1/policy-store/activate', async route => {
    const body = route.request().postDataJSON() as { publication_hash: string; keyring: typeof keyring };
    expect(body.keyring).toEqual(keyring);
    activePublication = body.publication_hash;
    history.push({ sequence: history.length + 1, action: 'activate', publication_hash: activePublication,
      recorded_at: '2026-12-10T13:00:00Z', event_hash: 'sha256:event3' });
    await route.fulfill({ json: { action: 'activate', current_publication_hash: activePublication } });
  });
  await page.route('**/v1/policy-store/resolve', async route => {
    const body = route.request().postDataJSON() as { timestamp: string };
    expect(body.timestamp).toMatch(/Z$/);
    await route.fulfill({ json: { schema_version: '0.1', resolved_at: body.timestamp,
      activation_event: history[0], publication } });
  });
  await page.route('**/v1/policy-store/claim-diagnostic', async route => {
    expect(route.request().postDataJSON()).toMatchObject({
      timestamp: expectedHistoricalTimestamp, keyring,
      claim: { subject: 'customer', action: 'receive_refund', object: 'item', conditions: [] },
      registry: { conditions: [], exception_ids: [] },
    });
    await route.fulfill({ json: { diagnostic_status: 'UNVERIFIED_STRUCTURED_CLAIM_CANDIDATE',
      policy_resolution: { publication_hash: publication.publication_hash },
      claim_diagnostic: { diagnostic_verdict: 'SUPPORTED' }, natural_language_mapping_verified: false,
      registry_review_verified: false, policy_coverage_verified: false } });
  });

  await page.goto('/');
  await page.locator('#policy-store-keyring').setInputFiles({ name: 'keyring.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(keyring)) });
  await page.getByRole('button', { name: 'Inspect local policy history' }).click();
  await expect(page.getByText(/1 events · 1 versions · active sha256:old/)).toBeVisible();
  const freshStoreBackup = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download verified store backup' }).click();
  expect((await freshStoreBackup).suggestedFilename()).toBe('grounded-policy-store-bbbbbbbbbbbb.json');

  await page.locator('#publication-snapshot').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(snapshot)) });
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(rules)) });
  await page.getByRole('button', { name: 'Prepare reviewer message' }).click();
  await expect(page.locator('#approval-message')).toHaveValue('eyJwdXJwb3NlIjoidGVzdCJ9');

  await page.locator('#publication-approvals').setInputFiles({ name: 'approvals.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(approvals)) });
  await page.locator('#publication-keyring').setInputFiles({ name: 'keyring.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(keyring)) });
  await page.getByRole('button', { name: 'Verify and create publication' }).click();
  await expect(page.locator('.policy-publication').getByRole('status')).toContainText('reviewer-a, reviewer-b');
  await page.getByLabel('POLICY ITEM').selectOption('refunds.txt/1#c1');
  await page.getByRole('button', { name: 'Create inclusion proof' }).click();
  await expect(page.locator('.policy-publication').getByRole('status')).toContainText('Verified clause inclusion');
  const proofDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download verified inclusion proof' }).click();
  expect((await proofDownload).suggestedFilename()).toBe('policy-clause-refunds.txt_1_c1-proof.json');
  await page.getByLabel('INCLUSION PROOF ITEM TYPE').selectOption('claim_binding');
  await page.getByLabel('POLICY ITEM').selectOption('refunds/phrase-30-days');
  await page.getByRole('button', { name: 'Create inclusion proof' }).click();
  await expect(page.locator('.policy-publication').getByRole('status')).toContainText('Verified claim phrase binding inclusion');
  const bindingProofDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download verified inclusion proof' }).click();
  expect((await bindingProofDownload).suggestedFilename()).toBe('policy-claim_binding-refunds_phrase-30-days-proof.json');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download publication JSON' }).click();
  expect((await download).suggestedFilename()).toBe('policy-publication-abc.json');

  await page.getByRole('button', { name: 'Install in local policy store' }).click();
  await expect(page.getByText(/2 events · 2 versions · active sha256:def/).first()).toBeVisible();
  await page.getByRole('button', { name: 'Activate this version' }).click();
  await expect(page.getByText(/active sha256:old/).first()).toBeVisible();
  const storeBackupDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download verified store backup' }).click();
  expect((await storeBackupDownload).suggestedFilename()).toBe('grounded-policy-store-bbbbbbbbbbbb.json');
  await expect(page.locator('.policy-publication').getByRole('status')).toContainText('Downloaded verified store backup');
  const backup = { schema_version: '0.1', backup_hash: `sha256:${'b'.repeat(64)}`,
    events: history, publications: [{ publication_hash: publication.publication_hash, publication }] };
  await page.locator('#policy-store-backup-file').setInputFiles({ name: 'store-backup.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(backup)) });
  idempotencyEnabled = true;
  await page.getByRole('button', { name: 'Restore backup to staging' }).click();
  await expect(page.locator('.policy-publication').getByText(/Backup verified and restored to/))
    .toContainText('Point GROUNDED_POLICY_STORE_DIR there and restart the API');
  await page.locator('#policy-history-at').fill('2026-12-10T12:30');
  await page.getByRole('button', { name: 'Resolve historical publication' }).click();
  await expect(page.getByText(/HISTORICAL POLICY · sha256:def/)).toBeVisible();
  expectedHistoricalTimestamp = await page.locator('#policy-history-at').evaluate(element =>
    new Date((element as HTMLInputElement).value).toISOString());
  await page.getByRole('button', { name: 'Diagnose at this historical policy' }).click();
  await expect(page.getByText('Diagnostic candidate · supported')).toBeVisible();
});

test('generates review-only policy test candidates inside Policy Studio', async ({ page }) => {
  await page.route('**/v1/policy-test-candidates', async route => {
    expect(route.request().postDataJSON()).toMatchObject({
      registry: { conditions: [], exception_ids: [] }, customer_context: {}, as_of: null,
    });
    await route.fulfill({ json: {
      generation_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW', coverage_verified: false,
      registry_review_verified: false, natural_language_coverage: false,
      summary: { generated: 1, excluded: 1 },
      cases: [{ case_id: 'refunds/R-4.2:support', scenario: 'support', expected_diagnostic_verdict: 'SUPPORTED',
        claim: { subject: 'customer', action: 'receive_refund', object: 'item', conditions: [] }, review_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW' }],
      excluded_candidates: [{ case_id: 'refunds/R-4.2:contradict:0', reason: 'Diagnostic returned ABSTAIN.' }],
    } });
  });
  await page.goto('/');
  await page.locator('#publication-snapshot').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{"rules":[]}') });
  const panel = page.locator('.policy-test-review');
  await panel.getByRole('button', { name: 'Generate draft policy tests' }).click();
  await expect(panel.getByText('Draft policy tests · 1 generated · 1 excluded')).toBeVisible();
  await expect(panel.getByText(/Natural-language coverage, policy coverage, and registry review remain unverified/)).toBeVisible();
  await expect(panel.getByText('refunds/R-4.2:contradict:0: Diagnostic returned ABSTAIN.')).toBeVisible();
  const downloadPromise = page.waitForEvent('download');
  await panel.getByRole('button', { name: 'Download candidate JSON' }).click();
  expect((await downloadPromise).suggestedFilename()).toBe('grounded-policy-test-candidates.json');
});

test('discards policy test results when the draft changes during generation', async ({ page }) => {
  let releaseResponse!: () => void;
  const responseGate = new Promise<void>(resolve => { releaseResponse = resolve; });
  await page.route('**/v1/policy-test-candidates', async route => {
    await responseGate;
    await route.fulfill({ json: {
      generation_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW', coverage_verified: false,
      registry_review_verified: false, natural_language_coverage: false,
      summary: { generated: 1, excluded: 0 },
      cases: [{ case_id: 'old-draft', scenario: 'support', expected_diagnostic_verdict: 'SUPPORTED',
        claim: { conditions: [] }, review_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW' }], excluded_candidates: [],
    } });
  });
  await page.goto('/');
  await page.locator('#publication-snapshot').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{"rules":[]}') });
  const panel = page.locator('.policy-test-review');
  const candidateRequest = page.waitForRequest(request => request.url().includes('/v1/policy-test-candidates'));
  await panel.getByRole('button', { name: 'Generate draft policy tests' }).click();
  await candidateRequest;
  await page.getByRole('button', { name: 'Edit raw snapshot JSON' }).click();
  await page.locator('#publication-snapshot-editor').fill('{"snapshot_id":"new-draft"}');
  releaseResponse();
  await expect(panel.getByText('Draft policy tests · 1 generated · 0 excluded')).toHaveCount(0);
  await expect(panel.getByRole('button', { name: 'Generate draft policy tests' })).toBeEnabled();
});

test('rejects malformed policy test candidate responses', async ({ page }) => {
  await page.route('**/v1/policy-test-candidates', route => route.fulfill({ json: {
    generation_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW', coverage_verified: false,
    registry_review_verified: false, natural_language_coverage: false,
    summary: { generated: 2, excluded: 0 }, cases: [], excluded_candidates: [],
  } }));
  await page.goto('/');
  await page.locator('#publication-snapshot').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{"rules":[]}') });
  const panel = page.locator('.policy-test-review');
  await panel.getByRole('button', { name: 'Generate draft policy tests' }).click();
  await expect(panel.getByRole('alert')).toHaveText('The policy test response did not match the expected format.');
  await expect(panel.getByText(/generated · \d+ excluded/)).toHaveCount(0);
});

test('edits clause source spans without changing source document text', async ({ page }) => {
  const sourceText = 'Refunds within 14 days of delivery.';
  const snapshot = { snapshot_id: 'before', snapshot_hash_format: 'RFC8785', status: 'draft',
    documents: [{ document_id: 'refunds.txt', text: sourceText }],
    clauses: [{ clause_id: 'refunds.txt/1#before', document_id: 'refunds.txt', text: sourceText,
      chars: [0, sourceText.length], content_hash: 'before' }] };
  const rules = { rules: [] };
  await page.route('**/v1/policy-clause-span', async route => {
    expect(route.request().postDataJSON()).toMatchObject({ clause_id: 'refunds.txt/1#before', start: 1, end: sourceText.length });
    await route.fulfill({ json: { snapshot: { ...snapshot, snapshot_id: 'after',
      clauses: [{ ...snapshot.clauses[0], clause_id: 'refunds.txt/1#after', text: sourceText.slice(1), chars: [1, sourceText.length], content_hash: 'after' }] }, rules } });
  });
  await page.goto('/');
  await page.locator('#publication-snapshot').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(snapshot)) });
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(rules)) });
  await page.locator('#clause-0-start').fill('1');
  await expect(page.locator('.guided-clause p.sub').filter({ hasText: 'Revised source excerpt preview:' })).toContainText(sourceText.slice(1));
  await expect(page.locator('.policy-publication').getByRole('button', { name: 'Check publication readiness' })).toBeDisabled();
  await page.getByRole('button', { name: 'Save revised source span' }).click();
  await expect(page.getByText('Clause span saved. Snapshot integrity and rule source references were rebuilt.')).toBeVisible();
  await expect(page.locator('#clause-0-text')).toHaveValue(sourceText.slice(1));
  await page.getByRole('button', { name: 'Edit raw snapshot JSON' }).click();
  const updated = JSON.parse(await page.locator('#publication-snapshot-editor').inputValue()) as typeof snapshot;
  expect(updated.documents[0].text).toBe(sourceText);
  expect(updated.clauses[0].chars).toEqual([1, sourceText.length]);
});

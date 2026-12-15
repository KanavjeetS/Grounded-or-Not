import { test, expect } from '@playwright/test';

test('shows ownership and precedence changes in snapshot diff', async ({ page }) => {
  await page.route('**/v1/snapshot-diff', route => route.fulfill({ json: {
    schema_version: '0.1', before_snapshot: 'sha256:before', after_snapshot: 'sha256:after', snapshot_status: 'draft',
    matching: 'exact_text_within_document_by_occurrence', impact_computed: false,
    documents: [{ document: 'refunds.html', status: 'modified',
      before_metadata: { owner: 'Returns', effective: { from: '2026-01-01', to: null }, precedence: 10 },
      after_metadata: { owner: 'Customer Care', effective: { from: '2026-01-01', to: null }, precedence: 20 } }],
    clauses: { added: [], removed: [], retained: [] },
  } }));
  await page.goto('/');
  for (const id of ['diff-before', 'diff-after']) {
    await page.locator(`#${id}`).setInputFiles({ name: `${id}.json`, mimeType: 'application/json', buffer: Buffer.from('{}') });
  }
  await page.getByRole('button', { name: 'Compare snapshots', exact: true }).click();
  await expect(page.getByText('refunds.html · modified')).toBeVisible();
  await page.getByText('refunds.html · source metadata').click();
  await expect(page.getByText('Customer Care', { exact: false })).toBeVisible();
  await expect(page.getByText('"precedence": 20', { exact: false })).toBeVisible();
});

test('shows changed required facts matched to prior answer reviews', async ({ page }) => {
  await page.route('**/v1/snapshot-diff', route => route.fulfill({ json: {
    schema_version: '0.1', before_snapshot: 'sha256:before', after_snapshot: 'sha256:after', snapshot_status: 'draft',
    matching: 'exact_text_within_document_by_occurrence', impact_computed: true,
    documents: [], clauses: { added: [], removed: [], retained: [] },
    claim_bindings: [{ binding_id: 'refunds/return-window-v1', status: 'modified', changed_fields: ['registry'],
      before: { registry: { must_mention: [] } }, after: { registry: { must_mention: [{ id: 'refunds/order-number' }] } } }],
    required_facts: [{ binding_id: 'refunds/return-window-v1', fact_id: 'refunds/order-number', status: 'added',
      before: null, after: { id: 'refunds/order-number', fact: 'Include the order number.' } }],
    impact_analysis: { method: 'candidate_dependency_intersection', review_count: 1, potentially_impacted_claims: 1,
      coverage_verified: false, results: [{ review_index: 0, claim_id: 'claim-1', status: 'candidate_dependency_match',
        changed_clauses: [], changed_rules: [], changed_rules_for_action: [], changed_required_facts: ['refunds/order-number'],
        coverage_verified: false }] },
  } }));
  await page.goto('/');
  for (const id of ['diff-before', 'diff-after']) {
    await page.locator(`#${id}`).setInputFiles({ name: `${id}.json`, mimeType: 'application/json', buffer: Buffer.from('{}') });
  }
  await page.locator('#diff-impact-reviews').setInputFiles({ name: 'reviews.json', mimeType: 'application/json',
    buffer: Buffer.from('[{"snapshot_id":"sha256:before","dependencies":{"method":"candidate_evidence_closure","coverage_verified":false,"claims":[]}}]') });
  await page.getByRole('button', { name: 'Compare snapshots', exact: true }).click();
  await expect(page.getByText('REQUIRED FACT CHANGES')).toBeVisible();
  await expect(page.getByText('refunds/order-number · added', { exact: false })).toBeVisible();
  await expect(page.getByText('Review 1 · claim-1', { exact: false })).toBeVisible();
  await expect(page.getByText('required facts: refunds/order-number', { exact: false })).toBeVisible();
  await expect(page.getByText('Dependency coverage remains unverified.', { exact: false })).toBeVisible();
});

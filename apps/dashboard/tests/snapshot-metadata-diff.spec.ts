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

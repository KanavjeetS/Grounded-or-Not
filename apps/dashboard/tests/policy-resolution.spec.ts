import { test, expect } from '@playwright/test';

test('shows the rule precedence basis in draft action analysis', async ({ page }) => {
  await page.route('**/v1/action-analysis', route => route.fulfill({ json: {
    status: 'ALWAYS_DENIED', reason: 'All active scenarios are denied.', snapshot_id: 'sha256:example',
    snapshot_status: 'draft', analysis_scope: 'supplied_rules', coverage_verified: false,
    subject: 'customer', action: 'receive_refund', object: 'item', as_of: '2026-06-01', assumptions: [],
    governing_rules: ['permission', 'prohibition'], sources: [], source_metadata: [
      { rule_id: 'permission', status: 'ACTIVE', precedence: 10, documents: ['refunds.txt'] },
      { rule_id: 'prohibition', status: 'ACTIVE', precedence: 20, documents: ['clearance.txt'] },
    ], rule_conflict_resolutions: [{ higher_precedence_rule: 'prohibition', lower_precedence_rule: 'permission',
      resolution_basis: 'DOCUMENT_PRECEDENCE', higher_precedence: 20, lower_precedence: 10 }],
  } }));
  await page.goto('/');
  await page.locator('#snapshot-file').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#rules-file').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#analysis-action').fill('receive_refund');
  await page.locator('#analysis-date').fill('2026-06-01');
  await page.getByRole('button', { name: 'Analyze action', exact: true }).click();
  await expect(page.getByText('always denied', { exact: true })).toBeVisible();
  await expect(page.getByText('Rule prohibition takes priority over permission by document precedence.')).toBeVisible();
  await expect(page.getByText('Rule permission: source metadata active, precedence 10 (refunds.txt)')).toBeVisible();
});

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

test('shows source clauses and minimization status for an inconsistent required-facts core', async ({ page }) => {
  await page.route('**/v1/claim-diagnostic', route => route.fulfill({ json: {
    diagnostic_verdict: 'ABSTAIN', reason: 'Required facts are mutually inconsistent within the ontology.',
    conflict_core: { method: 'deletion_minimization', minimality_proven: true, ontology_constraints_included: true,
      items: [{ kind: 'required_condition', reference: { rule_id: 'refunds/R-true', condition_index: 0 },
        source_clauses: ['refunds.txt/1#abc'] }], source_clauses: ['refunds.txt/1#abc'] },
  } }));
  await page.goto('/');
  await page.locator('#snapshot-file').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#rules-file').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#analysis-action').fill('receive_refund');
  await page.getByRole('checkbox', { name: 'Diagnose a structured permission claim' }).check();
  await page.locator('#analysis-registry').fill(JSON.stringify({ conditions: [
    { rule_id: 'refunds/R-true', condition_index: 0 }, { rule_id: 'refunds/R-false', condition_index: 0 },
  ], exception_ids: [] }));
  await page.getByRole('button', { name: 'Diagnose claim', exact: true }).click();
  await expect(page.getByLabel('Required-fact conflict core')).toBeVisible();
  await expect(page.getByText('Deletion minimization proved no item can be removed. Ontology bounds were included.')).toBeVisible();
  await expect(page.getByText(/refunds\/R-true condition 0 · source clauses: refunds.txt\/1#abc/)).toBeVisible();
});

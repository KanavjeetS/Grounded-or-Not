import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const reportPath = new URL('../../../packages/core/grounded/sample_report.json', import.meta.url);
const report = JSON.parse(readFileSync(reportPath, 'utf8')) as Record<string, unknown>;

function activeResponse(applied: boolean) {
  const policyReport = structuredClone(report);
  const diagnosticStatus = applied
    ? 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY'
    : 'VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE';
  return {
    schema_version: '0.1', tenant_id: 'synthetic-tenant', resolved_at: '2026-12-13T12:00:00Z',
    publication_hash: `sha256:${'a'.repeat(64)}`, snapshot_id: 'refunds@synthetic-v1',
    report: policyReport,
    delivery: { answer_verdict: 'POLICY_VIOLATION', report_id: policyReport.report_id,
      action: 'block', reason: 'The report contains a policy violation.', provisional: true },
    policy_diagnostics: [{
      claim_id: 'c1', diagnostic_status: diagnosticStatus, answer_verdict: applied ? 'POLICY_VIOLATION' : 'NEEDS_REVIEW',
      binding: { binding_id: 'refunds/return-window-14-days-v1',
        phrase: 'Your clearance jacket can be refunded within 14 days.', reviewer_ids: ['reviewer-a', 'reviewer-b'] },
      claim_diagnostic: { diagnostic_verdict: 'CONTRADICTED' }, phrase_binding_verified: true,
      binding_review_record_signed: true, reviewer_identities_authenticated: false,
      policy_coverage_verified: applied,
    }],
    policy_diagnostics_truncated: false,
    policy_coverage: {
      schema_version: '0.1', answer_claim_count: 1, uniquely_bound_claim_count: 1,
      ambiguous_binding_claim_count: 0, unbound_claim_count: 0, exact_phrase_matching_only: true,
      required_facts_registry_verified: true, active_required_fact_count: 0,
      policy_coverage_verified: applied,
      source_review: {
        schema_version: '0.1', complete: true, source_clause_count: 1, reviewed_clause_count: 1,
        approved_clause_count: 1, governing_clause_count: 1, non_governing_clause_count: 0,
        unresolved_clause_count: 0, unresolved_clause_ids: [], unresolved_clause_ids_truncated: false,
        semantic_policy_coverage_verified: false,
      },
    },
  };
}

test('renders a decisive signed active-policy verdict and keeps delivery provisional', async ({ page }) => {
  await page.route('**/v1/guardrail/active', async route => {
    expect(route.request().postDataJSON()).toMatchObject({ answer: report.answer });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(activeResponse(true)) });
  });
  await page.goto('/');
  await page.getByLabel("Verify against the tenant's signed active policy").check();
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByText('SIGNED POLICY VERDICT', { exact: true })).toBeVisible();
  await expect(page.getByText(/Signed policy verdict applied: contradicted\. Answer verdict: policy violation\./)).toBeVisible();
  await expect(page.getByText('PROVISIONAL DELIVERY DECISION · BLOCK', { exact: true })).toBeVisible();
});

test('shows missing required facts with the governing source clause', async ({ page }) => {
  const body = activeResponse(true);
  body.report.missing_required_facts = [{
    fact: 'Include the order number and a photo of the item.',
    clause: 'refunds.txt/3#required-facts', materiality: 'procedure',
  }];
  await page.route('**/v1/guardrail/active', async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.goto('/');
  await page.getByLabel("Verify against the tenant's signed active policy").check();
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByText('MISSING REQUIRED FACTS', { exact: true })).toBeVisible();
  await expect(page.getByText('Include the order number and a photo of the item.', { exact: false })).toBeVisible();
  await expect(page.getByText('refunds.txt/3#required-facts')).toBeVisible();
});

test('rejects an applied diagnostic when whole-answer coverage is incomplete', async ({ page }) => {
  const body = activeResponse(false);
  body.policy_coverage.policy_coverage_verified = true;
  await page.route('**/v1/guardrail/active', async route => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.goto('/');
  await page.getByLabel("Verify against the tenant's signed active policy").check();
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByRole('alert')).toContainText('coverage and applied diagnostics are inconsistent');
  await expect(page.getByText('SIGNED POLICY REVIEW CANDIDATES', { exact: true })).toHaveCount(0);
});

test('connects a tenant and verifies then replays its generated signed policy through the dashboard', async ({ page }) => {
  const stateFile = process.env.GROUNDED_E2E_ACTIVE_DEMO_STATE;
  test.skip(!stateFile, 'Run through npm run test:e2e to provision the isolated tenant demo.');
  const state = JSON.parse(readFileSync(stateFile!, 'utf8')) as { demoDir: string; token: string };
  const answer = readFileSync(join(state.demoDir, 'answer.txt'), 'utf8');
  const context = JSON.parse(readFileSync(join(state.demoDir, 'context.json'), 'utf8')) as Record<string, unknown>;

  await page.goto('http://127.0.0.1:4174');
  await page.getByLabel('TENANT API KEY OR OIDC ACCESS TOKEN').fill(state.token);
  await page.getByRole('button', { name: 'Connect tenant' }).click();
  await expect(page.getByText('Tenant: synthetic-tenant')).toBeVisible();

  await page.locator('#customer-context').fill(JSON.stringify(context));
  await page.locator('#answer').fill(answer);
  await page.getByLabel("Verify against the tenant's signed active policy").check();
  await page.getByRole('button', { name: 'Check answer' }).click();

  await expect(page.getByText('SIGNED POLICY VERDICT', { exact: true })).toBeVisible();
  await expect(page.getByText(/Signed policy verdict applied: contradicted\. Answer verdict: policy violation\./)).toBeVisible();
  await expect(page.getByText('PROVISIONAL DELIVERY DECISION · HANDOFF', { exact: true })).toBeVisible();
  await expect(page.locator('.evidence').filter({ hasText: 'refunds.txt/' })).toHaveCount(2);

  await page.getByRole('button', { name: 'Replay signed policy' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Historical signed-policy replay matched the report hash.' })).toBeVisible();
});

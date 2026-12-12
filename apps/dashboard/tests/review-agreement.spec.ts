import { test, expect } from '@playwright/test';

test('compares reviewer labels and shows adjudication candidates', async ({ page }) => {
  await page.route('**/v1/review-agreement', route => route.fulfill({ json: {
    paired_claims: 2, coverage_complete: false, observed_agreement: 0.5, cohen_kappa: 0,
    only_left: [{ case_id: 'case-1', claim_id: 'c3' }], only_right: [],
    disagreements: [{ case_id: 'case-1', claim_id: 'c2', claim_sha256: 'b'.repeat(64), left: 'SUPPORTED', right: 'CONTRADICTED',
      left_rationale: 'Policy allows it under the 14 day window.', left_policy_citations: ['§2.1'],
      right_rationale: 'The clearance exception applies.', right_policy_citations: ['§4.3'] }],
  } }));
  await page.goto('/');
  for (const id of ['review-left', 'review-right']) {
    await page.locator(`#${id}`).setInputFiles({ name: `${id}.json`, mimeType: 'application/json', buffer: Buffer.from('{}') });
  }
  await page.getByRole('button', { name: 'Compare reviews' }).click();
  await expect(page.getByText('Cohen’s κ: 0.000', { exact: false })).toBeVisible();
  await expect(page.getByText('Incomplete overlap:', { exact: false })).toBeVisible();
  await expect(page.getByText('case-1 / c2: SUPPORTED vs CONTRADICTED')).toBeVisible();
  await page.getByText('Reviewer rationales and policy citations').click();
  await expect(page.getByText('First reviewer rationale: Policy allows it under the 14 day window.')).toBeVisible();
  await expect(page.getByText('Second reviewer citations: §4.3')).toBeVisible();
  await expect(page.getByText('Adjudication is disabled until both reviewers label the same complete claim set.')).toBeVisible();
  await expect(page.getByRole('form', { name: 'Adjudicate reviewer disagreements' })).toHaveCount(0);
});

test('adjudicates complete paired reviews and downloads the final artifact', async ({ page }) => {
  await page.route('**/v1/review-agreement', route => route.fulfill({ json: {
    paired_claims: 2, coverage_complete: true, observed_agreement: 0.5, cohen_kappa: 0,
    only_left: [], only_right: [],
    disagreements: [{ case_id: 'case-1', claim_id: 'c2', claim_sha256: 'b'.repeat(64), left: 'SUPPORTED', right: 'CONTRADICTED' }],
  } }));
  let sent: Record<string, unknown> | null = null;
  const artifact = { schema_version: '1.0', artifact_sha256: `sha256:${'c'.repeat(64)}`,
    final_labels: [{ case_id: 'case-1', claim_id: 'c2', label: 'CONTRADICTED' }], adjudications: [] };
  await page.route('**/v1/review-adjudication', async route => {
    sent = route.request().postDataJSON();
    await route.fulfill({ json: artifact });
  });
  await page.goto('/');
  for (const id of ['review-left', 'review-right']) {
    await page.locator(`#${id}`).setInputFiles({ name: `${id}.json`, mimeType: 'application/json', buffer: Buffer.from('{}') });
  }
  await page.getByRole('button', { name: 'Compare reviews' }).click();
  await page.getByLabel('ADJUDICATOR ID').fill('reviewer-c');
  await page.getByLabel('FINAL LABEL').selectOption('CONTRADICTED');
  await page.getByLabel('RATIONALE').fill('The cited clause expressly excludes this condition.');
  await page.getByRole('button', { name: 'Create adjudicated label artifact' }).click();
  await expect(page.getByText(`Adjudicated artifact ${artifact.artifact_sha256}`, { exact: false })).toBeVisible();
  expect(sent).toEqual({
    left: {}, right: {}, adjudicator_id: 'reviewer-c',
    decisions: [{ case_id: 'case-1', claim_id: 'c2', claim_sha256: 'b'.repeat(64), label: 'CONTRADICTED', rationale: 'The cited clause expressly excludes this condition.' }],
    answer_decisions: [],
  });
  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download adjudicated labels' }).click();
  expect((await downloadPromise).suggestedFilename()).toBe('grounded-adjudicated-labels.json');
});

import { test, expect } from '@playwright/test';

test('compares reviewer labels and shows adjudication candidates', async ({ page }) => {
  await page.route('**/v1/review-agreement', route => route.fulfill({ json: {
    paired_claims: 2, coverage_complete: false, observed_agreement: 0.5, cohen_kappa: 0,
    only_left: [{ case_id: 'case-1', claim_id: 'c3' }], only_right: [],
    disagreements: [{ case_id: 'case-1', claim_id: 'c2', left: 'SUPPORTED', right: 'CONTRADICTED' }],
  } }));
  await page.goto('/');
  for (const id of ['review-left', 'review-right']) {
    await page.locator(`#${id}`).setInputFiles({ name: `${id}.json`, mimeType: 'application/json', buffer: Buffer.from('{}') });
  }
  await page.getByRole('button', { name: 'Compare reviews' }).click();
  await expect(page.getByText('Cohen’s κ: 0.000', { exact: false })).toBeVisible();
  await expect(page.getByText('Incomplete overlap:', { exact: false })).toBeVisible();
  await expect(page.getByText('case-1 / c2: SUPPORTED vs CONTRADICTED')).toBeVisible();
});

import { expect, test } from '@playwright/test';

test('generates and labels draft policy test candidates', async ({ page }) => {
  await page.route('**/v1/policy-test-candidates', async route => {
    expect(route.request().postDataJSON()).toMatchObject({
      registry: { conditions: [], exception_ids: [] }, customer_context: {},
    });
    await route.fulfill({ json: {
      generation_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW', coverage_verified: false,
      registry_review_verified: false, natural_language_coverage: false,
      summary: { generated: 1, excluded: 2 },
      cases: [{ case_id: 'refunds/R-4.2:support', scenario: 'support', expected_diagnostic_verdict: 'SUPPORTED',
        claim: { conditions: [{ var: 'days_since_delivery', op: '<=', value: 14 }] }, review_status: 'DRAFT_REQUIRES_POLICY_OWNER_REVIEW' }],
      excluded_candidates: [{ case_id: 'case-2', reason: 'Diagnostic returned ABSTAIN.' }],
    } });
  });
  await page.goto('/');
  await page.locator('#snapshot-file').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#rules-file').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.getByRole('button', { name: 'Generate draft policy tests' }).first().click();
  await expect(page.getByText('Draft policy tests · 1 generated · 2 excluded')).toBeVisible();
  await expect(page.getByText(/Natural language coverage, policy coverage, and registry review remain unverified/)).toBeVisible();
  await expect(page.getByText('case-2: Diagnostic returned ABSTAIN.')).toBeVisible();
  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download candidate JSON' }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe('grounded-policy-test-candidates.json');
});

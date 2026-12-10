import { expect, test } from '@playwright/test';

test('shows local API health and current verifier limitation', async ({ page }) => {
  await page.route('**/health/ready', async route => {
    await route.fulfill({ json: {
      schema_version: '0.1', status: 'ready', service: 'grounded-local-api',
      pipeline_version: '0.1.0', production_ready: false,
      verification: {
        mode: 'conservative_provisional', automatic_verdicts: false,
        reason: 'The current verifier abstains pending semantic policy binding and evidence verification.',
      }, checks: { request: { status: 'ready' }, report: { status: 'ready' } },
      optional_integrations: {},
    } });
  });

  await page.goto('/');

  await expect(page.getByText('LOCAL API READY')).toBeVisible();
  await expect(page.getByText(/current verifier abstains pending semantic policy binding/i)).toBeVisible();
});

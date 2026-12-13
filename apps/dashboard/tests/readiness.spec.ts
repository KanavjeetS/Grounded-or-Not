import { expect, test } from '@playwright/test';

test('shows local API health and current verifier limitation', async ({ page }) => {
  let readinessRequests = 0;
  await page.route('**/health/ready', async route => {
    readinessRequests += 1;
    await route.fulfill({ json: {
      schema_version: '0.1', status: 'ready', service: 'grounded-local-api',
      pipeline_version: '0.1.0', production_ready: false,
      verification: {
        mode: 'conservative_provisional', automatic_verdicts: false,
        reason: 'The current verifier abstains pending semantic policy binding and evidence verification.',
      }, checks: { request: { status: 'ready' }, report: { status: 'ready' } },
      optional_integrations: { qwen3_embedding_model: 'disabled' },
    } });
  });

  await page.goto('/');

  await expect(page.getByText('LOCAL API READY')).toBeVisible();
  await expect(page.getByText(/current verifier abstains pending semantic policy binding/i)).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Service readiness' })).toBeVisible();
  await expect(page.getByText('Production qualification')).toBeVisible();
  await expect(page.getByText('Not qualified')).toBeVisible();
  await expect(page.getByText('Request', { exact: true })).toBeVisible();
  await page.getByText('Optional integrations').click();
  await expect(page.getByText('Qwen3 Embedding Model')).toBeVisible();
  await page.getByRole('button', { name: 'Refresh status' }).click();
  await expect.poll(() => readinessRequests).toBe(2);
});

test('shows the difference between runtime outage and production qualification', async ({ page }) => {
  await page.route('**/health/ready', async route => {
    await route.fulfill({ status: 503, json: {
      schema_version: '0.1', status: 'unready', service: 'grounded-local-api',
      pipeline_version: '0.1.0', production_ready: false,
      checks: { request: { status: 'unavailable', reason: 'The packaged request contract is invalid.' } },
    } });
  });
  await page.goto('/');
  await expect(page.getByText('LOCAL API UNAVAILABLE')).toBeVisible();
  await expect(page.locator('.operations-summary')).toContainText('Unready');
  await expect(page.locator('.operations-summary')).not.toContainText('Unavailable');
  await expect(page.getByText('The packaged request contract is invalid.')).toBeVisible();
});

test('fails closed when the readiness response has invalid nested data', async ({ page }) => {
  await page.route('**/health/ready', async route => {
    await route.fulfill({ json: {
      status: 'ready', production_ready: true,
      checks: { request: null },
    } });
  });
  await page.goto('/');
  await expect(page.getByText('LOCAL API UNAVAILABLE')).toBeVisible();
  await expect(page.locator('.operations-summary')).toContainText('Not qualified');
});

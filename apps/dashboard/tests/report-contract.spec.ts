import { expect, test } from '@playwright/test';

test('renders the shared, schema-validated sample report', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Example result' })).toBeVisible();
  await expect(page.getByText('policy violation', { exact: true })).toBeVisible();
  await expect(page.getByText('refunds@v7/4.3', { exact: false })).toBeVisible();
});

test('rejects an API response that does not match the shared report schema', async ({ page }) => {
  await page.route('**/v1/verify', async route => {
    expect(route.request().postDataJSON()).toMatchObject({
      policy_set: 'Unused items in original packaging can be returned within 14 days of delivery. Final-sale and clearance items are not refundable.',
    });
    expect(route.request().postDataJSON()).not.toHaveProperty('policy');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ schema_version: '2.0' }),
    });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByRole('alert')).toContainText('invalid report');
  await expect(page.getByText('refunds@v7/4.3', { exact: false })).toBeVisible();
});

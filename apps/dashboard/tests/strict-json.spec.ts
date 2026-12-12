import { test, expect } from '@playwright/test';

test('rejects duplicate keys in uploaded draft JSON', async ({ page }) => {
  await page.goto('/');
  await page.locator('#snapshot-file').setInputFiles({
    name: 'snapshot.json',
    mimeType: 'application/json',
    buffer: Buffer.from('{"metadata":{"status":"draft","status":"published"}}'),
  });
  await expect(page.getByRole('alert')).toContainText('Duplicate JSON object key: "status".');
});

test('rejects duplicate keys in JSON text fields', async ({ page }) => {
  await page.goto('/');
  for (const id of ['snapshot-file', 'rules-file']) {
    await page.locator(`#${id}`).setInputFiles({ name: `${id}.json`, mimeType: 'application/json', buffer: Buffer.from('{}') });
  }
  await page.locator('#analysis-context').fill('{"customer":{"tier":"standard","\\u0074ier":"premium"}}');
  await page.locator('#analysis-action').fill('receive_refund');
  await page.getByRole('button', { name: 'Analyze action', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Duplicate JSON object key: "tier".');
});

test('rejects duplicate keys in Playground customer context before verification', async ({ page }) => {
  let requestSent = false;
  await page.route('**/v1/verify', async route => {
    requestSent = true;
    await route.fulfill({ status: 500, contentType: 'application/json', body: '{}' });
  });
  await page.goto('/');
  await page.locator('#customer-context').fill('{"item":{"category":"clearance","category":"regular"}}');
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByRole('alert')).toContainText('Duplicate JSON object key: "category".');
  expect(requestSent).toBe(false);
});

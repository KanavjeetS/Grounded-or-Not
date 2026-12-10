import { expect, test } from '@playwright/test';

const snapshot = { snapshot_id: 'refunds@draft', clauses: [] };
const rules = { rules: [] };
const approvals = { schema_version: '0.1', bundle_hash: 'sha256:abc', approvals: [] };
const keyring = { reviewers: {} };
const publication = { publication_hash: 'sha256:def', bundle_hash: 'sha256:abc', status: 'published' };

test('prepares, verifies, and downloads a signed policy publication', async ({ page }) => {
  await page.route('**/v1/approval-message', async route => {
    expect(route.request().postDataJSON()).toEqual({ snapshot, rules });
    await route.fulfill({ json: { bundle_hash: 'sha256:abc', message_base64: 'eyJwdXJwb3NlIjoidGVzdCJ9' } });
  });
  await page.route('**/v1/policy-publication/verify', async route => {
    expect(route.request().postDataJSON()).toEqual({ publication, keyring });
    await route.fulfill({ json: { valid: true, publication_hash: publication.publication_hash, reviewers: ['reviewer-a', 'reviewer-b'] } });
  });
  await page.route('**/v1/policy-publication', async route => {
    expect(route.request().postDataJSON()).toEqual({ snapshot, rules, approvals, keyring });
    await route.fulfill({ json: publication });
  });

  await page.goto('/');
  await page.locator('#publication-snapshot').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(snapshot)) });
  await page.locator('#publication-rules').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(rules)) });
  await page.getByRole('button', { name: 'Prepare reviewer message' }).click();
  await expect(page.locator('#approval-message')).toHaveValue('eyJwdXJwb3NlIjoidGVzdCJ9');

  await page.locator('#publication-approvals').setInputFiles({ name: 'approvals.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(approvals)) });
  await page.locator('#publication-keyring').setInputFiles({ name: 'keyring.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(keyring)) });
  await page.getByRole('button', { name: 'Verify and create publication' }).click();
  await expect(page.getByRole('status')).toContainText('reviewer-a, reviewer-b');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download publication JSON' }).click();
  expect((await download).suggestedFilename()).toBe('policy-publication-abc.json');
});

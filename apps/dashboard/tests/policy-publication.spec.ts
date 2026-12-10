import { expect, test } from '@playwright/test';

const snapshot = { snapshot_id: 'refunds@draft', clauses: [{ clause_id: 'refunds.txt/1#c1' }] };
const rules = { rules: [{ rule_id: 'refunds/R-4.2' }] };
const approvals = { schema_version: '0.1', bundle_hash: 'sha256:abc', approvals: [] };
const keyring = { reviewers: {} };
const publication = { publication_hash: 'sha256:def', bundle_hash: 'sha256:abc', merkle_root: 'sha256:123', status: 'published' };

test('prepares, verifies, and downloads a signed policy publication', async ({ page }) => {
  await page.route('**/v1/approval-message', async route => {
    expect(route.request().postDataJSON()).toEqual({ snapshot, rules });
    await route.fulfill({ json: { bundle_hash: 'sha256:abc', merkle_root: 'sha256:123', message_base64: 'eyJwdXJwb3NlIjoidGVzdCJ9' } });
  });
  await page.route('**/v1/policy-publication/verify', async route => {
    expect(route.request().postDataJSON()).toEqual({ publication, keyring });
    await route.fulfill({ json: { valid: true, publication_hash: publication.publication_hash, reviewers: ['reviewer-a', 'reviewer-b'] } });
  });
  await page.route('**/v1/policy-publication', async route => {
    expect(route.request().postDataJSON()).toEqual({ snapshot, rules, approvals, keyring });
    await route.fulfill({ json: publication });
  });
  await page.route('**/v1/policy-publication/proof', async route => {
    expect(route.request().postDataJSON()).toMatchObject({ kind: 'clause', item_id: 'refunds.txt/1#c1' });
    await route.fulfill({ json: { schema_version: '0.1', merkle_root: publication.merkle_root,
      proof: { schema_version: '0.1', kind: 'clause', item_id: 'refunds.txt/1#c1' } } });
  });
  await page.route('**/v1/policy-publication/proof/verify', async route => {
    await route.fulfill({ json: { valid: true, merkle_root: publication.merkle_root } });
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
  await page.getByLabel('POLICY ITEM').selectOption('refunds.txt/1#c1');
  await page.getByRole('button', { name: 'Create inclusion proof' }).click();
  await expect(page.getByRole('status')).toContainText('Verified clause inclusion');
  const proofDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download verified inclusion proof' }).click();
  expect((await proofDownload).suggestedFilename()).toBe('policy-clause-refunds.txt_1_c1-proof.json');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download publication JSON' }).click();
  expect((await download).suggestedFilename()).toBe('policy-publication-abc.json');
});

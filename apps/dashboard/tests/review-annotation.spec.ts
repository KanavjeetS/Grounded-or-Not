import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { test, expect } from '@playwright/test';

test('labels a frozen dataset with keyboard controls and exports core-compatible hashes', async ({ page }) => {
  const datasetText = JSON.stringify({ schema_version: '1.0', claims: [
    { case_id: 'case-1', claim_id: 'c1', claim_text: 'Unused items can be returned within fourteen days.' },
    { case_id: 'case-1', claim_id: 'c2', claim_text: 'Clearance items are final sale. 📦' },
  ] });
  const datasetId = `sha256:${createHash('sha256').update(Buffer.from(datasetText, 'utf8')).digest('hex')}`;
  const claimHash = (text: string) => createHash('sha256').update(Buffer.from(text, 'utf8')).digest('hex');
  await page.goto('/');
  await page.locator('#review-dataset').setInputFiles({
    name: 'frozen-claims.json', mimeType: 'application/json', buffer: Buffer.from(datasetText, 'utf8'),
  });
  await expect(page.getByText('CLAIM 1 OF 2')).toBeVisible();
  await page.getByLabel('REVIEWER ID').fill('sme-a');
  const queue = page.getByLabel('Claim annotation queue');
  await queue.focus();
  await page.keyboard.press('1');
  await page.keyboard.press('ArrowRight');
  await expect(page.getByText('CLAIM 2 OF 2')).toBeVisible();
  await page.keyboard.press('3');
  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download label set (2/2)' }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe('grounded-label-set.json');
  const path = await download.path();
  if (!path) throw new Error('Playwright did not provide the downloaded label set.');
  const labels = JSON.parse(await readFile(path, 'utf8')) as Record<string, unknown>;
  expect(labels).toEqual({
    schema_version: '1.0', dataset_id: datasetId, reviewer_id: 'sme-a',
    labels: [
      { case_id: 'case-1', claim_id: 'c1', claim_sha256: claimHash('Unused items can be returned within fourteen days.'), label: 'SUPPORTED' },
      { case_id: 'case-1', claim_id: 'c2', claim_sha256: claimHash('Clearance items are final sale. 📦'), label: 'CONTRADICTED' },
    ],
  });
});

test('rejects duplicate JSON keys and duplicate claim identities', async ({ page }) => {
  await page.goto('/');
  await page.locator('#review-dataset').setInputFiles({
    name: 'duplicate-keys.json', mimeType: 'application/json', buffer: Buffer.from('{"schema_version":"1.0","schema_version":"1.0","claims":[]}'),
  });
  await expect(page.getByRole('alert')).toContainText('Duplicate JSON object key');
  await page.locator('#review-dataset').setInputFiles({
    name: 'duplicate-claims.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({
      schema_version: '1.0', claims: [
        { case_id: 'case-1', claim_id: 'c1', claim_text: 'First wording.' },
        { case_id: 'case-1', claim_id: 'c1', claim_text: 'Second wording.' },
      ],
    })),
  });
  await expect(page.getByRole('alert')).toContainText('Duplicate claim ID');
});

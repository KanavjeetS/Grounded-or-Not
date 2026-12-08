import { test, expect } from '@playwright/test';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

test('checks the source hash and renders the cited PDF pages locally', async ({ page }) => {
  const bytes = await readFile(fileURLToPath(new URL('./fixtures/policy.pdf', import.meta.url)));
  const hash = createHash('sha256').update(bytes).digest('hex');
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/v1/evidence', route => route.fulfill({ json: {
    snapshot_status: 'draft', truncated: false,
    reference_analysis: { issues: [{ clause: 'c1', section: '9.1', status: 'missing' }] },
    evidence: [...[1, 2].map(number => ({ clause: `c${number}`, document: 'policy.pdf', page: number,
      chars: [0, 12], text: `Page ${number}`, roles: ['primary'], rules: [] })),
      { clause: 'c3', document: 'policy.docx', source_path: [1, 0, 0, 0],
        chars: [0, 12], text: 'DOCX cell', roles: ['primary'], rules: [] }],
  } }));
  await page.route('**/v1/action-analysis', route => route.fulfill({ json: {
    status: 'ALWAYS_ALLOWED', sources: [{ rule_id: 'R1', clause: 'c2', document: 'policy.pdf', page: 2, text: 'Page 2' }],
  } }));
  await page.goto('/');
  await page.locator('#snapshot-file').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ documents: [{ document_id: 'policy.pdf', source_sha256: hash }] })) });
  await page.locator('#rules-file').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from('{}') });
  await page.locator('#action').fill('refund');
  await page.getByRole('button', { name: 'Inspect evidence', exact: true }).click();
  await expect(page.getByText('Reference to section 9.1 is missing in c1.')).toBeVisible();
  await expect(page.getByText('structural path 1/0/0/0', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'View source page' }).nth(1).click();
  const source = page.locator('#source-pdf');
  await source.setInputFiles({ name: 'wrong.pdf', mimeType: 'application/pdf', buffer: Buffer.from('incorrect file') });
  await expect(page.getByText('This PDF does not match the source hash in the snapshot.')).toBeVisible();
  await expect(page.locator('canvas.pdf-page')).toHaveCount(0);
  await source.setInputFiles({ name: 'policy.pdf', mimeType: 'application/pdf', buffer: bytes });
  await expect(page.getByText('Source file hash matches the snapshot.')).toBeVisible();
  await expect(page.getByLabel('Page 2 of policy.pdf')).toBeVisible();
  await expect.poll(() => page.locator('canvas.pdf-page').evaluate(canvas => {
    const element = canvas as HTMLCanvasElement;
    const data = element.getContext('2d')!.getImageData(0, 0, element.width, element.height).data;
    return data.some((value, index) => index % 4 === 3 && value > 0);
  })).toBe(true);
  await page.getByRole('button', { name: 'View source page' }).first().click();
  await expect(page.getByLabel('Page 1 of policy.pdf')).toBeVisible();
  await page.locator('#analysis-action').fill('refund');
  await page.getByRole('button', { name: 'Analyze action', exact: true }).click();
  await expect(page.getByText('R1 · c2 · page 2')).toBeVisible();
  await page.getByRole('button', { name: 'View source page' }).last().click();
  await expect(page.getByLabel('Page 2 of policy.pdf')).toBeVisible();
  await page.locator('#snapshot-file').setInputFiles({ name: 'snapshot.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ documents: [{ document_id: 'policy.pdf' }] })) });
  await expect(page.locator('canvas.pdf-page')).toHaveCount(0);
  await page.getByRole('button', { name: 'Inspect evidence', exact: true }).click();
  await page.getByRole('button', { name: 'View source page' }).first().click();
  await expect(page.getByText('The snapshot does not contain an unambiguous PDF source hash for this document.')).toBeVisible();
  await expect(page.locator('#source-pdf')).toHaveCount(0);
  expect(errors).toEqual([]);
});

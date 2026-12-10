import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';

const snapshotPath = new URL('../../../examples/refunds/refund-snapshot.json', import.meta.url);
const rulesPath = new URL('../../../examples/refunds/rules.json', import.meta.url);
const bindingsPath = new URL('../../../examples/refunds/answer-30-bindings.json', import.meta.url);
const contextPath = new URL('../../../examples/refunds/clearance-context.json', import.meta.url);

test('shows the clearance counterexample and source clause in draft snapshot review', async ({ page }) => {
  await page.goto('/');
  await page.locator('#answer').fill('You can receive a refund within 30 days of delivery.');
  await page.locator('#action').fill('receive_refund');
  await page.locator('#snapshot-file').setInputFiles({
    name: 'refund-snapshot.json', mimeType: 'application/json', buffer: readFileSync(snapshotPath),
  });
  await page.locator('#rules-file').setInputFiles({
    name: 'refund-rules.json', mimeType: 'application/json', buffer: readFileSync(rulesPath),
  });
  await page.getByText('Optional structured claim bindings').click();
  await page.locator('#snapshot-bindings').fill(readFileSync(bindingsPath, 'utf8'));
  await page.locator('#snapshot-context').fill(readFileSync(contextPath, 'utf8'));
  await page.getByRole('button', { name: 'Review snapshot evidence' }).click();

  await expect(page.getByText('NEEDS REVIEW · DRAFT SNAPSHOT')).toBeVisible();
  await expect(page.getByText('Candidate: CONTRADICTED')).toBeVisible();
  await expect(page.getByText(/CANDIDATE POLICY DEPENDENCIES · NOT VERIFIED FOR COVERAGE/)).toBeVisible();
  await expect(page.getByText('Example denied scenario:').locator('..').locator('pre')).toContainText('"item.category": "clearance"');
  await expect(page.locator('blockquote').filter({ hasText: 'Final-sale and clearance items are not refundable.' }).last()).toBeVisible();
});

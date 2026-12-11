import AxeBuilder from '@axe-core/playwright';
import { test, expect } from '@playwright/test';

const wcag22AaTags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

test('initial dashboard view has no automated WCAG 2.2 AA violations', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  const results = await new AxeBuilder({ page }).withTags(wcag22AaTags).analyze();
  for (const violation of results.violations) {
    console.error(`${violation.id}: ${violation.help}`);
    for (const node of violation.nodes) console.error(`  ${node.target.join(', ')}: ${node.failureSummary}`);
  }
  expect(results.violations).toEqual([]);
});

test('claim review queue has no automated WCAG 2.2 AA violations', async ({ page }) => {
  const firstText = 'Unused items can be returned within fourteen days.';
  const dataset = {
    schema_version: '1.0',
    policy: 'Unused items may be returned within fourteen days.',
    split: 'held_out',
    claims: [{
      case_id: 'case-a',
      claim_id: 'claim-a',
      claim_text: firstText,
      answer: firstText,
      answer_span: [0, [...firstText].length],
    }],
  };
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await page.locator('#review-dataset').setInputFiles({
    name: 'frozen-claims.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(dataset), 'utf8'),
  });
  await expect(page.getByRole('region', { name: 'Claim annotation queue' })).toBeVisible();
  const results = await new AxeBuilder({ page }).withTags(wcag22AaTags).analyze();
  for (const violation of results.violations) {
    console.error(`${violation.id}: ${violation.help}`);
    for (const node of violation.nodes) console.error(`  ${node.target.join(', ')}: ${node.failureSummary}`);
  }
  expect(results.violations).toEqual([]);
});

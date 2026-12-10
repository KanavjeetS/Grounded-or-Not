import { expect, test } from '@playwright/test';

test('compares an extracted closed duration range and reports the first violating day', async ({ page }) => {
  await page.goto('/');
  await page.locator('#duration-claim').fill(JSON.stringify({
    variable: 'days_since_delivery', range: [5, 30], unit: 'calendar_day', comparator: null, anchor: 'delivery',
  }));
  await page.getByRole('button', { name: 'Compare durations' }).click();
  await expect(page.getByRole('heading', { name: 'counterexample' })).toBeVisible();
  await expect(page.getByText('Counterexample: 15 calendar day from delivery.')).toBeVisible();
});

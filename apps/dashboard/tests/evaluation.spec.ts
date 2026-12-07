import { test, expect } from '@playwright/test';

test('shows material label coverage, domain metrics and gate failure reason', async ({ page }) => {
  const metrics = { evaluated_answers: 2, answer_accuracy: 0.5, abstention_rate: 0.5, automatic_coverage: 0.5,
    explicit_material_labels: 1, material_label_coverage: 0.5, material_violation_answers: 1,
    unsafe_passes: 0, unsafe_pass_rate: 0, unsafe_pass_upper_95: 0.95 };
  await page.route('**/v1/eval', route => route.fulfill({ json: { suite: 'sample', statistical_scope: 'sample', metrics,
    domains: { refunds: metrics }, cases: [], gates: [{ gate: 'min_material_violation_answers', threshold: 300, measured: 1,
      passed: false, reason: 'Every evaluated answer needs an explicit material-violation label.' }] } }));
  await page.goto('/');
  await page.locator('#suite-file').setInputFiles({ name: 'suite.yaml', mimeType: 'text/yaml', buffer: Buffer.from('name: sample') });
  await page.getByRole('button', { name: 'Run evaluation', exact: true }).click();
  await expect(page.getByText('Explicit material-violation labels: 1 / 2.', { exact: false })).toBeVisible();
  await expect(page.getByText('Every evaluated answer needs an explicit material-violation label.', { exact: false })).toBeVisible();
  await expect(page.getByText('1 / 300', { exact: false })).toBeVisible();
  await page.getByText('Results by domain').click();
  await expect(page.getByText('refunds: 2 answers', { exact: false })).toBeVisible();
});

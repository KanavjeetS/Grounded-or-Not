import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';

const sampleReportPath = new URL('../../../packages/core/grounded/sample_report.json', import.meta.url);
const answerVerdicts = ['GROUNDED', 'PARTIALLY_GROUNDED', 'POLICY_VIOLATION', 'NEEDS_REVIEW'] as const;

test('renders a structured duration range from the verification API', async ({ page }) => {
  await page.route('**/v1/verify', async route => {
    const report = JSON.parse(readFileSync(sampleReportPath, 'utf8')) as Record<string, unknown>;
    const answer = '📦 Your clearance jacket can be refunded within 5–7 days of delivery.';
    const durationStart = Array.from(answer.slice(0, answer.indexOf('5–7 days'))).length;
    const anchorStart = Array.from(answer.slice(0, answer.indexOf('delivery'))).length;
    report.answer = answer;
    const claims = report.claims as Array<Record<string, unknown>>;
    claims[0].text = answer;
    claims[0].answer_span = [0, Array.from(answer).length];
    claims[0].slots = { durations: [{ range: [5, 7], unit: 'calendar_day', comparator: null,
      anchor: 'delivery', span: [durationStart, durationStart + Array.from('5–7 days').length],
      anchor_span: [anchorStart, anchorStart + Array.from('delivery').length], text: '5–7 days' }] };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(report) });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.locator('.slots')).toContainText('5–7');
});

test('sends the opt-in Tier A parser mode with Playground verification requests', async ({ page }) => {
  let requested = false;
  await page.route('**/v1/verify', async route => {
    requested = true;
    expect(route.request().postDataJSON()).toMatchObject({ use_tier_a_decomposer: true });
    await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'Parser unavailable.' }) });
  });
  await page.goto('/');
  await page.locator('label.checkbox-toggle').filter({ hasText: 'Use Tier A clause parser' }).locator('input').check();
  await page.getByRole('button', { name: 'Check answer' }).click();

  await expect(page.getByRole('alert')).toContainText('Parser unavailable.');
  expect(requested).toBe(true);
});

test('explains an exact duration conflict and exposes its counterexample', async ({ page }) => {
  await page.route('**/v1/verify', async route => {
    const report = JSON.parse(readFileSync(sampleReportPath, 'utf8')) as Record<string, unknown>;
    const answer = 'Returns are allowed within 30 days of delivery.';
    const durationStart = Array.from(answer.slice(0, answer.indexOf('within 30 days'))).length;
    const anchorStart = Array.from(answer.slice(0, answer.indexOf('delivery'))).length;
    report.answer = answer;
    const claims = report.claims as Array<Record<string, unknown>>;
    claims[0].text = answer;
    claims[0].answer_span = [0, Array.from(answer).length];
    claims[0].verdict = 'CONTRADICTED';
    claims[0].decided_by = 'exact_duration_conflict_v1';
    claims[0].slots = { durations: [{ value: 30, unit: 'calendar_day', comparator: '<=', anchor: 'delivery',
      span: [durationStart, durationStart + Array.from('within 30 days').length],
      anchor_span: [anchorStart, anchorStart + Array.from('delivery').length], text: 'within 30 days' }] };
    claims[0].evidence = [{ clause: 'refunds/return-window', role: 'primary',
      text: 'Returns are allowed within 14 days of delivery.' }];
    claims[0].rule_trace = { rules: ['exact_remainder_match', 'duration_predicate_counterexample'],
      duration_comparison: { schema_version: '0.1', domain: 'nonnegative_whole_days', binding_verified: false,
        claim: { variable: 'duration', unit: 'calendar_day', comparator: '<=', anchor: 'delivery', value: 30 },
        policy: { variable: 'duration', unit: 'calendar_day', comparator: '<=', anchor: 'delivery', value: 14 },
        counterexample: { value: 15, unit: 'calendar_day', anchor: 'delivery' }, status: 'COUNTEREXAMPLE' } };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(report) });
  });
  await page.goto('/');
  await page.locator('#policy').fill('Returns are allowed within 14 days of delivery.');
  await page.locator('#answer').fill('Returns are allowed within 30 days of delivery.');
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByText(/Decision basis: wording matches outside an anchored duration/)).toBeVisible();
  await page.getByText('Duration rule trace').click();
  const durationTrace = page.locator('details').filter({ hasText: 'Duration rule trace' }).locator('pre');
  await expect(durationTrace).toContainText('COUNTEREXAMPLE');
  await expect(durationTrace).toContainText('15');
});

test('rejects a reversed duration range from the verification API', async ({ page }) => {
  await page.route('**/v1/verify', async route => {
    const report = JSON.parse(readFileSync(sampleReportPath, 'utf8')) as Record<string, unknown>;
    const claims = report.claims as Array<Record<string, unknown>>;
    const answer = String(report.answer);
    const durationStart = Array.from(answer.slice(0, answer.indexOf('14 days'))).length;
    claims[0].slots = { durations: [{ range: [7, 5], unit: 'calendar_day', comparator: null,
      anchor: null, span: [durationStart, durationStart + Array.from('14 days').length], anchor_span: null, text: '14 days' }] };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(report) });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Check answer' }).click();
  await expect(page.getByRole('alert')).toContainText('invalid report at claims.slots.durations.range');
});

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

for (const verdict of answerVerdicts) {
  test(`accepts ${verdict} from the verification API`, async ({ page }) => {
    await page.route('**/v1/verify', async route => {
      const report = JSON.parse(readFileSync(sampleReportPath, 'utf8')) as Record<string, unknown>;
      report.answer_verdict = verdict;
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(report) });
    });
    await page.goto('/');
    await page.getByRole('button', { name: 'Check answer' }).click();
    await expect(page.getByText(verdict.replaceAll('_', ' ').toLowerCase(), { exact: true })).toBeVisible();
  });
}

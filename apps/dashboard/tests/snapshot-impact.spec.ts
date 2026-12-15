import { expect, test } from '@playwright/test';

const before = { snapshot_id: 'snapshot-before', clauses: [] };
const after = { snapshot_id: 'snapshot-after', clauses: [] };
const review = { snapshot_id: before.snapshot_id, dependencies: {
  method: 'candidate_evidence_closure', coverage_verified: false, claims: [],
} };

test('submits archived candidate dependencies and labels drift results as incomplete', async ({ page }) => {
  await page.route('**/v1/snapshot-diff', async route => {
    expect(route.request().postDataJSON()).toMatchObject({ impact_reviews: [review] });
    await route.fulfill({ json: {
      documents: [], clauses: { added: [], removed: [], retained: [] }, impact_computed: true,
      impact_analysis: { method: 'candidate_dependency_intersection', review_count: 1,
        potentially_impacted_claims: 1, coverage_verified: false,
        results: [{ review_index: 0, claim_id: 'c1', status: 'candidate_dependency_match',
          changed_clauses: ['refunds.txt#c1'], changed_rules: [], changed_rules_for_action: [] }] },
    } });
  });
  await page.goto('/');
  await page.locator('#diff-before').setInputFiles({ name: 'before.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(before)) });
  await page.locator('#diff-after').setInputFiles({ name: 'after.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(after)) });
  await page.locator('#diff-impact-reviews').setInputFiles({ name: 'reviews.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify([review])) });
  await page.getByRole('button', { name: 'Compare snapshots' }).click();

  await expect(page.getByText(/CANDIDATE DRIFT IMPACT · NOT A COMPLETE SAFETY CHECK/)).toBeVisible();
  await expect(page.getByText(/No match does not establish that a review is unaffected/)).toBeVisible();
});

test('rejects malformed or duplicate claim dependencies before submission', async ({ page }) => {
  await page.goto('/');
  const invalid = { ...review, dependencies: { ...review.dependencies, claims: [
    { claim_id: 'c1', clauses: [], rules: [] }, { claim_id: 'c1', clauses: [], rules: [] },
  ] } };
  await page.locator('#diff-impact-reviews').setInputFiles({ name: 'reviews.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify([invalid])) });
  await expect(page.getByRole('alert')).toContainText('duplicate claim IDs');
});

test('requires explicit confirmation and applies a bounded tenant retention request', async ({ page }) => {
  await page.route('**/v1/impact-reviews?*', async route => {
    const request = route.request();
    expect(request.method()).toBe('DELETE');
    const url = new URL(request.url());
    expect(url.searchParams.get('limit')).toBe('10000');
    const cutoff = url.searchParams.get('before');
    expect(cutoff).toBeTruthy();
    await route.fulfill({ json: { schema_version: '0.1', cutoff, deleted: 1, audit_recorded: true } });
  });
  await page.goto('/');
  await page.locator('#impact-retention-before').fill('2000-01-01T00:00');
  const button = page.getByRole('button', { name: 'Delete old candidate records' });
  await expect(button).toBeDisabled();
  await page.locator('#impact-retention-confirm').fill('DELETE');
  await expect(button).toBeEnabled();
  await button.click();

  const retentionStatus = page.locator('form.evidence').getByRole('status');
  await expect(retentionStatus).toContainText('Removed 1 records');
  await expect(retentionStatus).toContainText('audit was recorded');
});

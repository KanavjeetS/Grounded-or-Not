import { expect, test } from '@playwright/test';

test('shows the clearance counterexample and source clause in draft snapshot review', async ({ page }) => {
  await page.route('**/v1/snapshot-review', async route => {
    expect(route.request().postDataJSON()).toMatchObject({
      answer: 'You can receive a refund within 30 days of delivery.',
      action: 'receive_refund',
      customer_context: { 'item.category': 'clearance', days_since_delivery: 3 },
    });
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        schema_version: '0.1',
        snapshot_id: 'sha256:demo',
        answer_verdict: 'NEEDS_REVIEW',
        claims: [{
          claim_id: 'c1',
          text: 'You can receive a refund within 30 days of delivery.',
          verdict: 'ABSTAIN',
          retrieval_status: 'complete',
          retrieval: { method: 'exhaustive', candidate_count: 2, candidate_truncated: false },
          evidence: [{
            clause: 'refunds.txt/2#clearance',
            document: 'refunds.txt',
            chars: [107, 157],
            text: 'Final-sale and clearance items are not refundable.',
            roles: ['exception', 'primary'],
          }],
          structured_analysis: { diagnostic: {
            diagnostic_verdict: 'CONTRADICTED',
            conditioned_analysis: { denied_example: { facts: {
              days_since_delivery: 3,
              'item.category': 'clearance',
              'item.condition': 'unused',
              'item.packaging': 'original',
            } } },
          } },
        }],
      }),
    });
  });

  await page.goto('/');
  await page.locator('#answer').fill('You can receive a refund within 30 days of delivery.');
  await page.locator('#action').fill('receive_refund');
  await page.locator('#snapshot-file').setInputFiles({
    name: 'refund-snapshot.json', mimeType: 'application/json', buffer: Buffer.from('{}'),
  });
  await page.locator('#rules-file').setInputFiles({
    name: 'refund-rules.json', mimeType: 'application/json', buffer: Buffer.from('{}'),
  });
  await page.getByText('Optional structured claim bindings').click();
  await page.locator('#snapshot-bindings').fill(JSON.stringify([{
    claim_id: 'c1',
    text: 'You can receive a refund within 30 days of delivery.',
    claim: { subject: 'customer', action: 'receive_refund', object: 'item', conditions: [] },
    registry: { conditions: [], exception_ids: [] },
  }]));
  await page.locator('#snapshot-context').fill(JSON.stringify({ 'item.category': 'clearance', days_since_delivery: 3 }));
  await page.getByRole('button', { name: 'Review snapshot evidence' }).click();

  await expect(page.getByText('NEEDS REVIEW · DRAFT SNAPSHOT')).toBeVisible();
  await expect(page.getByText('Candidate: CONTRADICTED')).toBeVisible();
  await expect(page.getByText('"item.category": "clearance"', { exact: false })).toBeVisible();
  await expect(page.locator('blockquote').filter({ hasText: 'Final-sale and clearance items are not refundable.' }).last()).toBeVisible();
});

import { test, expect } from '@playwright/test';

test('shows material label coverage, domain metrics and gate failure reason', async ({ page }) => {
  const metrics = { evaluated_answers: 2, answer_accuracy: 0.5, abstention_rate: 0.5, automatic_coverage: 0.5,
    explicit_material_labels: 1, material_label_coverage: 0.5, material_violation_answers: 1,
    unsafe_passes: 0, unsafe_pass_rate: 0, unsafe_pass_upper_95: 0.95 };
  const claimMetrics = { annotated_cases: 2, claim_annotation_coverage: 1, expected_claims: 3, reported_claims: 3,
    matched_claim_spans: 3, missing_claims: 0, extra_claims: 0, claim_span_precision: 1, claim_span_recall: 1,
    claim_label_accuracy: 0.67, explicit_material_claim_labels: 3, material_claim_label_coverage: 1,
    material_claims: 1, material_claim_precision: 1, material_claim_recall: 1,
    per_label: {
      SUPPORTED: { true_positive: 0, false_positive: 0, false_negative: 0, precision: null, recall: null, recall_ci_95: null, f1: null },
      CONDITION_OMITTED: { true_positive: 0, false_positive: 1, false_negative: 1, precision: 0, recall: 0, recall_ci_95: [0, 0.8], f1: 0 },
      CONTRADICTED: { true_positive: 1, false_positive: 0, false_negative: 0, precision: 1, recall: 1, recall_ci_95: [0.2, 1], f1: 1 },
      UNSUPPORTED: { true_positive: 0, false_positive: 0, false_negative: 0, precision: null, recall: null, recall_ci_95: null, f1: null },
      OFF_TOPIC: { true_positive: 0, false_positive: 0, false_negative: 0, precision: null, recall: null, recall_ci_95: null, f1: null },
      NOT_CHECKWORTHY: { true_positive: 0, false_positive: 0, false_negative: 0, precision: null, recall: null, recall_ci_95: null, f1: null },
      ABSTAIN: { true_positive: 0, false_positive: 0, false_negative: 0, precision: null, recall: null, recall_ci_95: null, f1: null },
    },
    material_claim_recall_ci_95: [0.2, 1] };
  await page.route('**/v1/eval', route => route.fulfill({ json: { suite: 'sample', suite_sha256: 'a'.repeat(64), verifier_pipeline: '0.26.0-test',
    label_provenance: { dataset_id: `sha256:${'b'.repeat(64)}`, split: 'held_out', adjudication_artifact_sha256: `sha256:${'c'.repeat(64)}`, reviewed_claims: 3, answer_labels_included: false },
    statistical_scope: 'sample', material_label_method: 'explicit label or POLICY_VIOLATION fallback',
    confusion: { GROUNDED: { GROUNDED: 0, PARTIALLY_GROUNDED: 0, POLICY_VIOLATION: 0, NEEDS_REVIEW: 0 },
      PARTIALLY_GROUNDED: { GROUNDED: 0, PARTIALLY_GROUNDED: 0, POLICY_VIOLATION: 0, NEEDS_REVIEW: 0 },
      POLICY_VIOLATION: { GROUNDED: 0, PARTIALLY_GROUNDED: 0, POLICY_VIOLATION: 0, NEEDS_REVIEW: 0 },
      NEEDS_REVIEW: { GROUNDED: 0, PARTIALLY_GROUNDED: 0, POLICY_VIOLATION: 0, NEEDS_REVIEW: 0 } }, metrics,
    domains: { refunds: metrics }, claim_metrics: claimMetrics, claim_metrics_by_domain: { refunds: claimMetrics },
    cases: [{ id: 'case-claim', status: 'passed', evaluation_scope: 'claims_only', actual_answer: 'NEEDS_REVIEW', reasons: [] }], gates: [{ gate: 'min_material_violation_answers', threshold: 300, measured: 1,
      passed: false, reason: 'Every evaluated answer needs an explicit material-violation label.' }] } }));
  await page.goto('/');
  await page.locator('#suite-file').setInputFiles({ name: 'suite.yaml', mimeType: 'text/yaml', buffer: Buffer.from('name: sample') });
  await page.getByRole('button', { name: 'Run evaluation', exact: true }).click();
  await expect(page.getByText('Explicit material-violation labels: 1 / 2.', { exact: false })).toBeVisible();
  await expect(page.getByText('Verifier 0.26.0-test', { exact: false })).toBeVisible();
  await expect(page.getByText('Reviewed data · 3 claims', { exact: false })).toBeVisible();
  await expect(page.getByText('held out split', { exact: false })).toBeVisible();
  await expect(page.getByText('Claims only', { exact: true })).toBeVisible();
  await expect(page.getByText('Every evaluated answer needs an explicit material-violation label.', { exact: false })).toBeVisible();
  await expect(page.getByText('1 / 300', { exact: false })).toBeVisible();
  await expect(page.getByText(/Contradicted recall 100.0%/)).toBeVisible();
  await expect(page.getByText(/material-claim precision 100.0%/)).toBeVisible();
  await expect(page.getByText(/95% Wilson CI \[20.0%, 100.0%\]/)).toBeVisible();
  await page.getByText('Results by domain').click();
  await expect(page.getByText('refunds: 2 answers', { exact: false })).toBeVisible();
  await expect(page.getByText(/claim span P\/R 100.0%\/100.0% · contradicted recall 100.0%/)).toBeVisible();
});

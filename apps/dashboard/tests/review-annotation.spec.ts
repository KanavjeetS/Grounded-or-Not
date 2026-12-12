import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { test, expect } from '@playwright/test';

test('labels a frozen dataset with keyboard controls and exports core-compatible hashes', async ({ page }) => {
  const firstText = 'Unused items can be returned within fourteen days.';
  const secondText = 'Clearance items are final sale. 📦';
  const datasetText = JSON.stringify({ schema_version: '1.0', policy: '§2.1 Unused items may be returned within fourteen days. §4.3 Clearance items are final sale.', split: 'held_out', claims: [
    { case_id: 'case-1', claim_id: 'c1', claim_text: firstText, answer: `📦 ${firstText}`, answer_span: [2, 2 + [...firstText].length] },
    { case_id: 'case-2', claim_id: 'c2', claim_text: secondText, answer: secondText, answer_span: [0, [...secondText].length] },
  ] });
  const datasetId = `sha256:${createHash('sha256').update(Buffer.from(datasetText, 'utf8')).digest('hex')}`;
  const claimHash = (text: string) => createHash('sha256').update(Buffer.from(text, 'utf8')).digest('hex');
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await page.locator('#review-dataset').setInputFiles({
    name: 'frozen-claims.json', mimeType: 'application/json', buffer: Buffer.from(datasetText, 'utf8'),
  });
  await expect(page.getByText('CLAIM 1 OF 2', { exact: true })).toBeVisible();
  const annotationRegion = page.getByRole('region', { name: 'Claim annotation queue' });
  const announcement = annotationRegion.getByRole('status');
  await expect(announcement).toHaveAttribute('aria-live', 'polite');
  await expect(announcement).toContainText('Claim 1 of 2.');
  await expect(page.getByText('FROZEN POLICY TEXT', { exact: true })).toBeVisible();
  await expect(page.getByText('Evaluation split · held out', { exact: false })).toBeVisible();
  await expect(page.locator('.annotation-answer mark')).toHaveText(firstText);
  await page.getByText('Label definitions').click();
  await expect(page.getByText('Do not infer contradiction from silence.', { exact: false })).toBeVisible();
  const queue = page.getByLabel('Claim annotation queue');
  await queue.focus();
  const firstLabel = page.getByRole('button', { name: /1 SUPPORTED/ });
  await page.keyboard.press('1');
  await expect(firstLabel).toHaveAttribute('aria-pressed', 'false');
  await page.getByLabel('REVIEWER ID').fill('sme-a');
  await page.getByLabel('RATIONALE (OPTIONAL)').fill('The answer matches the unused-item clause.');
  await page.getByLabel('POLICY CLAUSE CITATIONS (OPTIONAL · ONE PER LINE)').fill('§999');
  await queue.focus();
  await page.keyboard.press('1');
  await expect(page.getByRole('alert')).toContainText('must appear verbatim');
  await page.getByLabel('POLICY CLAUSE CITATIONS (OPTIONAL · ONE PER LINE)').fill('§2.1');
  await firstLabel.focus();
  await page.keyboard.press('1');
  await expect(page.getByLabel('REVIEWER ID')).toHaveAttribute('readonly', '');
  await page.keyboard.press('ArrowRight');
  await expect(page.getByText('CLAIM 2 OF 2', { exact: true })).toBeVisible();
  await expect(announcement).toContainText('Claim 2 of 2.');
  await page.getByLabel('RATIONALE (OPTIONAL)').fill('The final-sale clause overrides the general return window.');
  await page.getByLabel('POLICY CLAUSE CITATIONS (OPTIONAL · ONE PER LINE)').fill('§4.3');
  await queue.focus();
  await page.keyboard.press('3');
  const answerQueue = page.getByLabel('Answer annotation queue');
  await expect(page.getByText('WHOLE ANSWER 1 OF 2', { exact: true })).toBeVisible();
  await answerQueue.focus();
  await page.keyboard.press('1');
  await page.keyboard.press('5');
  await page.getByRole('button', { name: 'Save direct answer labels' }).click();
  await page.getByRole('button', { name: 'Next answer' }).click();
  await expect(page.getByText('WHOLE ANSWER 2 OF 2', { exact: true })).toBeVisible();
  await answerQueue.focus();
  await page.keyboard.press('3');
  await page.keyboard.press('6');
  await page.getByRole('button', { name: 'Save direct answer labels' }).click();
  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download labels · claims 2/2 · answers 2/2' }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe('grounded-label-set.json');
  const path = await download.path();
  if (!path) throw new Error('Playwright did not provide the downloaded label set.');
  const labels = JSON.parse(await readFile(path, 'utf8')) as {
    schema_version: '1.1'; dataset_id: string; reviewer_id: string;
    labels: { case_id: string; claim_id: string; claim_sha256: string; label: string }[];
    answer_labels: { case_id: string; answer_sha256: string; label: string; material_violation: boolean }[];
  };
  expect(labels).toEqual({
    schema_version: '1.1', dataset_id: datasetId, reviewer_id: 'sme-a',
    labels: [
      { case_id: 'case-1', claim_id: 'c1', claim_sha256: claimHash('Unused items can be returned within fourteen days.'), label: 'SUPPORTED',
        rationale: 'The answer matches the unused-item clause.', policy_citations: ['§2.1'] },
      { case_id: 'case-2', claim_id: 'c2', claim_sha256: claimHash('Clearance items are final sale. 📦'), label: 'CONTRADICTED',
        rationale: 'The final-sale clause overrides the general return window.', policy_citations: ['§4.3'] },
    ],
    answer_labels: [
      { case_id: 'case-1', answer_sha256: claimHash(`📦 ${firstText}`), label: 'GROUNDED', material_violation: true },
      { case_id: 'case-2', answer_sha256: claimHash(secondText), label: 'POLICY_VIOLATION', material_violation: false },
    ],
  });
  const agreement = await page.request.post('http://127.0.0.1:18091/v1/review-agreement', {
    headers: { authorization: `Bearer ${'x'.repeat(40)}` },
    data: { left: labels, right: { ...labels, reviewer_id: 'sme-b', labels: labels.labels.map(item => ({ ...item, label: 'SUPPORTED' })) } },
  });
  expect(agreement.status()).toBe(200);
  const agreementResult = await agreement.json() as { paired_claims: number; coverage_complete: boolean; disagreements: unknown[] };
  expect(agreementResult.paired_claims).toBe(2);
  expect(agreementResult.coverage_complete).toBe(true);
  expect(agreementResult.disagreements).toEqual([
    { case_id: 'case-2', claim_id: 'c2', claim_sha256: claimHash('Clearance items are final sale. 📦'), left: 'CONTRADICTED', right: 'SUPPORTED',
      left_rationale: 'The final-sale clause overrides the general return window.', left_policy_citations: ['§4.3'],
      right_rationale: 'The final-sale clause overrides the general return window.', right_policy_citations: ['§4.3'] },
  ]);
});

test('rejects duplicate JSON keys and duplicate claim identities', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' });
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
  await page.locator('#review-dataset').setInputFiles({
    name: 'duplicate-spans.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({
      schema_version: '1.0', policy: 'Frozen.', claims: [
        { case_id: 'case-1', claim_id: 'c1', claim_text: 'First.', answer: 'First.', answer_span: [0, 6] },
        { case_id: 'case-1', claim_id: 'c2', claim_text: 'First.', answer: 'First.', answer_span: [0, 6] },
      ],
    })),
  });
  await expect(page.getByRole('alert')).toContainText('Duplicate answer span');
});

test('saves partial progress and resumes only against the same reviewer and dataset', async ({ page }) => {
  const datasetText = JSON.stringify({ schema_version: '1.0', claims: [
    { case_id: 'case-2', claim_id: 'c1', claim_text: 'The item must be unused.' },
    { case_id: 'case-2', claim_id: 'c2', claim_text: 'Clearance is final sale.' },
  ] });
  const datasetId = `sha256:${createHash('sha256').update(Buffer.from(datasetText, 'utf8')).digest('hex')}`;
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  const uploadDataset = () => page.locator('#review-dataset').setInputFiles({
    name: 'frozen-progress.json', mimeType: 'application/json', buffer: Buffer.from(datasetText, 'utf8'),
  });
  await uploadDataset();
  await page.getByLabel('REVIEWER ID').fill('sme-b');
  await page.getByLabel('RATIONALE (OPTIONAL)').fill('The unused condition controls this case.');
  await page.getByLabel('POLICY CLAUSE CITATIONS (OPTIONAL · ONE PER LINE)').fill('§2.1');
  await page.getByLabel('Claim annotation queue').focus();
  await page.keyboard.press('2');
  const progressDownloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download progress · claims 1 · answers 0' }).click();
  const progressDownload = await progressDownloadPromise;
  expect(progressDownload.suggestedFilename()).toBe('grounded-label-progress.json');
  const progressPath = await progressDownload.path();
  if (!progressPath) throw new Error('Playwright did not provide the progress file.');
  const progressBytes = await readFile(progressPath);
  const progress = JSON.parse(progressBytes.toString('utf8')) as { dataset_id: string; labels: unknown[] };
  expect(progress.dataset_id).toBe(datasetId);
  expect(progress.labels).toHaveLength(1);

  await page.getByRole('button', { name: 'Reset review' }).click();
  const changedDatasetText = datasetText.replace('The item must be unused.', 'The item must be unworn.');
  await page.locator('#review-dataset').setInputFiles({
    name: 'changed-dataset.json', mimeType: 'application/json', buffer: Buffer.from(changedDatasetText, 'utf8'),
  });
  await page.getByLabel('REVIEWER ID').fill('sme-b');
  await page.locator('#resume-label-set').setInputFiles({ name: 'progress.json', mimeType: 'application/json', buffer: progressBytes });
  await expect(page.getByRole('alert')).toContainText('different frozen dataset');

  await page.getByRole('button', { name: 'Reset review' }).click();
  await uploadDataset();
  await expect(page.getByText('CLAIM 1 OF 2', { exact: true })).toBeVisible();
  await page.getByLabel('REVIEWER ID').fill('sme-other');
  await page.locator('#resume-label-set').setInputFiles({ name: 'progress.json', mimeType: 'application/json', buffer: progressBytes });
  await expect(page.getByRole('alert')).toContainText('different reviewer ID');
  await page.getByLabel('REVIEWER ID').fill('sme-b');
  const alteredProgress = JSON.parse(progressBytes.toString('utf8')) as { labels: { claim_sha256: string }[] };
  alteredProgress.labels[0].claim_sha256 = 'f'.repeat(64);
  await page.locator('#resume-label-set').setInputFiles({
    name: 'altered-progress.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(alteredProgress)),
  });
  await expect(page.getByRole('alert')).toContainText('Claim text changed');
  await page.locator('#resume-label-set').setInputFiles({
    name: 'grounded-label-progress.json', mimeType: 'application/json', buffer: progressBytes,
  });
  await expect(page.getByText('Restored 1 claim labels and 0 answer labels for sme-b.')).toBeVisible();
  await expect(page.getByLabel('REVIEWER ID')).toHaveValue('sme-b');
  await expect(page.getByText('CLAIM 2 OF 2', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Download claim labels (1/2)' })).toBeDisabled();
  await page.getByRole('button', { name: 'Previous claim' }).click();
  await expect(page.getByRole('button', { name: /2 CONDITION_OMITTED/ })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByLabel('RATIONALE (OPTIONAL)')).toHaveValue('The unused condition controls this case.');
  await expect(page.getByLabel('POLICY CLAUSE CITATIONS (OPTIONAL · ONE PER LINE)')).toHaveValue('§2.1');
  await page.getByRole('button', { name: 'Next claim' }).click();

  await page.getByLabel('Claim annotation queue').focus();
  await page.keyboard.press('3');
  const finalDownloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download claim labels (2/2)' }).click();
  const finalDownload = await finalDownloadPromise;
  const finalPath = await finalDownload.path();
  if (!finalPath) throw new Error('Playwright did not provide the completed label set.');
  const labelSet = JSON.parse(await readFile(finalPath, 'utf8')) as { dataset_id: string; labels: { label: string }[] };
  expect(labelSet.dataset_id).toBe(datasetId);
  expect(labelSet.labels.map(item => item.label)).toEqual(['CONDITION_OMITTED', 'CONTRADICTED']);
});

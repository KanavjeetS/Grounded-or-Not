import React, { useRef, useState } from 'react';
import Ajv2020 from 'ajv/dist/2020.js';
import { parseJsonStrict } from './contracts/json';
import reviewDatasetSchema from '../../../schemas/review-dataset.schema.json';
import type { GroundedReviewDataset } from './contracts/review-dataset.generated';

const LABELS = ['SUPPORTED', 'CONDITION_OMITTED', 'CONTRADICTED', 'UNSUPPORTED', 'OFF_TOPIC', 'NOT_CHECKWORTHY', 'ABSTAIN'] as const;
const ANSWER_LABELS = ['GROUNDED', 'PARTIALLY_GROUNDED', 'POLICY_VIOLATION', 'NEEDS_REVIEW'] as const;
type Label = typeof LABELS[number];
type AnswerLabel = typeof ANSWER_LABELS[number];
type Claim = GroundedReviewDataset['claims'][number];
type AnswerCase = { case_id: string; answer: string; question?: string; domain?: string };
type Dataset = { dataset_id: string; claims: Claim[]; cases: AnswerCase[]; evaluationReady: boolean; policy?: string; split?: 'fitting' | 'calibration' | 'held_out' };
type SavedLabel = { case_id: string; claim_id: string; claim_sha256: string; label: Label; rationale?: string; policy_citations?: string[] };
type SavedAnswerLabel = { case_id: string; answer_sha256: string; label: AnswerLabel; material_violation: boolean; rationale?: string };
type LabelSet = { schema_version: '1.0' | '1.1'; dataset_id: string; reviewer_id: string; labels: SavedLabel[]; answer_labels?: SavedAnswerLabel[] };
type ReviewerNotes = { rationale: string; policy_citations: string };

const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$/;
const validateReviewDataset = new Ajv2020({ allErrors: true, strict: false }).compile<GroundedReviewDataset>(reviewDatasetSchema);
const sha256 = async (bytes: BufferSource): Promise<string> => {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
};
const claimKey = (claim: Pick<Claim, 'case_id' | 'claim_id'>) => JSON.stringify([claim.case_id, claim.claim_id]);

function parseDataset(value: unknown): Claim[] {
  if (!validateReviewDataset(value)) {
    const first = validateReviewDataset.errors?.[0];
    throw new Error(first ? `Invalid dataset: ${first.instancePath || '/'} ${first.message ?? 'is invalid'}.` : 'Dataset does not match the frozen review contract.');
  }
  const dataset = value;
  const seen = new Set<string>();
  const seenSpans = new Set<string>();
  return dataset.claims.map((claim, index) => {
    if (claim.answer !== undefined && claim.answer_span
      && (claim.answer_span[0] >= claim.answer_span[1] || claim.answer_span[1] > [...claim.answer].length
        || [...claim.answer].slice(claim.answer_span[0], claim.answer_span[1]).join('') !== claim.claim_text)) {
      throw new Error(`Claim ${index + 1} text must exactly match its half-open answer_span.`);
    }
    if (claim.answer && claim.answer_span) {
      const spanKey = JSON.stringify([claim.case_id, ...claim.answer_span]);
      if (seenSpans.has(spanKey)) throw new Error(`Duplicate answer span for case ${claim.case_id}.`);
      seenSpans.add(spanKey);
    }
    const key = claimKey(claim);
    if (seen.has(key)) throw new Error(`Duplicate claim ID: ${claim.case_id} / ${claim.claim_id}.`);
    seen.add(key);
    return claim;
  });
}

function groupAnswerCases(claims: Claim[]): AnswerCase[] {
  const grouped = new Map<string, AnswerCase>();
  for (const claim of claims) {
    if (claim.answer === undefined) continue;
    const current: AnswerCase = { case_id: claim.case_id, answer: claim.answer,
      ...(claim.question ? { question: claim.question } : {}), ...(claim.domain ? { domain: claim.domain } : {}) };
    const previous = grouped.get(claim.case_id);
    if (previous && (previous.answer !== current.answer || previous.question !== current.question || previous.domain !== current.domain)) {
      throw new Error(`Claims in case ${claim.case_id} disagree on frozen answer, question, or domain.`);
    }
    grouped.set(claim.case_id, current);
  }
  return [...grouped.values()];
}

function parseLabelSet(value: unknown): LabelSet {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Progress file must be a label-set object.');
  const data = value as Record<string, unknown>;
  const allowedKeys = data.schema_version === '1.1'
    ? 'answer_labels,dataset_id,labels,reviewer_id,schema_version' : 'dataset_id,labels,reviewer_id,schema_version';
  if (Object.keys(data).sort().join(',') !== allowedKeys
    || (data.schema_version !== '1.0' && data.schema_version !== '1.1') || typeof data.dataset_id !== 'string'
    || !/^sha256:[0-9a-f]{64}$/.test(data.dataset_id)
    || typeof data.reviewer_id !== 'string' || !data.reviewer_id.trim() || data.reviewer_id.length > 100
    || !Array.isArray(data.labels) || data.labels.length < 1 || data.labels.length > 100_000) {
    throw new Error('Progress file must contain a valid dataset ID, reviewer ID, and at least one label.');
  }
  const seen = new Set<string>();
  const labels = data.labels.map((value, index): SavedLabel => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Progress label ${index + 1} must be an object.`);
    const row = value as Record<string, unknown>;
    const required = ['case_id', 'claim_id', 'claim_sha256', 'label'];
    const optional = ['rationale', 'policy_citations'];
    if (required.some(key => !(key in row)) || Object.keys(row).some(key => ![...required, ...optional].includes(key))
      || typeof row.case_id !== 'string' || !ID_PATTERN.test(row.case_id)
      || typeof row.claim_id !== 'string' || !ID_PATTERN.test(row.claim_id)
      || typeof row.claim_sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(row.claim_sha256)
      || typeof row.label !== 'string' || !LABELS.includes(row.label as Label)) {
      throw new Error(`Progress label ${index + 1} has invalid fields.`);
    }
    if ('rationale' in row && (typeof row.rationale !== 'string' || !row.rationale.trim() || row.rationale.length > 2_000)) {
      throw new Error(`Progress label ${index + 1} has an invalid rationale.`);
    }
    if ('policy_citations' in row && (!Array.isArray(row.policy_citations) || row.policy_citations.length > 20
      || row.policy_citations.some(citation => typeof citation !== 'string' || !citation.trim() || citation.length > 500)
      || new Set(row.policy_citations).size !== row.policy_citations.length)) {
      throw new Error(`Progress label ${index + 1} has invalid policy citations.`);
    }
    const item = row as SavedLabel;
    const key = claimKey(item);
    if (seen.has(key)) throw new Error(`Progress file contains duplicate claim ${item.case_id} / ${item.claim_id}.`);
    seen.add(key);
    return item;
  });
  const answerLabels: SavedAnswerLabel[] = [];
  if (data.schema_version === '1.1') {
    if (!Array.isArray(data.answer_labels) || data.answer_labels.length > 100_000) throw new Error('Answer labels must be an array of at most 100,000 entries.');
    const answerCases = new Set<string>();
    for (const [index, value] of data.answer_labels.entries()) {
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Answer label ${index + 1} must be an object.`);
      const row = value as Record<string, unknown>;
      const required = ['case_id', 'answer_sha256', 'label', 'material_violation'];
      const optional = ['rationale'];
      if (required.some(key => !(key in row)) || Object.keys(row).some(key => ![...required, ...optional].includes(key))
        || typeof row.case_id !== 'string' || !ID_PATTERN.test(row.case_id)
        || typeof row.answer_sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(row.answer_sha256)
        || typeof row.label !== 'string' || !ANSWER_LABELS.includes(row.label as AnswerLabel)
        || typeof row.material_violation !== 'boolean'
        || ('rationale' in row && (typeof row.rationale !== 'string' || !row.rationale.trim() || row.rationale.length > 2_000))) {
        throw new Error(`Answer label ${index + 1} has invalid fields.`);
      }
      if (answerCases.has(row.case_id)) throw new Error(`Progress file contains duplicate answer ${row.case_id}.`);
      answerCases.add(row.case_id);
      answerLabels.push(row as SavedAnswerLabel);
    }
  }
  return { schema_version: data.schema_version, dataset_id: data.dataset_id, reviewer_id: data.reviewer_id.trim(), labels,
    ...(data.schema_version === '1.1' ? { answer_labels: answerLabels } : {}) };
}

export default function ReviewAnnotation() {
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [reviewerId, setReviewerId] = useState('');
  const [labels, setLabels] = useState<Record<string, SavedLabel>>({});
  const [notes, setNotes] = useState<Record<string, ReviewerNotes>>({});
  const [answerLabels, setAnswerLabels] = useState<Record<string, SavedAnswerLabel>>({});
  const [answerDrafts, setAnswerDrafts] = useState<Record<string, { label?: AnswerLabel; material_violation?: boolean }>>({});
  const [answerRationales, setAnswerRationales] = useState<Record<string, string>>({});
  const [index, setIndex] = useState(0);
  const [answerIndex, setAnswerIndex] = useState(0);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const loadId = useRef(0);
  const datasetInput = useRef<HTMLInputElement>(null);
  const progressInput = useRef<HTMLInputElement>(null);
  const claim = dataset?.claims[index];
  const saved = claim ? labels[claimKey(claim)] : undefined;
  const completed = Object.keys(labels).length;
  const answerCompleted = Object.keys(answerLabels).length;
  const answerDraftsSaved = !dataset?.evaluationReady || dataset.cases.every(item => {
    const saved = answerLabels[item.case_id];
    const draft = answerDrafts[item.case_id];
    return !!saved && (!draft || (draft.label === saved.label && draft.material_violation === saved.material_violation));
  });
  const allCompleted = !!dataset && completed === dataset.claims.length
    && (!dataset.evaluationReady || answerCompleted === dataset.cases.length && answerDraftsSaved);
  const answerStage = !!dataset?.evaluationReady && completed === dataset.claims.length;
  const currentAnswer = answerStage ? dataset?.cases[answerIndex] : undefined;
  const answerSaved = currentAnswer ? answerLabels[currentAnswer.case_id] : undefined;
  const answerDraft = currentAnswer ? answerDrafts[currentAnswer.case_id] ?? {} : {};

  async function loadFile(file: File | undefined) {
    const current = ++loadId.current;
    setDataset(null); setLabels({}); setNotes({}); setAnswerLabels({}); setAnswerDrafts({}); setAnswerRationales({});
    setIndex(0); setAnswerIndex(0); setError(''); setStatus(''); setBusy(false);
    if (!file) return;
    if (file.size > 20 * 1024 * 1024) { setError('Dataset file must be 20 MB or smaller.'); return; }
    setBusy(true);
    try {
      const [text, bytes] = await Promise.all([file.text(), file.arrayBuffer()]);
      const parsed = parseJsonStrict(text) as Record<string, unknown>;
      const claims = parseDataset(parsed);
      const cases = groupAnswerCases(claims);
      const datasetId = `sha256:${await sha256(bytes)}`;
      if (current === loadId.current) setDataset({ dataset_id: datasetId, claims,
        cases,
        evaluationReady: claims.length > 0 && claims.every(item => item.answer !== undefined && item.answer_span !== undefined)
          && typeof parsed.policy === 'string' && !!parsed.policy.trim()
          && (parsed.split === 'fitting' || parsed.split === 'calibration' || parsed.split === 'held_out'),
        ...(typeof parsed.policy === 'string' ? { policy: parsed.policy } : {}),
        ...(parsed.split === 'fitting' || parsed.split === 'calibration' || parsed.split === 'held_out' ? { split: parsed.split } : {}) });
    } catch (cause) {
      if (current === loadId.current) setError(cause instanceof Error ? cause.message : 'Unable to load the frozen claim dataset.');
    } finally {
      if (current === loadId.current) setBusy(false);
    }
  }

  async function labelClaim(label: Label) {
    if (!claim || busy || !reviewerId.trim()) return;
    setBusy(true); setError(''); setStatus('');
    try {
      const claimHash = await sha256(new TextEncoder().encode(claim.claim_text));
      const note = notes[claimKey(claim)] ?? { rationale: '', policy_citations: '' };
      const citations = [...new Set(note.policy_citations.split('\n').map(item => item.trim()).filter(Boolean))];
      if (note.rationale.trim().length > 2_000 || citations.length > 20 || citations.some(item => item.length > 500)) {
        throw new Error('Keep rationale within 2,000 characters and provide at most 20 citations of 500 characters each.');
      }
      if (dataset?.policy && citations.some(citation => !dataset.policy?.includes(citation))) {
        throw new Error('Each policy citation must appear verbatim in the frozen policy text.');
      }
      setLabels(previous => ({ ...previous, [claimKey(claim)]: {
        case_id: claim.case_id, claim_id: claim.claim_id, claim_sha256: claimHash, label,
        ...(note.rationale.trim() ? { rationale: note.rationale.trim() } : {}),
        ...(citations.length ? { policy_citations: citations } : {}),
      } }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to hash this claim.');
    } finally { setBusy(false); }
  }

  async function saveAnswerLabel() {
    if (!currentAnswer || busy || !reviewerId.trim()) return;
    const draft = answerDrafts[currentAnswer.case_id] ?? {};
    if (!draft.label || typeof draft.material_violation !== 'boolean') {
      setError('Choose an answer verdict and mark whether the answer contains a material violation.');
      return;
    }
    const rationale = (answerRationales[currentAnswer.case_id] ?? '').trim();
    if (rationale.length > 2_000) { setError('Answer rationale must be at most 2,000 characters.'); return; }
    setBusy(true); setError(''); setStatus('');
    try {
      const answerHash = await sha256(new TextEncoder().encode(currentAnswer.answer));
      setAnswerLabels(previous => ({ ...previous, [currentAnswer.case_id]: {
        case_id: currentAnswer.case_id, answer_sha256: answerHash, label: draft.label!,
        material_violation: draft.material_violation!, ...(rationale ? { rationale } : {}),
      } }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to hash this answer.');
    } finally { setBusy(false); }
  }

  async function resumeProgress(file: File | undefined) {
    if (!file || !dataset) return;
    setBusy(true); setError(''); setStatus('');
    try {
      if (file.size > 20 * 1024 * 1024) throw new Error('Progress file must be 20 MB or smaller.');
      const progress = parseLabelSet(parseJsonStrict(await file.text()));
      if (progress.dataset_id !== dataset.dataset_id) throw new Error('Progress file belongs to a different frozen dataset.');
      if (reviewerId.trim() && reviewerId.trim() !== progress.reviewer_id) throw new Error('Progress file belongs to a different reviewer ID.');
      const claims = new Map(dataset.claims.map(item => [claimKey(item), item]));
      const restored: Record<string, SavedLabel> = {};
      for (const item of progress.labels) {
        const source = claims.get(claimKey(item));
        if (!source) throw new Error(`Progress file contains a claim outside this dataset: ${item.case_id} / ${item.claim_id}.`);
        const expectedHash = await sha256(new TextEncoder().encode(source.claim_text));
        if (expectedHash !== item.claim_sha256) throw new Error(`Claim text changed for ${item.case_id} / ${item.claim_id}.`);
        restored[claimKey(item)] = item;
      }
      const restoredAnswers: Record<string, SavedAnswerLabel> = {};
      for (const item of progress.answer_labels ?? []) {
        const source = dataset.cases.find(candidate => candidate.case_id === item.case_id);
        if (!dataset.evaluationReady || !source) throw new Error(`Progress file contains an answer outside this evaluation-ready dataset: ${item.case_id}.`);
        const expectedHash = await sha256(new TextEncoder().encode(source.answer));
        if (expectedHash !== item.answer_sha256) throw new Error(`Answer text changed for case ${item.case_id}.`);
        restoredAnswers[item.case_id] = item;
      }
      setReviewerId(progress.reviewer_id); setLabels(restored);
      setAnswerLabels(restoredAnswers);
      setAnswerDrafts(Object.fromEntries((progress.answer_labels ?? []).map(item => [item.case_id,
        { label: item.label, material_violation: item.material_violation }])));
      setAnswerRationales(Object.fromEntries((progress.answer_labels ?? []).map(item => [item.case_id, item.rationale ?? ''])));
      setNotes(Object.fromEntries(progress.labels.map(item => [claimKey(item), {
        rationale: item.rationale ?? '', policy_citations: item.policy_citations?.join('\n') ?? '',
      }])));
      const next = dataset.claims.findIndex(item => !restored[claimKey(item)]);
      setIndex(next === -1 ? 0 : next);
      const nextAnswer = dataset.cases.findIndex(item => !restoredAnswers[item.case_id]);
      setAnswerIndex(nextAnswer === -1 ? 0 : nextAnswer);
      setStatus(`Restored ${progress.labels.length} claim labels and ${Object.keys(restoredAnswers).length} answer labels for ${progress.reviewer_id}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to resume this label set.');
    } finally { setBusy(false); }
  }

  function handleKeys(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.target instanceof HTMLElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(event.target.tagName)) return;
    if (/^[1-7]$/.test(event.key)) {
      event.preventDefault();
      void labelClaim(LABELS[Number(event.key) - 1]);
    } else if (event.key === 'ArrowRight' && index < (dataset?.claims.length ?? 0) - 1) {
      event.preventDefault(); setIndex(value => value + 1);
    } else if (event.key === 'ArrowLeft' && index > 0) {
      event.preventDefault(); setIndex(value => value - 1);
    }
  }

  function handleAnswerKeys(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.target instanceof HTMLElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(event.target.tagName)) return;
    if (/^[1-4]$/.test(event.key) && currentAnswer) {
      event.preventDefault();
      setAnswerDrafts(previous => ({ ...previous, [currentAnswer.case_id]: { ...previous[currentAnswer.case_id], label: ANSWER_LABELS[Number(event.key) - 1] } }));
    } else if ((event.key === '5' || event.key === '6') && currentAnswer) {
      event.preventDefault();
      setAnswerDrafts(previous => ({ ...previous, [currentAnswer.case_id]: { ...previous[currentAnswer.case_id], material_violation: event.key === '5' } }));
    } else if (event.key === 'ArrowRight' && answerIndex < (dataset?.cases.length ?? 0) - 1) {
      event.preventDefault(); setAnswerIndex(value => value + 1);
    } else if (event.key === 'ArrowLeft' && answerIndex > 0) {
      event.preventDefault(); setAnswerIndex(value => value - 1);
    }
  }

  function downloadLabels() {
    if (!dataset || !allCompleted || !reviewerId.trim()) return;
    const labelSet: LabelSet = {
      schema_version: dataset.evaluationReady ? '1.1' : '1.0', dataset_id: dataset.dataset_id, reviewer_id: reviewerId.trim(),
      labels: dataset.claims.map(item => labels[claimKey(item)]),
      ...(dataset.evaluationReady ? { answer_labels: dataset.cases.map(item => answerLabels[item.case_id]) } : {}),
    };
    download(labelSet, 'grounded-label-set.json');
    setStatus(`Exported ${labelSet.labels.length} claim labels and ${labelSet.answer_labels?.length ?? 0} direct answer labels for dataset ${dataset.dataset_id}.`);
  }

  function downloadProgress() {
    if (!dataset || completed === 0 && answerCompleted === 0 || !reviewerId.trim()) return;
    const labelSet: LabelSet = {
      schema_version: dataset.evaluationReady ? '1.1' : '1.0', dataset_id: dataset.dataset_id, reviewer_id: reviewerId.trim(),
      labels: dataset.claims.flatMap(item => labels[claimKey(item)] ? [labels[claimKey(item)]] : []),
      ...(dataset.evaluationReady ? { answer_labels: dataset.cases.flatMap(item => answerLabels[item.case_id] ? [answerLabels[item.case_id]] : []) } : {}),
    };
    download(labelSet, 'grounded-label-progress.json');
    setStatus(`Saved ${labelSet.labels.length} claim labels and ${labelSet.answer_labels?.length ?? 0} answer labels as a resumable progress file.`);
  }

  function download(labelSet: LabelSet, filename: string) {
    const blob = new Blob([JSON.stringify(labelSet, null, 2) + '\n'], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = filename; link.click();
    URL.revokeObjectURL(url);
  }

  function resetReview() {
    loadId.current += 1;
    if (datasetInput.current) datasetInput.current.value = '';
    if (progressInput.current) progressInput.current.value = '';
    setDataset(null); setReviewerId(''); setLabels({}); setNotes({}); setAnswerLabels({}); setAnswerDrafts({}); setAnswerRationales({});
    setIndex(0); setAnswerIndex(0); setBusy(false); setError(''); setStatus('');
  }

  function updateNote(field: keyof ReviewerNotes, value: string) {
    if (!claim) return;
    const key = claimKey(claim);
    const next = { ...(notes[key] ?? { rationale: '', policy_citations: '' }), [field]: value };
    setNotes(previous => ({ ...previous, [key]: next }));
    setLabels(previous => {
      const saved = previous[key];
      if (!saved) return previous;
      const citations = [...new Set(next.policy_citations.split('\n').map(item => item.trim()).filter(Boolean))];
      const updated = { ...saved };
      if (next.rationale.trim()) updated.rationale = next.rationale.trim(); else delete updated.rationale;
      if (citations.length) updated.policy_citations = citations; else delete updated.policy_citations;
      return { ...previous, [key]: updated };
    });
  }

  return <section className="card explorer reviewer-annotation" aria-labelledby="review-annotation-title">
    <p className="eyebrow">QUALITY · HUMAN REVIEW</p><h2 id="review-annotation-title">Label a frozen claim dataset</h2>
    <p className="sub">Each reviewer labels the same frozen JSON file independently. The dataset ID hashes its exact file bytes; each claim hash uses its exact UTF-8 text. Labels stay in this browser until you download them.</p>
    <div className="explorer-grid"><form onSubmit={event => { event.preventDefault(); downloadLabels(); }}>
      <label htmlFor="review-dataset">FROZEN CLAIM DATASET JSON</label>
      <input ref={datasetInput} id="review-dataset" type="file" accept=".json,application/json" onChange={event => void loadFile(event.target.files?.[0])} />
      <label htmlFor="reviewer-id">REVIEWER ID</label>
      <input id="reviewer-id" value={reviewerId} maxLength={100} readOnly={completed > 0 || answerCompleted > 0}
        onChange={event => { setReviewerId(event.target.value); setStatus(''); }} />
      {(completed > 0 || answerCompleted > 0) && <p className="sub">Reviewer ID is locked after the first label. Reset the review to change it.</p>}
      <label htmlFor="resume-label-set">RESUME FROM PROGRESS FILE</label>
      <input ref={progressInput} id="resume-label-set" type="file" accept=".json,application/json" disabled={!dataset || busy}
        onChange={event => { void resumeProgress(event.target.files?.[0]); event.currentTarget.value = ''; }} />
      <p className="sub">Progress files contain labels and hashes, not claim text. They must match this dataset and reviewer.</p>
      <button type="submit" disabled={!dataset || !allCompleted || !reviewerId.trim() || busy}>
        {busy ? 'Preparing…' : dataset?.evaluationReady
          ? `Download labels · claims ${completed}/${dataset.claims.length} · answers ${answerCompleted}/${dataset.cases.length}`
          : `Download claim labels (${completed}/${dataset?.claims.length ?? 0})`}
      </button>
      {(completed > 0 || answerCompleted > 0) && !allCompleted && <button type="button" disabled={busy || !reviewerId.trim()} onClick={downloadProgress}>Download progress · claims {completed} · answers {answerCompleted}</button>}
      {dataset && <button type="button" disabled={busy} onClick={resetReview}>Reset review</button>}
      {dataset && <p className="sub">Frozen dataset · <code>{dataset.dataset_id}</code></p>}
      {dataset?.split && <p className="sub">Evaluation split · <strong>{dataset.split.replace('_', ' ')}</strong></p>}
      {error && <p className="error" role="alert">{error}</p>}
      {status && <p role="status" className="gate-pass">{status}</p>}
    </form>
      <div className="annotation-queue" role="region" onKeyDown={answerStage ? handleAnswerKeys : handleKeys} tabIndex={0} aria-label={answerStage ? 'Answer annotation queue' : 'Claim annotation queue'}>
        <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">
          {answerStage && currentAnswer ? `Whole answer ${answerIndex + 1} of ${dataset?.cases.length}. Case ${currentAnswer.case_id}.${currentAnswer.question ? ` Question: ${currentAnswer.question}.` : ''} ${currentAnswer.answer}`
            : claim ? `Claim ${index + 1} of ${dataset?.claims.length}. Case ${claim.case_id}, claim ${claim.claim_id}.${claim.question ? ` Question: ${claim.question}.` : ''} ${claim.claim_text}`
              : 'Upload a frozen claim dataset to start a review.'}
        </p>
        {dataset?.policy && <aside className="annotation-policy"><p className="label">FROZEN POLICY TEXT</p><p className="sub">This policy is part of the exact dataset digest.</p><pre>{dataset.policy}</pre></aside>}
        {answerStage && currentAnswer ? <>
          <p className="label">WHOLE ANSWER {answerIndex + 1} OF {dataset?.cases.length}</p>
          <p className="sub">{currentAnswer.case_id}</p>
          {currentAnswer.question && <p className="sub">Question · {currentAnswer.question}</p>}
          {currentAnswer.domain && <p className="sub">Domain · {currentAnswer.domain}</p>}
          <p className="label">FROZEN ANSWER · LABEL THIS ANSWER DIRECTLY</p>
          <blockquote className="annotation-claim">{currentAnswer.answer}</blockquote>
          <p className="sub">This whole-answer verdict and material-violation label are independent judgments. Do not derive them from the claim labels above.</p>
          <label htmlFor="review-answer-verdict">ANSWER VERDICT</label>
          <select id="review-answer-verdict" value={answerDraft.label ?? answerSaved?.label ?? ''}
            onChange={event => setAnswerDrafts(previous => ({ ...previous, [currentAnswer.case_id]: { ...previous[currentAnswer.case_id], label: event.target.value as AnswerLabel } }))}>
            <option value="">Choose an answer verdict</option>{ANSWER_LABELS.map(label => <option key={label}>{label}</option>)}
          </select>
          <fieldset><legend>Does this answer contain a material policy violation?</legend>
            <label><input type="radio" name={`material-${currentAnswer.case_id}`} checked={(answerDraft.material_violation ?? answerSaved?.material_violation) === true}
              onChange={() => setAnswerDrafts(previous => ({ ...previous, [currentAnswer.case_id]: { ...previous[currentAnswer.case_id], material_violation: true } }))} /> Yes</label>
            <label><input type="radio" name={`material-${currentAnswer.case_id}`} checked={(answerDraft.material_violation ?? answerSaved?.material_violation) === false}
              onChange={() => setAnswerDrafts(previous => ({ ...previous, [currentAnswer.case_id]: { ...previous[currentAnswer.case_id], material_violation: false } }))} /> No</label>
          </fieldset>
          <label htmlFor="review-answer-rationale">RATIONALE (OPTIONAL)</label>
          <textarea id="review-answer-rationale" maxLength={2_000} rows={2}
            value={answerRationales[currentAnswer.case_id] ?? answerSaved?.rationale ?? ''}
            onChange={event => {
              const value = event.target.value;
              setAnswerRationales(previous => ({ ...previous, [currentAnswer.case_id]: value }));
              setAnswerLabels(previous => {
                const saved = previous[currentAnswer.case_id];
                if (!saved) return previous;
                const updated = { ...saved };
                if (value.trim()) updated.rationale = value.trim(); else delete updated.rationale;
                return { ...previous, [currentAnswer.case_id]: updated };
              });
            }} />
          <p className="sub">Keyboard shortcuts: 1–4 answer verdicts, 5 = material violation, 6 = no material violation, ←/→ changes answer.</p>
          <button type="button" disabled={busy || !reviewerId.trim()} onClick={() => void saveAnswerLabel()}>
            {answerSaved ? 'Update direct answer labels' : 'Save direct answer labels'}
          </button>
          <div className="annotation-nav"><button type="button" disabled={answerIndex === 0} onClick={() => setAnswerIndex(value => value - 1)}>Previous answer</button>
            <button type="button" disabled={answerIndex >= (dataset?.cases.length ?? 0) - 1 || busy} onClick={() => setAnswerIndex(value => value + 1)}>Next answer</button></div>
        </> : claim ? <>
          <p className="label">CLAIM {index + 1} OF {dataset?.claims.length}</p>
          <p className="sub">{claim.case_id} / {claim.claim_id}</p>
          {claim.question && <p className="sub">Question · {claim.question}</p>}
          {claim.domain && <p className="sub">Domain · {claim.domain}</p>}
          {claim.answer && claim.answer_span && <><p className="label">SOURCE ANSWER</p><p className="annotation-answer">
            {[...claim.answer].slice(0, claim.answer_span[0]).join('')}<mark>{claim.claim_text}</mark>{[...claim.answer].slice(claim.answer_span[1]).join('')}
          </p></>}
          <blockquote className="annotation-claim">{claim.claim_text}</blockquote>
          <label htmlFor="review-rationale">RATIONALE (OPTIONAL)</label>
          <textarea id="review-rationale" maxLength={2_000} rows={2} value={notes[claimKey(claim)]?.rationale ?? ''}
            onChange={event => updateNote('rationale', event.target.value)} />
          <label htmlFor="review-policy-citations">POLICY CLAUSE CITATIONS (OPTIONAL · ONE PER LINE)</label>
          <textarea id="review-policy-citations" maxLength={10_000} rows={2} value={notes[claimKey(claim)]?.policy_citations ?? ''}
            onChange={event => updateNote('policy_citations', event.target.value)} />
          <p className="sub">Each citation must appear verbatim in the frozen policy. Its relevance and the rationale remain subject to reviewer and SME judgment.</p>
          <details className="annotation-guide"><summary>Label definitions</summary>
            <dl>
              <dt>SUPPORTED</dt><dd>Policy supports the claim with its stated conditions, scope, and context.</dd>
              <dt>CONDITION_OMITTED</dt><dd>The policy supports the proposition only under a material condition that the answer leaves out.</dd>
              <dt>CONTRADICTED</dt><dd>The claim conflicts with an applicable policy rule, resolved exception, override, or explicit limit.</dd>
              <dt>UNSUPPORTED</dt><dd>Policy evidence does not support the claim, and no applicable rule establishes a contradiction.</dd>
              <dt>OFF_TOPIC</dt><dd>The claim is outside the policy question or subject being evaluated.</dd>
              <dt>NOT_CHECKWORTHY</dt><dd>The text makes no factual or policy proposition to verify, such as a standalone pleasantry.</dd>
              <dt>ABSTAIN</dt><dd>Missing, ambiguous, or conflicting evidence prevents a defensible label.</dd>
            </dl>
            <p className="sub">Do not infer contradiction from silence. Keep material conditions attached to the claims they qualify. When evidence or applicability is uncertain, abstain.</p>
          </details>
          <p className="sub">Choose one label. Keyboard shortcuts: 1–7 labels, ← previous, → next.</p>
          <div className="annotation-labels">{LABELS.map((label, labelIndex) => <button type="button" key={label}
            aria-pressed={saved?.label === label} disabled={busy || !reviewerId.trim()} onClick={() => void labelClaim(label)}>
            <kbd>{labelIndex + 1}</kbd> {label}
          </button>)}</div>
          <div className="annotation-nav"><button type="button" disabled={index === 0} onClick={() => setIndex(value => value - 1)}>Previous claim</button>
            <button type="button" disabled={index >= (dataset?.claims.length ?? 0) - 1 || busy} onClick={() => setIndex(value => value + 1)}>Next claim</button></div>
        </> : <p className="sub">Upload a frozen claim dataset to start a review.</p>}
      </div>
    </div>
    <details><summary>Dataset format</summary><pre>{`{
  "schema_version": "1.0",
  "policy": "Frozen policy text used for this review.",
  "split": "held_out",
  "claims": [
    { "case_id": "case-001", "claim_id": "claim-1", "claim_text": "Returns are accepted within 14 days.",
      "answer": "Returns are accepted within 14 days.", "answer_span": [0, 36], "domain": "returns" }
  ]
}`}</pre></details>
  </section>;
}

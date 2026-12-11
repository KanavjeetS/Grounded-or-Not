import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';

const LABELS = ['SUPPORTED', 'CONDITION_OMITTED', 'CONTRADICTED', 'UNSUPPORTED', 'OFF_TOPIC', 'NOT_CHECKWORTHY', 'ABSTAIN'] as const;
type Label = typeof LABELS[number];
type Claim = { case_id: string; claim_id: string; claim_text: string; answer?: string; answer_span?: [number, number]; question?: string; domain?: string };
type Dataset = { dataset_id: string; claims: Claim[]; policy?: string; split?: 'fitting' | 'calibration' | 'held_out' };
type SavedLabel = { case_id: string; claim_id: string; claim_sha256: string; label: Label; rationale?: string; policy_citations?: string[] };
type LabelSet = { schema_version: '1.0'; dataset_id: string; reviewer_id: string; labels: SavedLabel[] };
type ReviewerNotes = { rationale: string; policy_citations: string };

const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$/;
const sha256 = async (bytes: BufferSource): Promise<string> => {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
};
const claimKey = (claim: Pick<Claim, 'case_id' | 'claim_id'>) => JSON.stringify([claim.case_id, claim.claim_id]);

function parseDataset(value: unknown): Claim[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Dataset must be a JSON object.');
  const dataset = value as Record<string, unknown>;
  const datasetKeys = Object.keys(dataset).sort().join(',');
  if (!['claims,schema_version', 'claims,policy,schema_version', 'claims,policy,schema_version,split'].includes(datasetKeys) || dataset.schema_version !== '1.0') {
    throw new Error('Dataset must contain schema_version "1.0", claims, policy, and optional split.');
  }
  if ('policy' in dataset && (typeof dataset.policy !== 'string' || !dataset.policy.trim())) throw new Error('Dataset policy must be nonempty text.');
  if ('split' in dataset && !['fitting', 'calibration', 'held_out'].includes(String(dataset.split))) throw new Error('Dataset split must be fitting, calibration, or held_out.');
  if (!Array.isArray(dataset.claims) || dataset.claims.length < 1 || dataset.claims.length > 100_000) {
    throw new Error('Dataset must contain between 1 and 100,000 claims.');
  }
  const seen = new Set<string>();
  const seenSpans = new Set<string>();
  return dataset.claims.map((value, index) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Claim ${index + 1} must be an object.`);
    const row = value as Record<string, unknown>;
    const required = ['case_id', 'claim_id', 'claim_text'];
    const optional = ['answer', 'answer_span', 'question', 'domain'];
    if (required.some(key => !(key in row)) || Object.keys(row).some(key => ![...required, ...optional].includes(key))
      || typeof row.case_id !== 'string' || !ID_PATTERN.test(row.case_id)
      || typeof row.claim_id !== 'string' || !ID_PATTERN.test(row.claim_id)
      || typeof row.claim_text !== 'string' || !row.claim_text.trim() || [...row.claim_text].length > 10_000) {
      throw new Error(`Claim ${index + 1} must have valid case_id, claim_id, and claim_text fields.`);
    }
    if (('answer' in row) !== ('answer_span' in row)) throw new Error(`Claim ${index + 1} must provide answer and answer_span together.`);
    if ('answer' in row && (typeof row.answer !== 'string' || !row.answer.trim() || !Array.isArray(row.answer_span)
      || row.answer_span.length !== 2 || !row.answer_span.every(Number.isInteger)
      || row.answer_span[0] < 0 || row.answer_span[0] >= row.answer_span[1] || row.answer_span[1] > [...row.answer].length
      || [...row.answer].slice(row.answer_span[0], row.answer_span[1]).join('') !== row.claim_text)) {
      throw new Error(`Claim ${index + 1} text must exactly match its half-open answer_span.`);
    }
    if (typeof row.answer === 'string' && Array.isArray(row.answer_span)) {
      const spanKey = JSON.stringify([row.case_id, ...row.answer_span]);
      if (seenSpans.has(spanKey)) throw new Error(`Duplicate answer span for case ${row.case_id}.`);
      seenSpans.add(spanKey);
    }
    for (const field of ['question', 'domain'] as const) {
      if (field in row && (typeof row[field] !== 'string' || !row[field].trim())) throw new Error(`Claim ${index + 1} has an invalid ${field}.`);
    }
    const claim: Claim = { case_id: row.case_id, claim_id: row.claim_id, claim_text: row.claim_text };
    if (typeof row.answer === 'string' && Array.isArray(row.answer_span)) claim.answer = row.answer, claim.answer_span = row.answer_span as [number, number];
    if (typeof row.question === 'string') claim.question = row.question;
    if (typeof row.domain === 'string') claim.domain = row.domain;
    const key = claimKey(claim);
    if (seen.has(key)) throw new Error(`Duplicate claim ID: ${claim.case_id} / ${claim.claim_id}.`);
    seen.add(key);
    return claim;
  });
}

function parseLabelSet(value: unknown): LabelSet {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Progress file must be a label-set object.');
  const data = value as Record<string, unknown>;
  if (Object.keys(data).sort().join(',') !== 'dataset_id,labels,reviewer_id,schema_version'
    || data.schema_version !== '1.0' || typeof data.dataset_id !== 'string'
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
  return { schema_version: '1.0', dataset_id: data.dataset_id, reviewer_id: data.reviewer_id.trim(), labels };
}

export default function ReviewAnnotation() {
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [reviewerId, setReviewerId] = useState('');
  const [labels, setLabels] = useState<Record<string, SavedLabel>>({});
  const [notes, setNotes] = useState<Record<string, ReviewerNotes>>({});
  const [index, setIndex] = useState(0);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const loadId = useRef(0);
  const datasetInput = useRef<HTMLInputElement>(null);
  const progressInput = useRef<HTMLInputElement>(null);
  const claim = dataset?.claims[index];
  const saved = claim ? labels[claimKey(claim)] : undefined;
  const completed = Object.keys(labels).length;

  async function loadFile(file: File | undefined) {
    const current = ++loadId.current;
    setDataset(null); setLabels({}); setNotes({}); setIndex(0); setError(''); setStatus(''); setBusy(false);
    if (!file) return;
    if (file.size > 20 * 1024 * 1024) { setError('Dataset file must be 20 MB or smaller.'); return; }
    setBusy(true);
    try {
      const [text, bytes] = await Promise.all([file.text(), file.arrayBuffer()]);
      const parsed = parseJsonStrict(text) as Record<string, unknown>;
      const claims = parseDataset(parsed);
      const datasetId = `sha256:${await sha256(bytes)}`;
      if (current === loadId.current) setDataset({ dataset_id: datasetId, claims,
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
      setReviewerId(progress.reviewer_id); setLabels(restored);
      setNotes(Object.fromEntries(progress.labels.map(item => [claimKey(item), {
        rationale: item.rationale ?? '', policy_citations: item.policy_citations?.join('\n') ?? '',
      }])));
      const next = dataset.claims.findIndex(item => !restored[claimKey(item)]);
      setIndex(next === -1 ? 0 : next);
      setStatus(`Restored ${progress.labels.length} labels for ${progress.reviewer_id}.`);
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

  function downloadLabels() {
    if (!dataset || completed !== dataset.claims.length || !reviewerId.trim()) return;
    const labelSet: LabelSet = {
      schema_version: '1.0', dataset_id: dataset.dataset_id, reviewer_id: reviewerId.trim(),
      labels: dataset.claims.map(item => labels[claimKey(item)]),
    };
    download(labelSet, 'grounded-label-set.json');
    setStatus(`Exported ${labelSet.labels.length} labels for dataset ${dataset.dataset_id}.`);
  }

  function downloadProgress() {
    if (!dataset || completed === 0 || !reviewerId.trim()) return;
    const labelSet: LabelSet = {
      schema_version: '1.0', dataset_id: dataset.dataset_id, reviewer_id: reviewerId.trim(),
      labels: dataset.claims.flatMap(item => labels[claimKey(item)] ? [labels[claimKey(item)]] : []),
    };
    download(labelSet, 'grounded-label-progress.json');
    setStatus(`Saved ${labelSet.labels.length} review labels as a resumable progress file.`);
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
    setDataset(null); setReviewerId(''); setLabels({}); setNotes({}); setIndex(0); setBusy(false); setError(''); setStatus('');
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
      <input id="reviewer-id" value={reviewerId} maxLength={100} readOnly={completed > 0}
        onChange={event => { setReviewerId(event.target.value); setStatus(''); }} />
      {completed > 0 && <p className="sub">Reviewer ID is locked after the first label. Reset the review to change it.</p>}
      <label htmlFor="resume-label-set">RESUME FROM PROGRESS FILE</label>
      <input ref={progressInput} id="resume-label-set" type="file" accept=".json,application/json" disabled={!dataset || busy}
        onChange={event => { void resumeProgress(event.target.files?.[0]); event.currentTarget.value = ''; }} />
      <p className="sub">Progress files contain labels and hashes, not claim text. They must match this dataset and reviewer.</p>
      <button type="submit" disabled={!dataset || completed !== dataset.claims.length || !reviewerId.trim() || busy}>
        {busy ? 'Preparing…' : `Download label set (${completed}/${dataset?.claims.length ?? 0})`}
      </button>
      {completed > 0 && completed < (dataset?.claims.length ?? 0) && <button type="button" disabled={busy || !reviewerId.trim()} onClick={downloadProgress}>Download progress ({completed})</button>}
      {dataset && <button type="button" disabled={busy} onClick={resetReview}>Reset review</button>}
      {dataset && <p className="sub">Frozen dataset · <code>{dataset.dataset_id}</code></p>}
      {dataset?.split && <p className="sub">Evaluation split · <strong>{dataset.split.replace('_', ' ')}</strong></p>}
      {error && <p className="error" role="alert">{error}</p>}
      {status && <p role="status" className="gate-pass">{status}</p>}
    </form>
      <div className="annotation-queue" onKeyDown={handleKeys} tabIndex={0} aria-label="Claim annotation queue">
        {dataset?.policy && <aside className="annotation-policy"><p className="label">FROZEN POLICY TEXT</p><p className="sub">This policy is part of the exact dataset digest.</p><pre>{dataset.policy}</pre></aside>}
        {claim ? <>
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

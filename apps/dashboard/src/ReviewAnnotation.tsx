import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';

const LABELS = ['SUPPORTED', 'CONDITION_OMITTED', 'CONTRADICTED', 'UNSUPPORTED', 'OFF_TOPIC', 'NOT_CHECKWORTHY', 'ABSTAIN'] as const;
type Label = typeof LABELS[number];
type Claim = { case_id: string; claim_id: string; claim_text: string };
type Dataset = { dataset_id: string; claims: Claim[] };
type SavedLabel = { case_id: string; claim_id: string; claim_sha256: string; label: Label };

const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$/;
const sha256 = async (bytes: BufferSource): Promise<string> => {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
};
const claimKey = (claim: Pick<Claim, 'case_id' | 'claim_id'>) => JSON.stringify([claim.case_id, claim.claim_id]);

function parseDataset(value: unknown): Claim[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Dataset must be a JSON object.');
  const dataset = value as Record<string, unknown>;
  if (Object.keys(dataset).sort().join(',') !== 'claims,schema_version' || dataset.schema_version !== '1.0') {
    throw new Error('Dataset must contain only schema_version "1.0" and claims.');
  }
  if (!Array.isArray(dataset.claims) || dataset.claims.length < 1 || dataset.claims.length > 100_000) {
    throw new Error('Dataset must contain between 1 and 100,000 claims.');
  }
  const seen = new Set<string>();
  return dataset.claims.map((value, index) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Claim ${index + 1} must be an object.`);
    const row = value as Record<string, unknown>;
    if (Object.keys(row).sort().join(',') !== 'case_id,claim_id,claim_text'
      || typeof row.case_id !== 'string' || !ID_PATTERN.test(row.case_id)
      || typeof row.claim_id !== 'string' || !ID_PATTERN.test(row.claim_id)
      || typeof row.claim_text !== 'string' || !row.claim_text.trim() || row.claim_text.length > 10_000) {
      throw new Error(`Claim ${index + 1} must have valid case_id, claim_id, and claim_text fields.`);
    }
    const claim = { case_id: row.case_id, claim_id: row.claim_id, claim_text: row.claim_text };
    const key = claimKey(claim);
    if (seen.has(key)) throw new Error(`Duplicate claim ID: ${claim.case_id} / ${claim.claim_id}.`);
    seen.add(key);
    return claim;
  });
}

export default function ReviewAnnotation() {
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [reviewerId, setReviewerId] = useState('');
  const [labels, setLabels] = useState<Record<string, SavedLabel>>({});
  const [index, setIndex] = useState(0);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const loadId = useRef(0);
  const claim = dataset?.claims[index];
  const saved = claim ? labels[claimKey(claim)] : undefined;
  const completed = Object.keys(labels).length;

  async function loadFile(file: File | undefined) {
    const current = ++loadId.current;
    setDataset(null); setLabels({}); setIndex(0); setError(''); setStatus(''); setBusy(false);
    if (!file) return;
    if (file.size > 20 * 1024 * 1024) { setError('Dataset file must be 20 MB or smaller.'); return; }
    setBusy(true);
    try {
      const [text, bytes] = await Promise.all([file.text(), file.arrayBuffer()]);
      const claims = parseDataset(parseJsonStrict(text));
      const datasetId = `sha256:${await sha256(bytes)}`;
      if (current === loadId.current) setDataset({ dataset_id: datasetId, claims });
    } catch (cause) {
      if (current === loadId.current) setError(cause instanceof Error ? cause.message : 'Unable to load the frozen claim dataset.');
    } finally {
      if (current === loadId.current) setBusy(false);
    }
  }

  async function labelClaim(label: Label) {
    if (!claim || busy) return;
    setBusy(true); setError(''); setStatus('');
    try {
      const claimHash = await sha256(new TextEncoder().encode(claim.claim_text));
      setLabels(previous => ({ ...previous, [claimKey(claim)]: {
        case_id: claim.case_id, claim_id: claim.claim_id, claim_sha256: claimHash, label,
      } }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to hash this claim.');
    } finally { setBusy(false); }
  }

  function handleKeys(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.target instanceof HTMLElement && ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(event.target.tagName)) return;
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
    const labelSet = {
      schema_version: '1.0', dataset_id: dataset.dataset_id, reviewer_id: reviewerId.trim(),
      labels: dataset.claims.map(item => labels[claimKey(item)]),
    };
    const blob = new Blob([JSON.stringify(labelSet, null, 2) + '\n'], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = 'grounded-label-set.json'; link.click();
    URL.revokeObjectURL(url);
    setStatus(`Exported ${labelSet.labels.length} labels for dataset ${dataset.dataset_id}.`);
  }

  return <section className="card explorer reviewer-annotation" aria-labelledby="review-annotation-title">
    <p className="eyebrow">QUALITY · HUMAN REVIEW</p><h2 id="review-annotation-title">Label a frozen claim dataset</h2>
    <p className="sub">Each reviewer labels the same frozen JSON file independently. The dataset ID hashes its exact file bytes; each claim hash uses its exact UTF-8 text. Labels stay in this browser until you download them.</p>
    <div className="explorer-grid"><form onSubmit={event => { event.preventDefault(); downloadLabels(); }}>
      <label htmlFor="review-dataset">FROZEN CLAIM DATASET JSON</label>
      <input id="review-dataset" type="file" accept=".json,application/json" onChange={event => void loadFile(event.target.files?.[0])} />
      <label htmlFor="reviewer-id">REVIEWER ID</label>
      <input id="reviewer-id" value={reviewerId} maxLength={100} onChange={event => { setReviewerId(event.target.value); setStatus(''); }} />
      <button type="submit" disabled={!dataset || completed !== dataset.claims.length || !reviewerId.trim() || busy}>
        {busy ? 'Preparing…' : `Download label set (${completed}/${dataset?.claims.length ?? 0})`}
      </button>
      {dataset && <p className="sub">Frozen dataset · <code>{dataset.dataset_id}</code></p>}
      {error && <p className="error" role="alert">{error}</p>}
      {status && <p role="status" className="gate-pass">{status}</p>}
    </form>
      <div className="annotation-queue" onKeyDown={handleKeys} tabIndex={0} aria-label="Claim annotation queue">
        {claim ? <>
          <p className="label">CLAIM {index + 1} OF {dataset?.claims.length}</p>
          <p className="sub">{claim.case_id} / {claim.claim_id}</p>
          <blockquote className="annotation-claim">{claim.claim_text}</blockquote>
          <p className="sub">Choose one label. Keyboard shortcuts: 1–7 labels, ← previous, → next.</p>
          <div className="annotation-labels">{LABELS.map((label, labelIndex) => <button type="button" key={label}
            aria-pressed={saved?.label === label} disabled={busy} onClick={() => void labelClaim(label)}>
            <kbd>{labelIndex + 1}</kbd> {label}
          </button>)}</div>
          <div className="annotation-nav"><button type="button" disabled={index === 0} onClick={() => setIndex(value => value - 1)}>Previous claim</button>
            <button type="button" disabled={index >= (dataset?.claims.length ?? 0) - 1 || busy} onClick={() => setIndex(value => value + 1)}>Next claim</button></div>
        </> : <p className="sub">Upload a frozen claim dataset to start a review.</p>}
      </div>
    </div>
    <details><summary>Dataset format</summary><pre>{`{
  "schema_version": "1.0",
  "claims": [
    { "case_id": "case-001", "claim_id": "claim-1", "claim_text": "Returns are accepted within 14 days." }
  ]
}`}</pre></details>
  </section>;
}

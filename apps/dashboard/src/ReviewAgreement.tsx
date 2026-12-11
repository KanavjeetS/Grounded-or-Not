import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';

type Agreement = { paired_claims: number; coverage_complete: boolean; observed_agreement: number | null; cohen_kappa: number | null;
  disagreements: { case_id: string; claim_id: string; claim_sha256: string; left: string; right: string;
    left_rationale?: string; right_rationale?: string; left_policy_citations?: string[]; right_policy_citations?: string[] }[];
  only_left: { case_id: string; claim_id: string }[]; only_right: { case_id: string; claim_id: string }[] };
type Adjudication = { artifact_sha256: string; final_labels: { case_id: string; claim_id: string; label: string }[]; adjudications: unknown[] };
const CLAIM_LABELS = ['SUPPORTED', 'CONDITION_OMITTED', 'CONTRADICTED', 'UNSUPPORTED', 'OFF_TOPIC', 'NOT_CHECKWORTHY', 'ABSTAIN'];

export default function ReviewAgreement() {
  const [left, setLeft] = useState<object | null>(null), [right, setRight] = useState<object | null>(null);
  const [result, setResult] = useState<Agreement | null>(null), [error, setError] = useState('');
  const [adjudicatorId, setAdjudicatorId] = useState('');
  const [adjudicatedLabels, setAdjudicatedLabels] = useState<Record<string, string>>({});
  const [rationales, setRationales] = useState<Record<string, string>>({});
  const [artifact, setArtifact] = useState<Adjudication | null>(null);
  const [busy, setBusy] = useState(false);
  const leftId = useRef(0), rightId = useRef(0), requestId = useRef(0);
  async function read(file: File | undefined, setter: (value: object | null) => void, id: React.MutableRefObject<number>) {
    const current = ++id.current;
    requestId.current += 1; setter(null); setResult(null); setArtifact(null); setError(''); setBusy(false);
    if (!file) return;
    try {
      const parsed = parseJsonStrict(await file.text());
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error();
      if (current === id.current) setter(parsed);
    } catch (cause) { if (current === id.current) setError(cause instanceof Error ? cause.message : 'Select a valid JSON label-set object.'); }
  }
  async function compare(event: React.FormEvent) {
    event.preventDefault();
    if (!left || !right) return;
    const current = ++requestId.current;
    setBusy(true); setError(''); setResult(null); setArtifact(null);
    try {
      const response = await fetch('/v1/review-agreement', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ left, right }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Unable to compare reviews.');
      if (current === requestId.current) {
        setResult(body);
        setAdjudicatedLabels({});
        setRationales({});
      }
    } catch (cause) { if (current === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to compare reviews.'); }
    finally { if (current === requestId.current) setBusy(false); }
  }

  async function adjudicate(event: React.FormEvent) {
    event.preventDefault();
    if (!left || !right || !result?.coverage_complete) return;
    const decisions = result.disagreements.map(item => ({
      case_id: item.case_id, claim_id: item.claim_id, claim_sha256: item.claim_sha256,
      label: adjudicatedLabels[`${item.case_id}/${item.claim_id}`] ?? '',
      rationale: rationales[`${item.case_id}/${item.claim_id}`] ?? '',
    }));
    const current = ++requestId.current;
    setBusy(true); setError(''); setArtifact(null);
    try {
      const response = await fetch('/v1/review-adjudication', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ left, right, adjudicator_id: adjudicatorId, decisions }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Unable to create the adjudicated label set.');
      if (current === requestId.current) setArtifact(body);
    } catch (cause) { if (current === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to create the adjudicated label set.'); }
    finally { if (current === requestId.current) setBusy(false); }
  }

  function downloadArtifact() {
    if (!artifact) return;
    const blob = new Blob([JSON.stringify(artifact, null, 2) + '\n'], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'grounded-adjudicated-labels.json';
    link.click();
    URL.revokeObjectURL(url);
  }
  return <section className="card explorer"><p className="eyebrow">QUALITY · HUMAN REVIEW</p><h2>Compare reviewer labels</h2>
    <p className="sub">Load two label sets for the same dataset to measure paired agreement and identify disagreements. The application does not verify reviewer identity or blind, independent review.</p>
    <div className="explorer-grid"><form onSubmit={compare}>
      <label htmlFor="review-left">FIRST REVIEWER JSON</label><input id="review-left" type="file" accept=".json,application/json" onChange={event => void read(event.target.files?.[0], setLeft, leftId)} required />
      <label htmlFor="review-right">SECOND REVIEWER JSON</label><input id="review-right" type="file" accept=".json,application/json" onChange={event => void read(event.target.files?.[0], setRight, rightId)} required />
      <button disabled={!left || !right || busy}>{busy ? 'Comparing…' : 'Compare reviews'}</button>{error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <><p className="label">{result.paired_claims} PAIRED CLAIMS</p>
      <p>Cohen’s κ: {result.cohen_kappa === null ? 'undefined' : result.cohen_kappa.toFixed(3)} · observed agreement: {result.observed_agreement === null ? 'undefined' : `${(100 * result.observed_agreement).toFixed(1)}%`}</p>
      <p className="sub">{result.coverage_complete ? 'Both reviewers labelled the same claim IDs.' : `Incomplete overlap: ${result.only_left.length} only in the first set; ${result.only_right.length} only in the second.`}</p>
      {!result.coverage_complete && <details><summary>Unmatched claims</summary>{(['only_left', 'only_right'] as const).flatMap(side => result[side].map(item => <p key={`${side}/${item.case_id}/${item.claim_id}`}>{side === 'only_left' ? 'First reviewer' : 'Second reviewer'}: {item.case_id} / {item.claim_id}</p>))}</details>}
      <p className="label">{result.disagreements.length} DISAGREEMENTS</p>
      {result.disagreements.map(item => <div className="evidence" key={`${item.case_id}/${item.claim_id}`}>
        <strong>{item.case_id} / {item.claim_id}: {item.left} vs {item.right}</strong>
        {(item.left_rationale || item.right_rationale || item.left_policy_citations || item.right_policy_citations) && <details>
          <summary>Reviewer rationales and policy citations</summary>
          <p>First reviewer rationale: {item.left_rationale ?? 'Not supplied.'}</p>
          <p>First reviewer citations: {item.left_policy_citations?.join(', ') ?? 'None supplied.'}</p>
          <p>Second reviewer rationale: {item.right_rationale ?? 'Not supplied.'}</p>
          <p>Second reviewer citations: {item.right_policy_citations?.join(', ') ?? 'None supplied.'}</p>
          <p className="sub">Reviewer citations are supplied text and are not checked against policy sources.</p>
        </details>}
      </div>)}
      {!result.coverage_complete && <p className="sub">Adjudication is disabled until both reviewers label the same complete claim set.</p>}
    </> : <p className="sub">Agreement and disagreements will appear here.</p>}</div></div>
    {result?.coverage_complete && <form className="scenario" aria-label="Adjudicate reviewer disagreements" onSubmit={adjudicate}>
      <strong>{result.disagreements.length ? 'Adjudicate disagreements' : 'Finalize reviewer consensus'}</strong>
      <p className="sub">Every claim must be paired. A third, distinct reviewer records a rationale for each disagreement. Supplied reviewer IDs are not authenticated.</p>
      <label htmlFor="review-adjudicator-id">ADJUDICATOR ID</label><input id="review-adjudicator-id" value={adjudicatorId} onChange={event => setAdjudicatorId(event.target.value)} maxLength={100} required />
      {result.disagreements.map(item => {
        const key = `${item.case_id}/${item.claim_id}`;
        return <div className="evidence" key={key}><span>{item.case_id} / {item.claim_id} · {item.left} vs {item.right}</span>
          <label htmlFor={`adjudication-label-${key}`}>FINAL LABEL</label><select id={`adjudication-label-${key}`} value={adjudicatedLabels[key] ?? ''}
            onChange={event => setAdjudicatedLabels(previous => ({ ...previous, [key]: event.target.value }))} required>
            <option value="">Choose the adjudicated label</option>{CLAIM_LABELS.map(label => <option key={label}>{label}</option>)}
          </select>
          <label htmlFor={`adjudication-rationale-${key}`}>RATIONALE</label><textarea id={`adjudication-rationale-${key}`} value={rationales[key] ?? ''}
            onChange={event => setRationales(previous => ({ ...previous, [key]: event.target.value }))} maxLength={2000} required rows={3} />
        </div>;
      })}
      <button disabled={busy || !left || !right}>{busy ? 'Adjudicating…' : 'Create adjudicated label artifact'}</button>
      {artifact && <div role="status"><p>Adjudicated artifact {artifact.artifact_sha256} · {artifact.final_labels.length} final labels.</p>
        <button type="button" onClick={downloadArtifact}>Download adjudicated labels</button></div>}
    </form>}
    {error && result && <p className="error" role="alert">{error}</p>}
  </section>;
}

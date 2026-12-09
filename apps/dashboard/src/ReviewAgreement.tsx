import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';

type Agreement = { paired_claims: number; coverage_complete: boolean; observed_agreement: number | null; cohen_kappa: number | null;
  disagreements: { case_id: string; claim_id: string; left: string; right: string }[];
  only_left: { case_id: string; claim_id: string }[]; only_right: { case_id: string; claim_id: string }[] };

export default function ReviewAgreement() {
  const [left, setLeft] = useState<object | null>(null), [right, setRight] = useState<object | null>(null);
  const [result, setResult] = useState<Agreement | null>(null), [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const leftId = useRef(0), rightId = useRef(0), requestId = useRef(0);
  async function read(file: File | undefined, setter: (value: object | null) => void, id: React.MutableRefObject<number>) {
    const current = ++id.current;
    requestId.current += 1; setter(null); setResult(null); setError(''); setBusy(false);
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
    setBusy(true); setError(''); setResult(null);
    try {
      const response = await fetch('/v1/review-agreement', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ left, right }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Unable to compare reviews.');
      if (current === requestId.current) setResult(body);
    } catch (cause) { if (current === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to compare reviews.'); }
    finally { if (current === requestId.current) setBusy(false); }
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
      {result.disagreements.map(item => <p key={`${item.case_id}/${item.claim_id}`}>{item.case_id} / {item.claim_id}: {item.left} vs {item.right}</p>)}
    </> : <p className="sub">Agreement and disagreements will appear here.</p>}</div></div>
  </section>;
}

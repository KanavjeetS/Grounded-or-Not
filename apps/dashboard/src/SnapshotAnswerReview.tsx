import React, { useEffect, useRef, useState } from 'react';

type Evidence = { clause: string; document: string; chars: [number, number]; text: string; roles: string[] };
type Claim = { claim_id: string; text: string; verdict: string; retrieval_status: string; reason?: string;
  retrieval?: { method: string; candidate_count: number; candidate_truncated: boolean }; closure_truncated?: boolean;
  evidence: Evidence[]; model_analysis?: { status: string; reason?: string; signals?: { support: { score: number }; nli: { scores: Record<string, number> } } } };
type Result = { snapshot_id: string; answer_verdict: string; claims: Claim[] };

export default function SnapshotAnswerReview({ snapshot, rules, answer, action, indexPath }: {
  snapshot: object | null; rules: object | null; answer: string; action: string; indexPath: string;
}) {
  const [includeModels, setIncludeModels] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const requestId = useRef(0);

  useEffect(() => { requestId.current += 1; setResult(null); setError(''); setBusy(false); }, [snapshot, rules, answer, action, indexPath, includeModels]);

  async function review() {
    if (!snapshot || !rules || !answer.trim()) return;
    const current = ++requestId.current;
    setBusy(true); setError(''); setResult(null);
    try {
      const response = await fetch('/v1/snapshot-review', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, answer, action: action.trim() || null,
          index_path: indexPath.trim() || null, include_models: includeModels }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Snapshot review failed.');
      if (current === requestId.current) setResult(body);
    } catch (cause) {
      if (current === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to review the snapshot.');
    } finally {
      if (current === requestId.current) setBusy(false);
    }
  }

  return <section className="action-analysis"><p className="eyebrow">DRAFT SNAPSHOT REVIEW</p><h3>Inspect evidence for the answer</h3>
    <p className="sub">Use the loaded snapshot, rules, optional action and index with the current Playground answer. Claims, action binding, and policy coverage remain unverified.</p>
    <label><input type="checkbox" checked={includeModels} disabled={busy} onChange={event => setIncludeModels(event.target.checked)} /> Include experimental model observations</label>
    <button type="button" onClick={review} disabled={!snapshot || !rules || !answer.trim() || busy}>{busy ? 'Inspecting…' : 'Review snapshot evidence'}</button>
    {error && <p className="error" role="alert">{error}</p>}
    <div aria-live="polite">{result && <><p className="label">{result.answer_verdict.replaceAll('_', ' ')} · DRAFT SNAPSHOT</p>
      {result.claims.map(claim => <div key={claim.claim_id}><p><strong>{claim.claim_id} · {claim.verdict}</strong> — {claim.text}</p>
        <p className="sub">Retrieval: {claim.retrieval_status}{claim.retrieval && ` · ${claim.retrieval.method} · ${claim.retrieval.candidate_count} candidates`}</p>
        {claim.reason && <p className="sub">{claim.reason}</p>}{(claim.retrieval?.candidate_truncated || claim.closure_truncated) && <p className="error">Candidate retrieval or rule closure was truncated.</p>}
        {claim.evidence.map(item => <div className="evidence" key={item.clause}><span>{item.document} · {item.roles.join(', ')} · characters {item.chars[0]}–{item.chars[1]}</span><blockquote>{item.text}</blockquote></div>)}
        {claim.model_analysis && <p className="sub">Model analysis: {claim.model_analysis.status}{claim.model_analysis.reason && ` · ${claim.model_analysis.reason}`}{claim.model_analysis.signals && ` · support ${claim.model_analysis.signals.support.score.toFixed(4)} · contradiction ${claim.model_analysis.signals.nli.scores.contradiction.toFixed(4)}`}</p>}
      </div>)}</>}</div>
    <p className="disclaimer">Evidence and model scores are review candidates, not approved policy or a claim verdict.</p>
  </section>;
}

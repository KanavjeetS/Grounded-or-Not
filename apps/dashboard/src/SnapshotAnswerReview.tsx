import React, { useEffect, useRef, useState } from 'react';
import type { PdfTarget } from './PdfSourceViewer';
import { parseJsonStrict } from './contracts/json';
import { apiFetch } from './api';

type Evidence = { clause: string; document: string; page?: number; source_path?: number[]; source_regions?: import('./PdfSourceViewer').PdfSourceRegion[]; chars: [number, number]; text: string; roles: string[] };
type ReferenceIssue = { clause: string; section?: string; term?: string; kind?: string; status: string };
type Claim = { claim_id: string; text: string; source_text?: string; verdict: string; retrieval_status: string; reason?: string;
  retrieval?: { method: string; candidate_count: number; candidate_truncated: boolean; provenance?: { reranker?: { model_id: string; model_revision: string; model_sha256: string; candidate_count: number; runtime?: { transformers?: string; torch?: string } } } }; closure_truncated?: boolean;
  reference_analysis?: { issues: ReferenceIssue[] };
  evidence: Evidence[]; model_analysis?: { status: string; reason?: string; signals?: { support: { score: number }; nli: { scores: Record<string, number> } } };
  structured_analysis?: { diagnostic: { diagnostic_verdict: string; reason?: string; conditioned_analysis?: { denied_example?: { facts: Record<string, unknown> } | null } } } };
type Result = { snapshot_id: string; answer_verdict: string; claims: Claim[]; dependencies?: { method: string; coverage_verified: boolean; claims: Array<{
  claim_id: string; action: string | null; clauses: string[]; rules: string[]; retrieval_status: string;
  retrieval_complete: boolean; closure_complete: boolean; reference_links_verified: boolean; coverage_verified: boolean;
}> } };

export default function SnapshotAnswerReview({ snapshot, rules, answer, action, indexPath, onViewPdf }: {
  snapshot: object | null; rules: object | null; answer: string; action: string; indexPath: string;
  onViewPdf: (target: PdfTarget) => void;
}) {
  const [includeModels, setIncludeModels] = useState(false);
  const [bindings, setBindings] = useState('[]');
  const [context, setContext] = useState('{}');
  const [asOf, setAsOf] = useState('');
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const requestId = useRef(0);

  useEffect(() => { requestId.current += 1; setResult(null); setError(''); setBusy(false); }, [snapshot, rules, answer, action, indexPath, includeModels, bindings, context, asOf]);

  async function review() {
    if (!snapshot || !rules || !answer.trim()) return;
    const current = ++requestId.current;
    setBusy(true); setError(''); setResult(null);
    try {
      const parsedBindings = parseJsonStrict(bindings);
      const parsedContext = parseJsonStrict(context);
      if (!Array.isArray(parsedBindings)) throw new Error('Claim bindings must be a JSON array.');
      if (typeof parsedContext !== 'object' || parsedContext === null || Array.isArray(parsedContext)) throw new Error('Customer context must be a JSON object.');
      const response = await apiFetch('/v1/snapshot-review', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, answer, action: action.trim() || null,
          index_path: indexPath.trim() || null, include_models: includeModels,
          bindings: parsedBindings, customer_context: parsedContext, as_of: asOf || null }) });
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
    <details className="structured-bindings"><summary>Optional structured claim bindings</summary><p className="sub">Supply exact provisional claim text, a structured claim, and a required-facts registry. Bindings are caller-provided and require review.</p>
      <label htmlFor="snapshot-bindings">CLAIM BINDINGS JSON</label><textarea id="snapshot-bindings" value={bindings} disabled={busy} onChange={event => setBindings(event.target.value)} rows={6} />
      <label htmlFor="snapshot-context">CUSTOMER CONTEXT JSON</label><textarea id="snapshot-context" value={context} disabled={busy} onChange={event => setContext(event.target.value)} rows={3} />
      <label htmlFor="snapshot-asof">POLICY AS-OF DATE</label><input id="snapshot-asof" type="date" value={asOf} disabled={busy} onChange={event => setAsOf(event.target.value)} />
    </details>
    <label className="checkbox-toggle"><input type="checkbox" checked={includeModels} disabled={busy} onChange={event => setIncludeModels(event.target.checked)} /> Include experimental model observations</label>
    <button type="button" onClick={review} disabled={!snapshot || !rules || !answer.trim() || busy}>{busy ? 'Inspecting…' : 'Review snapshot evidence'}</button>
    {error && <p className="error" role="alert">{error}</p>}
    <div aria-live="polite">{result && <><p className="label">{result.answer_verdict.replaceAll('_', ' ')} · DRAFT SNAPSHOT</p>
      {result.dependencies && <section className="evidence"><span>CANDIDATE POLICY DEPENDENCIES · NOT VERIFIED FOR COVERAGE</span><p className="sub">Captured from {result.dependencies.method}; use this record for review and future drift checks. It does not establish that every governing clause was retrieved.</p>{result.dependencies.claims.map(item => <p className="sub" key={item.claim_id}><strong>{item.claim_id}{item.action && ` · ${item.action}`}</strong> · {item.clauses.length} clauses · {item.rules.length} rules · retrieval {item.retrieval_complete ? 'complete' : item.retrieval_status} · closure {item.closure_complete ? 'complete' : 'truncated'} · reference coverage unverified</p>)}</section>}
      {result.claims.map(claim => <div key={claim.claim_id}><p><strong>{claim.claim_id} · {claim.verdict}</strong> — {claim.text}</p>{claim.source_text && claim.source_text !== claim.text && <p className="sub">Source wording: “{claim.source_text}”</p>}
        <p className="sub">Retrieval: {claim.retrieval_status}{claim.retrieval && ` · ${claim.retrieval.method} · ${claim.retrieval.candidate_count} candidates`}</p>
        {claim.retrieval?.provenance?.reranker && <p className="sub">Reranked with {claim.retrieval.provenance.reranker.model_id} @ {claim.retrieval.provenance.reranker.model_revision} · {claim.retrieval.provenance.reranker.candidate_count} candidates · Transformers {claim.retrieval.provenance.reranker.runtime?.transformers} · PyTorch {claim.retrieval.provenance.reranker.runtime?.torch} · <code>{claim.retrieval.provenance.reranker.model_sha256}</code></p>}
        {claim.reason && <p className="sub">{claim.reason}</p>}{(claim.retrieval?.candidate_truncated || claim.closure_truncated) && <p className="error">Candidate retrieval or rule closure was truncated.</p>}
        {claim.reference_analysis?.issues.map((issue, index) => <p className="error" key={`${issue.clause}-${issue.section ?? issue.term}-${index}`}>{issue.section ? `Reference to section ${issue.section}` : `Reference to defined term “${issue.term}”`} is {issue.status} in {issue.clause}.</p>)}
        {claim.structured_analysis && <div className="evidence"><span>STRUCTURED DIAGNOSTIC · UNREVIEWED BINDING</span><p>Candidate: {claim.structured_analysis.diagnostic.diagnostic_verdict.replaceAll('_', ' ')}</p>{claim.structured_analysis.diagnostic.reason && <p className="sub">{claim.structured_analysis.diagnostic.reason}</p>}{claim.structured_analysis.diagnostic.conditioned_analysis?.denied_example && <><p className="sub">Example denied scenario:</p><pre>{JSON.stringify(claim.structured_analysis.diagnostic.conditioned_analysis.denied_example.facts, null, 2)}</pre></>}</div>}
        {claim.evidence.map(item => <div className="evidence" key={item.clause}><span>{item.document}{item.page != null && ` · page ${item.page}`}{item.source_path && ` · structural path ${item.source_path.join('/')}`} · {item.roles.join(', ')} · characters {item.chars[0]}–{item.chars[1]}</span><blockquote>{item.text}</blockquote>{item.page != null && <button type="button" onClick={() => onViewPdf({ document: item.document, page: item.page!, sourceRegions: item.source_regions, evidenceText: item.text })}>View source page</button>}</div>)}
        {claim.model_analysis && <p className="sub">Model analysis: {claim.model_analysis.status}{claim.model_analysis.reason && ` · ${claim.model_analysis.reason}`}{claim.model_analysis.signals && ` · support ${claim.model_analysis.signals.support.score.toFixed(4)} · contradiction ${claim.model_analysis.signals.nli.scores.contradiction.toFixed(4)}`}</p>}
      </div>)}</>}</div>
    <p className="disclaimer">Evidence and model scores are review candidates, not approved policy or a claim verdict.</p>
  </section>;
}

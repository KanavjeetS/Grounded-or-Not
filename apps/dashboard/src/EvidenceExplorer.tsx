import React, { lazy, Suspense, useRef, useState } from 'react';
import ActionAnalyzer from './ActionAnalyzer';
import SnapshotAnswerReview from './SnapshotAnswerReview';
import { parseJsonStrict } from './contracts/json';
import type { PdfTarget } from './PdfSourceViewer';
import type { PdfSourceRegion } from './PdfSourceViewer';
import { apiFetch } from './api';

const PdfSourceViewer = lazy(() => import('./PdfSourceViewer'));

type ReferenceLink = {
  clause: string;
  target: string;
  kind?: string;
  term?: string;
  section?: string;
  chars: [number, number];
  definition_chars?: [number, number];
  followed: boolean;
};

type Closure = {
  snapshot_status: string;
  truncated: boolean;
  reference_analysis?: {
    links?: ReferenceLink[];
    issues: {
      clause: string;
      section?: string;
      term?: string;
      kind?: string;
      status: string;
      chars?: [number, number];
      candidates?: string[];
      candidate_definition_chars?: { clause: string; chars: [number, number] }[];
    }[];
  };
  evidence: { clause: string; document: string; page?: number; source_path?: number[]; source_regions?: PdfSourceRegion[]; chars: [number, number]; text: string; roles: string[]; rules: string[]; source_coverage_review?: { disposition: string; rationale: string; status: string; reviewers: string[]; review_record_complete: boolean } | null }[];
};

function spanExcerpt(
  evidence: Closure['evidence'][number] | undefined,
  span: [number, number] | undefined,
): string | undefined {
  if (!evidence || !span || span[0] < evidence.chars[0] || span[1] > evidence.chars[1] || span[0] >= span[1]) {
    return undefined;
  }
  return Array.from(evidence.text).slice(span[0] - evidence.chars[0], span[1] - evidence.chars[0]).join('');
}

type SearchSummary = {
  retrieval: 'qdrant-edge-bm25' | 'sqlite-fts5-bm25' | 'qwen3-embedding-local' | 'hybrid-rrf';
  match_count: number;
  candidate_truncated: boolean;
  retrieval_provenance?: { reranker?: { model_id: string; model_revision: string; model_sha256: string; candidate_count: number; runtime?: { transformers?: string; torch?: string } } };
  candidates: { clause: string; score: number; retrieval_score?: number; reranker_score?: number }[];
};

export default function EvidenceExplorer({ answer }: { answer: string }) {
  const [snapshot, setSnapshot] = useState<object | null>(null);
  const [rules, setRules] = useState<object | null>(null);
  const [action, setAction] = useState('');
  const [clause, setClause] = useState('');
  const [searchMode, setSearchMode] = useState(false);
  const [indexPath, setIndexPath] = useState('');
  const [query, setQuery] = useState('');
  const [searchSummary, setSearchSummary] = useState<SearchSummary | null>(null);
  const [result, setResult] = useState<Closure | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [pdfTarget, setPdfTarget] = useState<PdfTarget | null>(null);
  const requestId = useRef(0);
  const snapshotReadId = useRef(0);
  const rulesReadId = useRef(0);

  async function readFile(file: File | undefined, setValue: (value: object | null) => void, readId: React.MutableRefObject<number>) {
    const currentRead = ++readId.current;
    requestId.current += 1;
    setBusy(false);
    setValue(null);
    setResult(null);
    setSearchSummary(null);
    setPdfTarget(null);
    setError('');
    if (!file) return;
    try {
      const parsed = parseJsonStrict(await file.text());
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error('Choose a JSON object.');
      if (currentRead === readId.current) setValue(parsed);
    } catch (cause) {
      if (currentRead === readId.current) setError(cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name} as a JSON object.`);
    }
  }

  async function inspect(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules) return;
    setError('');
    setResult(null);
    setSearchSummary(null);
    setBusy(true);
    const currentRequest = ++requestId.current;
    try {
      const response = await apiFetch(searchMode ? '/v1/search' : '/v1/evidence', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(searchMode
          ? { snapshot, rules, index_path: indexPath.trim(), query: query.trim(), action: action.trim() || null }
          : { snapshot, rules, action: action.trim() || null, clause_ids: clause.trim() ? [clause.trim()] : [] }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'The evidence request is invalid.');
      if (currentRequest !== requestId.current) return;
      if (searchMode) {
        setSearchSummary(body);
        setResult(body.closure);
      } else {
        setResult(body);
      }
    } catch (cause) {
      if (currentRequest === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to inspect evidence.');
    } finally {
      if (currentRequest === requestId.current) setBusy(false);
    }
  }

  return <section className="card explorer"><p className="eyebrow">POLICY STUDIO · DRAFT</p><h2>Inspect linked evidence</h2>
    <p className="sub">Load a draft snapshot and proposed rules to see the clauses connected to an action or seed clause.</p>
    <div className="explorer-grid"><form onSubmit={inspect}>
      <label htmlFor="snapshot-file">DRAFT SNAPSHOT JSON</label><input id="snapshot-file" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], setSnapshot, snapshotReadId)} required />
      <label htmlFor="rules-file">RULES JSON</label><input id="rules-file" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], setRules, rulesReadId)} required />
      <label className="checkbox-toggle search-toggle"><input type="checkbox" checked={searchMode} disabled={busy} onChange={event => { setSearchMode(event.target.checked); setResult(null); setSearchSummary(null); }} /> Search a local candidate index</label>
      {searchMode && <><label htmlFor="index-path">LOCAL INDEX DIRECTORY</label><input id="index-path" value={indexPath} disabled={busy} onChange={event => { setIndexPath(event.target.value); setResult(null); }} required /><label htmlFor="search-query">SEARCH TEXT</label><input id="search-query" value={query} disabled={busy} onChange={event => { setQuery(event.target.value); setResult(null); }} required /></>}
      <label htmlFor="action">POLICY ACTION</label><input id="action" placeholder="e.g. receive_refund" value={action} disabled={busy} onChange={event => { setAction(event.target.value); setResult(null); }} />
      {!searchMode && <><label htmlFor="clause">SEED CLAUSE ID (OPTIONAL)</label><input id="clause" value={clause} disabled={busy} onChange={event => { setClause(event.target.value); setResult(null); }} /></>}
      <button disabled={!snapshot || !rules || (searchMode ? !indexPath.trim() || !query.trim() : !action.trim() && !clause.trim()) || busy}>{busy ? 'Inspecting…' : 'Inspect evidence'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <>{searchSummary && <><p className="sub">{searchSummary.match_count} candidates via {searchSummary.retrieval}{searchSummary.candidate_truncated ? ' · candidate limit reached' : ''}. Results are candidates for review.</p>{searchSummary.retrieval_provenance?.reranker && <p className="sub">Reranked with {searchSummary.retrieval_provenance.reranker.model_id} @ {searchSummary.retrieval_provenance.reranker.model_revision} · {searchSummary.retrieval_provenance.reranker.candidate_count} candidates · Transformers {searchSummary.retrieval_provenance.reranker.runtime?.transformers} · PyTorch {searchSummary.retrieval_provenance.reranker.runtime?.torch} · <code>{searchSummary.retrieval_provenance.reranker.model_sha256}</code></p>}<ol className="candidate-list">{searchSummary.candidates.map(item => <li key={item.clause}>{item.clause} · {item.reranker_score != null ? `reranker ${item.reranker_score.toFixed(6)} · retrieval ${item.retrieval_score?.toFixed(6)}` : `score ${item.score.toFixed(6)}`}</li>)}</ol></>}<p className="label">{result.evidence.length} LINKED CLAUSES · {result.snapshot_status.toUpperCase()}</p>
      {result.truncated && <p className="error">Some policy links extend beyond the traversal limit.</p>}
      {result.reference_analysis?.links && result.reference_analysis.links.length > 0 && <div className="evidence"><span>UNREVIEWED SOURCE LINKS</span>{result.reference_analysis.links.map((link, index) => {
        const source = result.evidence.find(item => item.clause === link.clause);
        const target = result.evidence.find(item => item.clause === link.target);
        const occurrence = spanExcerpt(source, link.chars);
        const definition = spanExcerpt(target, link.definition_chars);
        return <p className="sub" key={`${link.clause}-${link.target}-${link.chars.join('-')}-${index}`}>
          {link.kind === 'definition' ? <>Defined term “{link.term}”</> : <>Section reference {link.section}</>}
          {occurrence && <> · use “{occurrence}”</>} · {link.clause} characters {link.chars[0]}–{link.chars[1]}
          {link.kind === 'definition' && <> · definition{definition ? ` “${definition}”` : ''} in {link.target}{link.definition_chars && ` characters ${link.definition_chars[0]}–${link.definition_chars[1]}`}</>}
          {link.kind !== 'definition' && <> · target {link.target}</>}
          {link.followed ? ' · followed in this traversal' : ' · not followed within the traversal limit'}
        </p>;
      })}</div>}
      {result.reference_analysis?.issues.map((issue, index) => {
        const source = result.evidence.find(item => item.clause === issue.clause);
        const occurrence = spanExcerpt(source, issue.chars);
        return <div className="error" key={`${issue.clause}-${issue.section ?? issue.term}-${index}`}>
          <p>{issue.section ? `Reference to section ${issue.section}` : `Reference to defined term “${issue.term}”`} is {issue.status} in {issue.clause}{occurrence && ` at “${occurrence}”`}.</p>
          {issue.candidate_definition_chars?.map(candidate => {
            const target = result.evidence.find(item => item.clause === candidate.clause);
            const definition = spanExcerpt(target, candidate.chars);
            return <p className="foot" key={`${candidate.clause}-${candidate.chars.join('-')}`}>Candidate definition in {candidate.clause}{definition && `: “${definition}”`} · characters {candidate.chars[0]}–{candidate.chars[1]}</p>;
          })}
        </div>;
      })}
      {result.evidence.map(item => <div className="evidence" key={item.clause}><span>{item.document}{item.page != null && ` · page ${item.page}`}{item.source_path && ` · structural path ${item.source_path.join('/')}`} · {item.roles.join(', ')}</span><blockquote>{item.text}</blockquote><p className="foot">{item.clause}<br/>Characters {item.chars[0]}–{item.chars[1]}{item.rules.length > 0 && <> · {item.rules.join(', ')}</>}</p>{item.source_coverage_review ? <p className="foot">Owner review: {item.source_coverage_review.disposition.replaceAll('_', ' ')} · {item.source_coverage_review.status} · reviewers {item.source_coverage_review.reviewers.join(', ') || 'none'}{item.source_coverage_review.rationale && <> · {item.source_coverage_review.rationale}</>}{item.source_coverage_review.review_record_complete ? ' · complete disposition record' : ' · incomplete disposition record'}</p> : <p className="foot">Owner coverage review: missing</p>}{item.page != null && <button type="button" onClick={() => setPdfTarget({ document: item.document, page: item.page!, sourceRegions: item.source_regions, evidenceText: item.text })}>View source page</button>}</div>)}
    </> : <p className="sub">Linked clauses will appear here after inspection.</p>}</div></div>
    <p className="disclaimer">This view follows draft rule links and suggests explicit numbered references and defined-term links. Source coverage status reflects caller-supplied owner review records; it does not prove semantic policy coverage or authenticate reviewer identities. Reference parsing is incomplete and unreviewed; policy review and publication are still required.</p>
    <ActionAnalyzer snapshot={snapshot} rules={rules} onViewPdf={setPdfTarget} />
    <SnapshotAnswerReview snapshot={snapshot} rules={rules} answer={answer} action={action} indexPath={searchMode ? indexPath : ''} onViewPdf={setPdfTarget} />
    {pdfTarget && <Suspense fallback={<p className="sub">Loading PDF viewer…</p>}><PdfSourceViewer snapshot={snapshot} target={pdfTarget} /></Suspense>}
  </section>;
}

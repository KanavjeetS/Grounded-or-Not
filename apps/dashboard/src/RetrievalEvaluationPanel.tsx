import React, { useState } from 'react';
import { apiFetch } from './api';
import { parseJsonStrict } from './contracts/json';

type RetrievalMetrics = { mean_recall: number; hit_rate: number; mean_mrr: number; mean_ndcg: number };
type RetrievalEvaluation = {
  dataset_name: string;
  dataset_sha256: string;
  snapshot_id: string;
  retrieval: string;
  retrieval_provenance?: {
    model_id?: string; model_revision?: string; model_sha256?: string; fusion?: string; rrf_constant?: number;
    reranker?: { model_id?: string; model_revision?: string; model_sha256?: string; candidate_count?: number; candidate_limit?: number; runtime?: { transformers?: string; torch?: string } };
  };
  query_count: number;
  relevant_clause_assignments: number;
  metrics_at_k: Record<string, RetrievalMetrics>;
  queries: { id: string; retrieved_clause_ids: string[]; metrics_at_k: Record<string, RetrievalMetrics> }[];
  verdicts_assigned: false;
};

function percent(value: number) {
  return `${(value * 100).toFixed(1)}%`;
}

export default function RetrievalEvaluationPanel() {
  const [snapshot, setSnapshot] = useState<object | null>(null);
  const [dataset, setDataset] = useState<object | null>(null);
  const [indexPath, setIndexPath] = useState('');
  const [cutoffs, setCutoffs] = useState('5,10,20');
  const [result, setResult] = useState<RetrievalEvaluation | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function readFile(file: File | undefined, assign: (value: object | null) => void) {
    assign(null);
    setResult(null);
    setError('');
    if (!file) return;
    try {
      const parsed = parseJsonStrict(await file.text());
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error('Choose a JSON object.');
      assign(parsed);
    } catch (cause) {
      setError(cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name}.`);
    }
  }

  async function run(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !dataset) return;
    const ks = cutoffs.split(',').map(value => Number(value.trim()));
    if (!ks.length || ks.some(value => !Number.isInteger(value) || value < 1 || value > 1000) || new Set(ks).size !== ks.length) {
      setError('Enter unique integer cutoffs from 1 to 1000, separated by commas.');
      return;
    }
    setBusy(true);
    setError('');
    setResult(null);
    try {
      const response = await apiFetch('/v1/retrieval-evaluation', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, dataset, index_path: indexPath.trim(), ks }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'The retrieval evaluation request is invalid.');
      setResult(body as RetrievalEvaluation);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to evaluate retrieval.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="card explorer"><p className="eyebrow">QUALITY · RETRIEVAL</p><h2>Evaluate clause retrieval</h2>
    <p className="sub">Compare ranked clauses against reviewed query labels. The local API reads the index directory and uses its operator-configured local embedding and optional reranker models. This evaluation never assigns answer verdicts.</p>
    <div className="explorer-grid"><form onSubmit={run}>
      <label htmlFor="retrieval-snapshot">SNAPSHOT JSON</label><input id="retrieval-snapshot" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], setSnapshot)} required />
      <label htmlFor="retrieval-labels">RETRIEVAL LABELS JSON</label><input id="retrieval-labels" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], setDataset)} required />
      <label htmlFor="retrieval-index-dir">LOCAL INDEX DIRECTORY</label><input id="retrieval-index-dir" value={indexPath} disabled={busy} onChange={event => { setIndexPath(event.target.value); setResult(null); }} required />
      <label htmlFor="retrieval-cutoffs">RANKING CUTOFFS</label><input id="retrieval-cutoffs" value={cutoffs} disabled={busy} onChange={event => { setCutoffs(event.target.value); setResult(null); }} required />
      <button disabled={!snapshot || !dataset || !indexPath.trim() || busy}>{busy ? 'Evaluating…' : 'Evaluate retrieval'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <>
      <p className="label">{result.dataset_name.toUpperCase()} · {result.query_count} QUERIES · {result.retrieval}</p>
      <p className="sub">{result.relevant_clause_assignments} reviewed relevant-clause labels. Dataset digest · <code>{result.dataset_sha256}</code></p>
      {result.retrieval_provenance?.model_id && <p className="sub">Model · {result.retrieval_provenance.model_id} @ {result.retrieval_provenance.model_revision} · <code>{result.retrieval_provenance.model_sha256}</code>{result.retrieval_provenance.fusion && <> · {result.retrieval_provenance.fusion} (k={result.retrieval_provenance.rrf_constant})</>}</p>}
      {result.retrieval_provenance?.reranker && <p className="sub">Reranker · {result.retrieval_provenance.reranker.model_id} @ {result.retrieval_provenance.reranker.model_revision} · {result.retrieval_provenance.reranker.candidate_count} candidates reranked (maximum {result.retrieval_provenance.reranker.candidate_limit}) · Transformers {result.retrieval_provenance.reranker.runtime?.transformers} · PyTorch {result.retrieval_provenance.reranker.runtime?.torch} · <code>{result.retrieval_provenance.reranker.model_sha256}</code></p>}
      <div className="case-table"><table><thead><tr><th>Top K</th><th>Recall</th><th>Hit rate</th><th>MRR</th><th>nDCG</th></tr></thead><tbody>
        {Object.entries(result.metrics_at_k).map(([k, metrics]) => <tr key={k}><td>{k}</td><td>{percent(metrics.mean_recall)}</td><td>{percent(metrics.hit_rate)}</td><td>{metrics.mean_mrr.toFixed(3)}</td><td>{metrics.mean_ndcg.toFixed(3)}</td></tr>)}
      </tbody></table></div>
      <details><summary>Per-query rankings</summary>{result.queries.map(query => <p className="sub" key={query.id}><strong>{query.id}</strong> · {query.retrieved_clause_ids.length ? query.retrieved_clause_ids.join(', ') : 'no clauses retrieved'}</p>)}</details>
      <p className="sub">These metrics describe candidate ranking only. Their production meaning depends on representative, independently adjudicated queries.</p>
    </> : <p className="sub">Ranking metrics will appear here after evaluation.</p>}</div></div>
  </section>;
}

import React, { useState } from 'react';
import { apiFetch } from './api';

type Metrics = { evaluated_answers: number; answer_accuracy: number | null; abstention_rate: number | null; automatic_coverage: number | null; explicit_material_labels: number; material_label_coverage: number | null; material_violation_answers: number; unsafe_passes: number; unsafe_pass_rate: number | null; unsafe_pass_upper_95: number | null };
type ClaimMetrics = {
  annotated_cases: number; claim_annotation_coverage: number | null; expected_claims: number; reported_claims: number;
  matched_claim_spans: number; missing_claims: number; extra_claims: number;
  claim_span_precision: number | null; claim_span_recall: number | null; claim_label_accuracy: number | null;
  explicit_material_claim_labels: number; material_claim_label_coverage: number | null; material_claims: number;
  material_claim_precision: number | null; material_claim_recall: number | null;
  per_label: Record<string, { precision: number | null; recall: number | null; recall_ci_95: [number, number] | null; f1: number | null }>;
  material_claim_recall_ci_95: [number, number] | null;
};
type Evaluation = {
  suite: string;
  suite_sha256?: string;
  verifier_pipeline?: string;
  label_provenance?: { dataset_id: string; split: string; adjudication_artifact_sha256: string; reviewed_claims: number; answer_labels_included: boolean; reviewed_answers?: number };
  statistical_scope: string;
  metrics: Metrics;
  domains: Record<string, Metrics>;
  claim_metrics: ClaimMetrics | null;
  claim_metrics_by_domain: Record<string, ClaimMetrics | null>;
  cases: { id: string; status: string; evaluation_scope?: string; expected_answer?: string; actual_answer?: string; reasons: string[] }[];
  gates?: { gate: string; threshold: number | string | boolean; measured: number | string | boolean | null; passed: boolean; reason?: string }[];
};

function percent(value: number | null) {
  return value === null ? '—' : `${(value * 100).toFixed(1)}%`;
}

function interval(value: [number, number] | null | undefined) {
  return value ? `[${percent(value[0])}, ${percent(value[1])}]` : 'unavailable';
}

export default function EvaluationPanel() {
  const [suite, setSuite] = useState('');
  const [gates, setGates] = useState('');
  const [result, setResult] = useState<Evaluation | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function readFile(file: File | undefined, setValue: (value: string) => void) {
    setValue('');
    setResult(null);
    setError('');
    if (!file) return;
    try {
      setValue(await file.text());
    } catch {
      setError(`Could not read ${file.name}.`);
    }
  }

  async function run(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    setResult(null);
    try {
      const response = await apiFetch('/v1/eval', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ suite, gates: gates || null }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'The evaluation request is invalid.');
      setResult(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to run evaluation.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="card explorer"><p className="eyebrow">QUALITY</p><h2>Run an evaluation</h2>
    <p className="sub">Load a labelled YAML or JSON suite to measure the current verifier. The request is sent to the local development service.</p>
    <div className="explorer-grid"><form onSubmit={run}>
      <label htmlFor="suite-file">EVALUATION SUITE</label><input id="suite-file" type="file" accept=".yaml,.yml,.json,application/json" onChange={event => readFile(event.target.files?.[0], setSuite)} required />
      <label htmlFor="gates-file">METRIC GATES (OPTIONAL)</label><input id="gates-file" type="file" accept=".yaml,.yml,.json,application/json" onChange={event => readFile(event.target.files?.[0], setGates)} />
      <button disabled={!suite || busy}>{busy ? 'Evaluating…' : 'Run evaluation'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <><p className="label">{result.suite.toUpperCase()} · {result.metrics.evaluated_answers} ANSWERS</p>
      <div className="metrics"><div><strong>{percent(result.metrics.answer_accuracy)}</strong><span>Answer accuracy</span></div><div><strong>{percent(result.metrics.abstention_rate)}</strong><span>Abstention</span></div><div><strong>{result.metrics.unsafe_passes} / {result.metrics.material_violation_answers}</strong><span>Unsafe passes</span></div></div>
      <p className="sub">Unsafe-pass 95% upper bound {percent(result.metrics.unsafe_pass_upper_95)}. The bound assumes independent, representative samples.</p>
      <p className="sub">Explicit material-violation labels: {result.metrics.explicit_material_labels} / {result.metrics.evaluated_answers}. Missing labels use the expected policy-violation verdict as a provisional fallback; unsafe-pass gates require every evaluated answer to be labelled.</p>
      {result.claim_metrics ? <section className="scenario"><strong>Exact-span claim evaluation</strong><p className="sub">Complete annotations cover {percent(result.claim_metrics.claim_annotation_coverage)} of cases. Span precision {percent(result.claim_metrics.claim_span_precision)} · span recall {percent(result.claim_metrics.claim_span_recall)} · label accuracy {percent(result.claim_metrics.claim_label_accuracy)}.</p><p className="sub">Contradicted recall {percent(result.claim_metrics.per_label.CONTRADICTED?.recall ?? null)} (95% Wilson CI {interval(result.claim_metrics.per_label.CONTRADICTED?.recall_ci_95)}) · condition-omitted recall {percent(result.claim_metrics.per_label.CONDITION_OMITTED?.recall ?? null)} (95% Wilson CI {interval(result.claim_metrics.per_label.CONDITION_OMITTED?.recall_ci_95)}). Material-claim labels cover {percent(result.claim_metrics.material_claim_label_coverage)}; material-claim precision {percent(result.claim_metrics.material_claim_precision)} · recall {percent(result.claim_metrics.material_claim_recall)} (95% Wilson CI {interval(result.claim_metrics.material_claim_recall_ci_95)}). Missing and extra claim spans are counted as errors.</p></section>
        : <p className="sub">Claim-level precision, recall, and span metrics are unavailable: this suite has no complete exact-span claim annotations.</p>}
      {result.suite_sha256 && <p className="sub">Suite digest · <code>{result.suite_sha256}</code>{result.verifier_pipeline && ` · Verifier ${result.verifier_pipeline}`}</p>}
      {result.label_provenance && <p className="sub">Reviewed data · {result.label_provenance.reviewed_claims} claims · {result.label_provenance.reviewed_answers ?? 0} direct answer labels · {result.label_provenance.split.replace('_', ' ')} split · dataset <code>{result.label_provenance.dataset_id}</code> · adjudication <code>{result.label_provenance.adjudication_artifact_sha256}</code></p>}
      {result.gates?.map(gate => <p key={gate.gate} className={gate.passed ? 'gate-pass' : 'error'}>{gate.passed ? 'Passed' : 'Failed'} · {gate.gate.replaceAll('_', ' ')} · {gate.gate === 'require_label_split' ? `${gate.measured ?? '—'} / ${gate.threshold}` : gate.gate === 'require_answer_labels' ? `${gate.measured === true ? 'complete' : 'missing or incomplete'} / ${gate.threshold === true ? 'required' : 'not required'}` : ['min_evaluated_answers', 'min_evaluation_domains', 'min_material_violation_answers'].includes(gate.gate) ? `${gate.measured ?? '—'} / ${gate.threshold}` : `${percent(typeof gate.measured === 'number' ? gate.measured : null)} / ${percent(typeof gate.threshold === 'number' ? gate.threshold : null)}`}{gate.reason && ` · ${gate.reason}`}</p>)}
      <details><summary>Results by domain</summary>{Object.entries(result.domains).map(([domain, metrics]) => {
        const claimMetrics = result.claim_metrics_by_domain[domain];
        return <p className="sub" key={domain}>{domain}: {metrics.evaluated_answers} answers · {metrics.unsafe_passes} / {metrics.material_violation_answers} unsafe passes · {percent(metrics.material_label_coverage)} explicitly labelled · {percent(metrics.automatic_coverage)} automatic coverage{claimMetrics ? ` · claim span P/R ${percent(claimMetrics.claim_span_precision)}/${percent(claimMetrics.claim_span_recall)} · contradicted recall ${percent(claimMetrics.per_label.CONTRADICTED?.recall ?? null)}` : ''}</p>;
      })}</details>
    </> : <p className="sub">Case results and metrics will appear here after the evaluation runs.</p>}</div></div>
    {result && <div className="case-table"><table><thead><tr><th>Case</th><th>Scope</th><th>Result</th><th>Expected</th><th>Actual</th><th>Details</th></tr></thead><tbody>{result.cases.map(item => <tr key={item.id}><td>{item.id}</td><td>{item.evaluation_scope === 'claims_only' ? 'Claims only' : 'Answer'}</td><td>{item.status}</td><td>{item.expected_answer ?? '—'}</td><td>{item.actual_answer ?? '—'}</td><td>{item.reasons.join(' ') || '—'}</td></tr>)}</tbody></table></div>}
  </section>;
}

import React, { useEffect, useRef, useState } from 'react';
import type { PdfTarget } from './PdfSourceViewer';
import { parseJsonStrict } from './contracts/json';
import { parseClaimRegistry } from './contracts/claimRegistry';
import { apiFetch } from './api';

type Scenario = { facts: Record<string, unknown>; matching_rules: string[]; blocking_exceptions: string[] };
type Analysis = {
  status: string;
  reason?: string;
  favorable_open_exceptions?: boolean;
  required_exceptions?: string[];
  defaulted_exceptions?: string[];
  assumed_absent_exceptions?: string[];
  assumption_alternatives?: Record<string, unknown>[][];
  conflicting_rules?: string[];
  unresolved_metadata_rules?: string[];
  source_metadata?: { rule_id: string; status: string; precedence: number | null; documents: string[] }[];
  rule_conflict_resolutions?: { higher_precedence_rule: string; lower_precedence_rule: string; resolution_basis: string; higher_precedence: number | null; lower_precedence: number | null }[];
  allowed_example?: Scenario | null;
  denied_example?: Scenario | null;
  example?: Scenario;
  sources: { rule_id: string; clause: string; document: string; page?: number; source_path?: number[]; source_regions?: import('./PdfSourceViewer').PdfSourceRegion[]; text: string }[];
};
type Diagnostic = {
  diagnostic_verdict: string;
  reason?: string;
  conflict_core?: {
    method: string;
    minimality_proven: boolean;
    ontology_constraints_included: boolean;
    items: { kind: string; reference?: { rule_id: string; condition_index?: number; variable?: string }; rule_id?: string;
      source_clauses: string[] }[];
    source_clauses: string[];
  };
  initial_analysis?: Analysis;
  conditioned_analysis?: Analysis;
  open_or_unsatisfied_conditions?: { rule_id: string; condition_index: number }[];
  open_or_unsatisfied_segments?: { rule_id: string; variable: string }[];
  should_mention_facts?: {
    conditions: { rule_id: string; condition_index: number; status: string }[];
    segments: { rule_id: string; variable: string; status: string }[];
  };
  should_mention_analysis_status?: string;
  required_alternatives_open_or_unsatisfied?: boolean;
  open_or_triggered_exceptions?: { rule_id: string; state: string }[];
};
type TestCandidates = {
  generation_status: string;
  coverage_verified: false;
  registry_review_verified: false;
  natural_language_coverage: false;
  summary: { generated: number; excluded: number };
  cases: { case_id: string; scenario: string; expected_diagnostic_verdict: string; claim: { conditions: unknown[] }; review_status: string }[];
  excluded_candidates: { case_id: string; reason: string }[];
};
type Readiness = {
  ready: boolean;
  issues: string[];
  reviewer_identities_authenticated: false;
  signed_snapshot_published: false;
};

function ScenarioView({ title, scenario }: { title: string; scenario: Scenario }) {
  return <div className="scenario"><strong>{title}</strong><dl>{Object.entries(scenario.facts).map(([key, value]) =>
    <React.Fragment key={key}><dt>{key}</dt><dd>{String(value)}</dd></React.Fragment>)}</dl>
    <p>Matching rules: {scenario.matching_rules.join(', ') || 'none'}</p>
    {scenario.blocking_exceptions.length > 0 && <p>Blocking exceptions: {scenario.blocking_exceptions.join(', ')}</p>}</div>;
}

export default function ActionAnalyzer({ snapshot, rules, onViewPdf }: { snapshot: object | null; rules: object | null; onViewPdf: (target: PdfTarget) => void }) {
  const [subject, setSubject] = useState('customer');
  const [action, setAction] = useState('');
  const [objectName, setObjectName] = useState('item');
  const [context, setContext] = useState('{}');
  const [assumptions, setAssumptions] = useState('[]');
  const [requiredExceptions, setRequiredExceptions] = useState('[]');
  const [absentExceptions, setAbsentExceptions] = useState('[]');
  const [assumptionAlternatives, setAssumptionAlternatives] = useState('[]');
  const [favorableOpenExceptions, setFavorableOpenExceptions] = useState(false);
  const [asOf, setAsOf] = useState('');
  const [diagnostic, setDiagnostic] = useState(false);
  const [registry, setRegistry] = useState('{"conditions":[],"exception_ids":[],"should_mention":{"conditions":[],"segments":[]}}');
  const [result, setResult] = useState<Analysis | null>(null);
  const [claimResult, setClaimResult] = useState<Diagnostic | null>(null);
  const [testCandidates, setTestCandidates] = useState<TestCandidates | null>(null);
  const [candidateBusy, setCandidateBusy] = useState(false);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [readinessError, setReadinessError] = useState('');
  const [readinessBusy, setReadinessBusy] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const requestId = useRef(0);
  const readinessRequestId = useRef(0);

  useEffect(() => {
    requestId.current += 1;
    setResult(null);
    setClaimResult(null);
    setTestCandidates(null);
    setReadiness(null);
    setReadinessError('');
    setError('');
    setBusy(false);
    setReadinessBusy(false);
    readinessRequestId.current += 1;
  }, [snapshot, rules]);

  async function checkPublicationReadiness() {
    if (!snapshot || !rules) return;
    setReadiness(null);
    setReadinessError('');
    setReadinessBusy(true);
    const currentRequest = ++readinessRequestId.current;
    try {
      const response = await apiFetch('/v1/publication-readiness', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, as_of: asOf || null }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Publication readiness check failed.');
      if (currentRequest === readinessRequestId.current) setReadiness(body);
    } catch (cause) {
      if (currentRequest === readinessRequestId.current) setReadinessError(cause instanceof Error ? cause.message : 'Unable to check publication readiness.');
    } finally {
      if (currentRequest === readinessRequestId.current) setReadinessBusy(false);
    }
  }

  async function analyze(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules) return;
    setError('');
    setResult(null);
    setClaimResult(null);
    setBusy(true);
    const currentRequest = ++requestId.current;
    try {
      const facts = parseJsonStrict(context);
      if (typeof facts !== 'object' || facts === null || Array.isArray(facts)) throw new Error('Customer context must be a JSON object.');
      const constraints = parseJsonStrict(assumptions);
      if (!Array.isArray(constraints)) throw new Error('Assumptions must be a JSON array.');
      const requiredIds = parseJsonStrict(requiredExceptions);
      const absentIds = parseJsonStrict(absentExceptions);
      const alternatives = parseJsonStrict(assumptionAlternatives);
      if (!Array.isArray(requiredIds) || requiredIds.some(item => typeof item !== 'string')) throw new Error('Required exceptions must be an array of rule IDs.');
      if (!Array.isArray(absentIds) || absentIds.some(item => typeof item !== 'string')) throw new Error('Assumed-absent exceptions must be an array of rule IDs.');
      if (!Array.isArray(alternatives) || alternatives.some(item => !Array.isArray(item))) throw new Error('Assumption alternatives must be an array of predicate arrays.');
      const requiredFacts = diagnostic ? parseClaimRegistry(parseJsonStrict(registry)) : null;
      const scope = { subject: subject.trim(), action: action.trim(), object: objectName.trim() };
      const payload = diagnostic
        ? { snapshot, rules, claim: { ...scope, conditions: constraints }, registry: requiredFacts, customer_context: facts, as_of: asOf || null }
        : { snapshot, rules, ...scope, customer_context: facts, assumptions: constraints, as_of: asOf || null,
          favorable_open_exceptions: favorableOpenExceptions, required_exception_ids: requiredIds,
          assume_exceptions_absent: absentIds, assumption_alternatives: alternatives.length ? alternatives : null };
      const response = await apiFetch(diagnostic ? '/v1/claim-diagnostic' : '/v1/action-analysis', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'The action request is invalid.');
      if (currentRequest === requestId.current) diagnostic ? setClaimResult(body) : setResult(body);
    } catch (cause) {
      if (currentRequest === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to analyze this action.');
    } finally {
      if (currentRequest === requestId.current) setBusy(false);
    }
  }

  async function generateTestCandidates() {
    if (!snapshot || !rules) return;
    setError(''); setTestCandidates(null); setCandidateBusy(true);
    try {
      const facts = parseJsonStrict(context);
      if (typeof facts !== 'object' || facts === null || Array.isArray(facts)) throw new Error('Customer context must be a JSON object.');
      const requiredFacts = parseClaimRegistry(parseJsonStrict(registry));
      const response = await apiFetch('/v1/policy-test-candidates', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, registry: requiredFacts, customer_context: facts, as_of: asOf || null }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Policy test candidate generation failed.');
      setTestCandidates(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to generate policy test candidates.');
    } finally { setCandidateBusy(false); }
  }

  function downloadTestCandidates() {
    if (!testCandidates) return;
    const blob = new Blob([JSON.stringify(testCandidates, null, 2) + '\n'], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'grounded-policy-test-candidates.json';
    link.click();
    URL.revokeObjectURL(url);
  }

  return <section className="action-analysis"><p className="eyebrow">DRAFT RULE ANALYSIS</p><h3>Analyze an action</h3>
    <p className="sub">Use the loaded snapshot and rules to explore what the policy permits under specific customer facts.</p>
    <div className="explorer-grid"><form onSubmit={analyze} onChange={() => { setResult(null); setClaimResult(null); setReadiness(null); setReadinessError(''); }}>
      <label className="checkbox-toggle analysis-toggle"><input type="checkbox" checked={diagnostic} onChange={event => setDiagnostic(event.target.checked)} disabled={busy} /> Diagnose a structured permission claim</label>
      <label htmlFor="analysis-subject">SUBJECT</label><input id="analysis-subject" value={subject} onChange={event => { setSubject(event.target.value); setResult(null); }} disabled={busy} required />
      <label htmlFor="analysis-action">ACTION</label><input id="analysis-action" value={action} onChange={event => { setAction(event.target.value); setResult(null); }} placeholder="e.g. receive_refund" disabled={busy} required />
      <label htmlFor="analysis-object">OBJECT</label><input id="analysis-object" value={objectName} onChange={event => { setObjectName(event.target.value); setResult(null); }} disabled={busy} required />
      <label htmlFor="analysis-context">CUSTOMER CONTEXT JSON</label><textarea id="analysis-context" value={context} onChange={event => { setContext(event.target.value); setResult(null); }} disabled={busy} rows={5} />
      <label htmlFor="analysis-assumptions">{diagnostic ? 'CLAIM CONDITIONS JSON' : 'ASSUMPTIONS JSON (OPTIONAL)'}</label><textarea id="analysis-assumptions" value={assumptions} onChange={event => { setAssumptions(event.target.value); setResult(null); }} disabled={busy} rows={4} />
      {!diagnostic && <details><summary>Exception and alternative scenarios</summary>
        <label className="checkbox-toggle analysis-toggle"><input type="checkbox" checked={favorableOpenExceptions} onChange={event => setFavorableOpenExceptions(event.target.checked)} disabled={busy} /> Include inactive scenarios for open exceptions when both states are feasible</label>
        <label htmlFor="analysis-required-exceptions">REQUIRED EXCEPTION RULE IDS JSON</label><textarea id="analysis-required-exceptions" value={requiredExceptions} onChange={event => setRequiredExceptions(event.target.value)} disabled={busy} rows={2} />
        <label htmlFor="analysis-absent-exceptions">ASSUME EXCEPTION RULE IDS INACTIVE JSON</label><textarea id="analysis-absent-exceptions" value={absentExceptions} onChange={event => setAbsentExceptions(event.target.value)} disabled={busy} rows={2} />
        <label htmlFor="analysis-assumption-alternatives">ALTERNATIVE PREDICATE SCENARIOS JSON</label><textarea id="analysis-assumption-alternatives" value={assumptionAlternatives} onChange={event => setAssumptionAlternatives(event.target.value)} disabled={busy} rows={4} />
        <p className="sub">Alternatives are OR-ed scenarios; predicates within each scenario are AND-ed. These are explicit analysis assumptions.</p>
      </details>}
      {diagnostic && <><label htmlFor="analysis-registry">FACTS REGISTRY JSON</label><textarea id="analysis-registry" value={registry} onChange={event => setRegistry(event.target.value)} disabled={busy} rows={4} /></>}
      <label htmlFor="analysis-date">AS-OF DATE (WHEN RULES OR SOURCES ARE DATED)</label><input id="analysis-date" type="date" value={asOf} onChange={event => { setAsOf(event.target.value); setResult(null); }} disabled={busy} />
      <button type="button" onClick={checkPublicationReadiness} disabled={!snapshot || !rules || busy || readinessBusy}>{readinessBusy ? 'Checking…' : 'Check publication readiness'}</button>
      <button type="button" onClick={generateTestCandidates} disabled={!snapshot || !rules || busy || candidateBusy}>{candidateBusy ? 'Generating…' : 'Generate draft policy tests'}</button>
      <button disabled={!snapshot || !rules || !subject.trim() || !action.trim() || !objectName.trim() || busy}>{busy ? 'Analyzing…' : diagnostic ? 'Diagnose claim' : 'Analyze action'}</button>
      {!snapshot || !rules ? <p className="sub">Load a snapshot and rules above to run this analysis.</p> : null}
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{readinessError && <p className="error" role="alert">{readinessError}</p>}{readiness && <section className="scenario" role="status"><strong>{readiness.ready ? 'Readiness checks passed' : 'Not ready for publication'}</strong>
      {readiness.issues.length > 0 && <ul>{readiness.issues.map((issue, index) => <li key={`${index}-${issue}`}>{issue}</li>)}</ul>}
      <p className="sub">Reviewer identities are not authenticated and no signed snapshot was published.</p></section>}{testCandidates && <section className="scenario" aria-label="Generated policy test candidates"><strong>Draft policy tests · {testCandidates.summary.generated} generated · {testCandidates.summary.excluded} excluded</strong><p className="sub">Structured diagnostic candidates only. Natural language coverage, policy coverage, and registry review remain unverified. Every case requires policy owner review.</p><button type="button" onClick={downloadTestCandidates}>Download candidate JSON</button>{testCandidates.cases.map(item => <div className="evidence" key={item.case_id}><span>{item.scenario.replaceAll('_', ' ')} · expected {item.expected_diagnostic_verdict.replaceAll('_', ' ').toLowerCase()}</span><pre>{JSON.stringify(item.claim.conditions, null, 2)}</pre></div>)}{testCandidates.excluded_candidates.map(item => <p className="sub" key={item.case_id}>{item.case_id}: {item.reason}</p>)}</section>}{result ? <><p className="label">RESULT WITHIN THE SUPPLIED RULES</p><h3 className="analysis-status">{result.status.toLowerCase().replaceAll('_', ' ')}</h3><p className="sub">Coverage of the source policy has not been verified.</p>
      {result.reason && <p className="sub">{result.reason}</p>}
      {result.favorable_open_exceptions && <p className="sub">Open exception triggers were explored with inactive scenarios when both states were feasible. Defaulted exceptions: {result.defaulted_exceptions?.join(', ') || 'none'}.</p>}
      {result.required_exceptions && result.required_exceptions.length > 0 && <p className="sub">Required active exceptions: {result.required_exceptions.join(', ')}.</p>}
      {result.assumed_absent_exceptions && result.assumed_absent_exceptions.length > 0 && <p className="sub">Assumed inactive exceptions: {result.assumed_absent_exceptions.join(', ')}.</p>}
      {result.assumption_alternatives && result.assumption_alternatives.length > 0 && <details><summary>Alternative predicate scenarios used</summary><pre>{JSON.stringify(result.assumption_alternatives, null, 2)}</pre></details>}
      {result.conflicting_rules && <p className="error">Conflicting rules: {result.conflicting_rules.join(', ')}</p>}
      {result.source_metadata?.map(item => <p className="sub" key={item.rule_id}>Rule {item.rule_id}: source metadata {item.status.toLowerCase().replaceAll('_', ' ')}{item.precedence != null ? `, precedence ${item.precedence}` : ''} ({item.documents.join(', ')})</p>)}
      {result.rule_conflict_resolutions?.map(item => <p key={`${item.higher_precedence_rule}-${item.lower_precedence_rule}`}>Rule {item.higher_precedence_rule} takes priority over {item.lower_precedence_rule} by {item.resolution_basis.toLowerCase().replaceAll('_', ' ')}.</p>)}
      {result.example && <ScenarioView title="Example overlap" scenario={result.example} />}
      {result.allowed_example && <ScenarioView title="Example allowed scenario" scenario={result.allowed_example} />}
      {result.denied_example && <ScenarioView title="Example denied scenario" scenario={result.denied_example} />}
      {result.sources.map((source, index) => <div className="evidence" key={`${source.rule_id}-${source.clause}-${index}`}><span>{source.rule_id} · {source.clause}{source.page != null && ` · page ${source.page}`}{source.source_path && ` · structural path ${source.source_path.join('/')}`}</span><blockquote>{source.text}</blockquote>{source.page != null && <button type="button" onClick={() => onViewPdf({ document: source.document, page: source.page!, sourceRegions: source.source_regions, evidenceText: source.text })}>View source page</button>}</div>)}
    </> : claimResult ? <><p className="label">DIAGNOSTIC WITHIN SUPPLIED DRAFT RULES</p><h3 className="analysis-status">{claimResult.diagnostic_verdict.toLowerCase().replaceAll('_', ' ')}</h3>
      <p className="sub">Source coverage and the required facts registry have not been verified.</p>
      {claimResult.reason && <p className="sub">{claimResult.reason}</p>}
      {claimResult.conflict_core && <section className="scenario" aria-label="Required-fact conflict core">
        <strong>Inconsistent required facts · {claimResult.conflict_core.items.length} core items</strong>
        <p className="sub">Deletion minimization {claimResult.conflict_core.minimality_proven ? 'proved no item can be removed' : 'could not prove minimality within solver limits'}. Ontology bounds were included.</p>
        {claimResult.conflict_core.items.map((item, index) => <p className="sub" key={`${item.kind}-${item.reference?.rule_id ?? item.rule_id ?? index}`}>
          {item.kind.replaceAll('_', ' ')}{item.reference && ` · ${item.reference.rule_id}${item.reference.condition_index != null ? ` condition ${item.reference.condition_index}` : ''}${item.reference.variable ? ` variable ${item.reference.variable}` : ''}`}{item.rule_id && ` · ${item.rule_id}`} · source clauses: {item.source_clauses.join(', ') || 'none'}
        </p>)}
      </section>}
      {(claimResult.initial_analysis?.source_metadata || []).map(item => <p className="sub" key={item.rule_id}>Rule {item.rule_id}: source metadata {item.status.toLowerCase().replaceAll('_', ' ')}{item.precedence != null ? `, precedence ${item.precedence}` : ''} ({item.documents.join(', ')})</p>)}
      {(claimResult.initial_analysis?.rule_conflict_resolutions || []).map(item => <p key={`${item.higher_precedence_rule}-${item.lower_precedence_rule}`}>Rule {item.higher_precedence_rule} takes priority over {item.lower_precedence_rule} by {item.resolution_basis.toLowerCase().replaceAll('_', ' ')}.</p>)}
      {claimResult.open_or_unsatisfied_conditions?.map(item => <p key={`${item.rule_id}-${item.condition_index}`}>Required condition: {item.rule_id} (index {item.condition_index})</p>)}
      {claimResult.open_or_unsatisfied_segments?.map(item => <p key={`${item.rule_id}-${item.variable}`}>Required segment: {item.rule_id} ({item.variable})</p>)}
      {claimResult.should_mention_facts && <><p className="sub">Advisory should-mention checks: {claimResult.should_mention_analysis_status?.toLowerCase().replaceAll('_', ' ') ?? 'not evaluated'}. These do not change the diagnostic verdict.</p>
        {claimResult.should_mention_facts.conditions.filter(item => item.status !== 'SATISFIED').map(item => <p key={`should-${item.rule_id}-${item.condition_index}`}>Should mention condition: {item.rule_id} (index {item.condition_index}) · {item.status.toLowerCase().replaceAll('_', ' ')}</p>)}
        {claimResult.should_mention_facts.segments.filter(item => item.status !== 'SATISFIED').map(item => <p key={`should-${item.rule_id}-${item.variable}`}>Should mention segment: {item.rule_id} ({item.variable}) · {item.status.toLowerCase().replaceAll('_', ' ')}</p>)}
      </>}
      {claimResult.required_alternatives_open_or_unsatisfied && <p>Required alternatives are open or unsatisfied. See the registry for the alternative groups.</p>}
      {claimResult.open_or_triggered_exceptions?.map(item => <p key={item.rule_id}>Exception {item.rule_id}: {item.state}</p>)}
      {(claimResult.conditioned_analysis || claimResult.initial_analysis)?.allowed_example && <ScenarioView title="Example allowed scenario" scenario={(claimResult.conditioned_analysis || claimResult.initial_analysis)!.allowed_example!} />}
      {(claimResult.conditioned_analysis || claimResult.initial_analysis)?.denied_example && <ScenarioView title="Example denied scenario" scenario={(claimResult.conditioned_analysis || claimResult.initial_analysis)!.denied_example!} />}
      {claimResult.initial_analysis?.sources.map((source, index) => <div className="evidence" key={`${source.rule_id}-${source.clause}-${index}`}><span>{source.rule_id} · {source.clause}{source.page != null && ` · page ${source.page}`}{source.source_path && ` · structural path ${source.source_path.join('/')}`}</span><blockquote>{source.text}</blockquote>{source.page != null && <button type="button" onClick={() => onViewPdf({ document: source.document, page: source.page!, sourceRegions: source.source_regions, evidenceText: source.text })}>View source page</button>}</div>)}
    </> : <p className="sub">Results and example scenarios will appear here.</p>}</div></div>
    <p className="disclaimer">This analyzes proposed rules and supplied facts. It does not verify an answer or approve the policy.</p>
  </section>;
}

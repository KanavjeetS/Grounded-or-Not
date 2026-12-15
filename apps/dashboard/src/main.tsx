import React, { lazy, Suspense, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import sample from '../../../packages/core/grounded/sample_report.json';
import { parseReport } from './contracts/report';
import { parseRequest } from './contracts/request';
import { parseJsonStrict } from './contracts/json';
import type { GroundedVerificationReport } from './contracts/report.generated';
import './style.css';
import AnswerHighlights from './AnswerHighlights';
import { apiErrorMessage, apiFetch } from './api';
import OperationsPanel, { type ServiceReadiness } from './OperationsPanel';
import TenantAccess from './TenantAccess';
import './operations.css';
import './dashboard-shell.css';

const EvidenceExplorer = lazy(() => import('./EvidenceExplorer'));
const EvaluationPanel = lazy(() => import('./EvaluationPanel'));
const RetrievalEvaluationPanel = lazy(() => import('./RetrievalEvaluationPanel'));
const SnapshotDiff = lazy(() => import('./SnapshotDiff'));
const GroundingDiagnostic = lazy(() => import('./GroundingDiagnostic'));
const DurationComparator = lazy(() => import('./DurationComparator'));
const ReviewAgreement = lazy(() => import('./ReviewAgreement'));
const ReviewAnnotation = lazy(() => import('./ReviewAnnotation'));
const PolicyPublication = lazy(() => import('./PolicyPublication'));
const BatchPanel = lazy(() => import('./BatchPanel'));

function WorkspacePanel({ children }: { children: React.ReactNode }) {
  return <Suspense fallback={<p className="sub" role="status">Loading this workspace panel…</p>}>{children}</Suspense>;
}

const WORKSPACE_VIEWS = [
  { id: 'verify', label: 'Verify', detail: 'Check an answer', icon: 'verify' },
  { id: 'investigate', label: 'Investigate', detail: 'Trace evidence', icon: 'investigate' },
  { id: 'policy', label: 'Policy Studio', detail: 'Review signed policy', icon: 'policy' },
  { id: 'evaluate', label: 'Evaluate', detail: 'Review quality', icon: 'evaluate' },
  { id: 'operations', label: 'Operations', detail: 'Service readiness', icon: 'operations' },
] as const;
type WorkspaceView = (typeof WORKSPACE_VIEWS)[number]['id'];
const IS_PUBLIC_DEMO = import.meta.env.VITE_GROUNDED_PUBLIC_DEMO === 'true';
const VISIBLE_WORKSPACE_VIEWS = IS_PUBLIC_DEMO
  ? WORKSPACE_VIEWS.filter(view => view.id === 'verify')
  : WORKSPACE_VIEWS;

function WorkspaceGlyph({ view }: { view: WorkspaceView }) {
  const paths: Record<WorkspaceView, React.ReactNode> = {
    verify: <><path d="M5 12.5 9.2 17 19 7"/><path d="M4 4h6M4 20h10"/></>,
    investigate: <><circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.5 15.5 4.2 4.2M8.5 10.8h4.6M10.8 8.5v4.6"/></>,
    policy: <><path d="M12 3 19 6v5.1c0 4.5-2.9 7.9-7 9.9-4.1-2-7-5.4-7-9.9V6l7-3Z"/><path d="m9 12 2 2 4-4"/></>,
    evaluate: <><path d="M4 19V5M4 19h16"/><path d="m7 15 3.2-4 3 2 4.8-6"/></>,
    operations: <><path d="M12 3v2M12 19v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M3 12h2m14 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/></>,
  };
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[view]}</svg>;
}

type ModelObservation = { claim_id: string; status: string; reason?: string; signals?: { support: { score: number }; nli: { scores: Record<string, number> } } };
type DeliveryDecision = { action: 'allow' | 'block' | 'handoff'; reason: string; provisional: true };
type ActivePolicyReference = { tenant_id: string; resolved_at: string; snapshot_id: string; publication_hash: string };
type ActivePolicyImpactClaim = {
  claim_id: string; action: string | null; clauses: string[]; rules: string[]; required_fact_ids: string[];
  binding_ids: [string]; binding_phrases: [string];
};
type ActivePolicyImpactReview = {
  snapshot_id: string; diagnostics_truncated: boolean;
  dependencies: {
    method: 'signed_phrase_diagnostic_dependencies'; coverage_verified: false;
    claims: ActivePolicyImpactClaim[];
  };
};
type ActivePolicyDiagnostic = {
  claim_id: string; diagnostic_status: 'VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE' | 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY';
  answer_verdict: 'GROUNDED' | 'PARTIALLY_GROUNDED' | 'POLICY_VIOLATION' | 'NEEDS_REVIEW';
  binding: { binding_id: string; phrase: string; reviewer_ids: string[] }; claim_diagnostic: Record<string, unknown>;
  phrase_binding_verified: true; binding_review_record_signed: true;
  reviewer_identities_authenticated: false; policy_coverage_verified: boolean;
};
type ActivePolicyCoverage = {
  schema_version: '0.2'; answer_claim_count: number; uniquely_bound_claim_count: number;
  ambiguous_binding_claim_count: number; unbound_claim_count: number;
  exact_phrase_matching_only: true; required_facts_registry_verified: boolean;
  active_required_fact_count: number; policy_coverage_verified: boolean;
  source_review: SignedSourceCoverage;
};
type SignedSourceCoverage = {
  schema_version: '0.1'; complete: boolean; source_clause_count: number; reviewed_clause_count: number;
  approved_clause_count: number; governing_clause_count: number; non_governing_clause_count: number;
  unresolved_clause_count: number; unresolved_clause_ids: string[]; unresolved_clause_ids_truncated: boolean;
  semantic_policy_coverage_verified: false;
};

function parseServiceReadiness(value: unknown): ServiceReadiness | null {
  if (typeof value !== 'object' || value === null ||
      !('status' in value) || !['ready', 'unready'].includes(String(value.status)) ||
      !('production_ready' in value) || typeof value.production_ready !== 'boolean') return null;
  const body = value as Record<string, unknown>;
  if ((body.service !== undefined && typeof body.service !== 'string') ||
      (body.pipeline_version !== undefined && typeof body.pipeline_version !== 'string')) return null;
  if (body.verification !== undefined) {
    if (typeof body.verification !== 'object' || body.verification === null || Array.isArray(body.verification)) return null;
    const verification = body.verification as Record<string, unknown>;
    if ((verification.mode !== undefined && typeof verification.mode !== 'string') ||
        (verification.automatic_verdicts !== undefined && typeof verification.automatic_verdicts !== 'boolean') ||
        (verification.reason !== undefined && typeof verification.reason !== 'string')) return null;
  }
  if (body.checks !== undefined) {
    if (typeof body.checks !== 'object' || body.checks === null || Array.isArray(body.checks)) return null;
    if (!Object.values(body.checks).every(check => typeof check === 'object' && check !== null &&
        'status' in check && typeof check.status === 'string' &&
        (!('reason' in check) || typeof check.reason === 'string'))) return null;
  }
  if (body.optional_integrations !== undefined) {
    if (typeof body.optional_integrations !== 'object' || body.optional_integrations === null ||
        Array.isArray(body.optional_integrations) ||
        !Object.values(body.optional_integrations).every(status => typeof status === 'string')) return null;
  }
  return body as ServiceReadiness;
}

function isActivePolicyCoverage(value: unknown): value is ActivePolicyCoverage {
  if (typeof value !== 'object' || value === null || !('answer_claim_count' in value) ||
    !('uniquely_bound_claim_count' in value) || !('ambiguous_binding_claim_count' in value) ||
    !('unbound_claim_count' in value)) return false;
  const summary = value as Record<string, unknown>;
  const counts = [summary.answer_claim_count, summary.uniquely_bound_claim_count,
    summary.ambiguous_binding_claim_count, summary.unbound_claim_count, summary.active_required_fact_count];
  return summary.schema_version === '0.2' && counts.every(count => Number.isSafeInteger(count) && Number(count) >= 0) &&
    Number(summary.uniquely_bound_claim_count) + Number(summary.ambiguous_binding_claim_count) +
      Number(summary.unbound_claim_count) === Number(summary.answer_claim_count) &&
    summary.exact_phrase_matching_only === true && typeof summary.required_facts_registry_verified === 'boolean' &&
    typeof summary.policy_coverage_verified === 'boolean' &&
    isSignedSourceCoverage(summary.source_review) && (!summary.policy_coverage_verified ||
      (Number(summary.answer_claim_count) > 0 && summary.source_review.complete &&
        summary.uniquely_bound_claim_count === summary.answer_claim_count &&
        summary.ambiguous_binding_claim_count === 0 && summary.unbound_claim_count === 0 &&
        summary.required_facts_registry_verified));
}

function isSignedSourceCoverage(value: unknown): value is SignedSourceCoverage {
  if (typeof value !== 'object' || value === null || !('source_clause_count' in value) ||
    !('reviewed_clause_count' in value) || !('approved_clause_count' in value) ||
    !('governing_clause_count' in value) || !('non_governing_clause_count' in value) ||
    !('unresolved_clause_count' in value) || !('unresolved_clause_ids' in value)) return false;
  const coverage = value as Record<string, unknown>;
  const counts = [coverage.source_clause_count, coverage.reviewed_clause_count, coverage.approved_clause_count,
    coverage.governing_clause_count, coverage.non_governing_clause_count, coverage.unresolved_clause_count];
  return coverage.schema_version === '0.1' && typeof coverage.complete === 'boolean' &&
    counts.every(count => Number.isSafeInteger(count) && Number(count) >= 0) &&
    Number(coverage.reviewed_clause_count) >= Number(coverage.approved_clause_count) &&
    Number(coverage.reviewed_clause_count) <= Number(coverage.source_clause_count) &&
    Number(coverage.approved_clause_count) <= Number(coverage.source_clause_count) &&
    Number(coverage.governing_clause_count) + Number(coverage.non_governing_clause_count) <=
      Number(coverage.reviewed_clause_count) && Array.isArray(coverage.unresolved_clause_ids) &&
    coverage.unresolved_clause_ids.length <= 100 && coverage.unresolved_clause_ids.every(id => typeof id === 'string') &&
    Number(coverage.unresolved_clause_count) >= coverage.unresolved_clause_ids.length &&
    coverage.unresolved_clause_ids_truncated ===
      (Number(coverage.unresolved_clause_count) > coverage.unresolved_clause_ids.length) &&
    coverage.complete === (Number(coverage.unresolved_clause_count) === 0 &&
      Number(coverage.approved_clause_count) === Number(coverage.source_clause_count)) &&
    coverage.semantic_policy_coverage_verified === false;
}

function isActivePolicyDiagnostic(value: unknown): value is ActivePolicyDiagnostic {
  if (typeof value !== 'object' || value === null || !('claim_id' in value) ||
    !('diagnostic_status' in value) || !('answer_verdict' in value) || !('binding' in value) ||
    !('claim_diagnostic' in value) || !('phrase_binding_verified' in value) ||
    !('binding_review_record_signed' in value) || !('reviewer_identities_authenticated' in value) ||
    !('policy_coverage_verified' in value)) return false;
  const binding = value.binding;
  return typeof value.claim_id === 'string' &&
    ['VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE', 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY'].includes(String(value.diagnostic_status)) &&
    ['GROUNDED', 'PARTIALLY_GROUNDED', 'POLICY_VIOLATION', 'NEEDS_REVIEW'].includes(String(value.answer_verdict)) && typeof binding === 'object' && binding !== null &&
    'binding_id' in binding && typeof binding.binding_id === 'string' &&
    'phrase' in binding && typeof binding.phrase === 'string' &&
    'reviewer_ids' in binding && Array.isArray(binding.reviewer_ids) && binding.reviewer_ids.every(id => typeof id === 'string') &&
    typeof value.claim_diagnostic === 'object' && value.claim_diagnostic !== null &&
    value.phrase_binding_verified === true && value.binding_review_record_signed === true &&
    value.reviewer_identities_authenticated === false && typeof value.policy_coverage_verified === 'boolean' &&
    (value.diagnostic_status === 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY') === value.policy_coverage_verified &&
    (value.policy_coverage_verified || value.answer_verdict === 'NEEDS_REVIEW');
}

function isActivePolicyImpactReview(value: unknown): value is ActivePolicyImpactReview {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const review = value as Record<string, unknown>;
  const dependencies = review.dependencies;
  if (typeof review.snapshot_id !== 'string' || !review.snapshot_id.trim() ||
      typeof review.diagnostics_truncated !== 'boolean' || typeof dependencies !== 'object' ||
      dependencies === null || Array.isArray(dependencies)) return false;
  const record = dependencies as Record<string, unknown>;
  return record.method === 'signed_phrase_diagnostic_dependencies' && record.coverage_verified === false &&
    Array.isArray(record.claims) && record.claims.length <= 25 && record.claims.every(claim => {
      if (typeof claim !== 'object' || claim === null || Array.isArray(claim)) return false;
      const item = claim as Record<string, unknown>;
      return typeof item.claim_id === 'string' &&
        (item.action === null || typeof item.action === 'string') &&
        Array.isArray(item.clauses) && item.clauses.every(id => typeof id === 'string') &&
        Array.isArray(item.rules) && item.rules.every(id => typeof id === 'string') &&
        (item.required_fact_ids === undefined || (Array.isArray(item.required_fact_ids) &&
          item.required_fact_ids.every(id => typeof id === 'string' && id.length > 0))) &&
        Array.isArray(item.binding_ids) && item.binding_ids.length === 1 &&
        item.binding_ids.every(id => typeof id === 'string' && id.length > 0) &&
        Array.isArray(item.binding_phrases) && item.binding_phrases.length === 1 &&
        item.binding_phrases.every(phrase => typeof phrase === 'string' && phrase.length > 0);
    });
}

function isModelReview(value: unknown): value is { report: unknown; model_analysis: { observations: ModelObservation[] } } {
  if (typeof value !== 'object' || value === null || !('report' in value) || !('model_analysis' in value)) return false;
  const analysis = value.model_analysis;
  return typeof analysis === 'object' && analysis !== null && 'observations' in analysis && Array.isArray(analysis.observations);
}

function label(value: string) {
  return value.toLowerCase().replaceAll('_', ' ');
}

function codePointSlice(text: string, span: readonly [unknown, unknown]) {
  return Array.from(text).slice(Number(span[0]), Number(span[1])).join('');
}

function App() {
  const [activeView, setActiveView] = useState<WorkspaceView>('verify');
  const [visitedViews, setVisitedViews] = useState<Set<WorkspaceView>>(() => IS_PUBLIC_DEMO
    ? new Set(['verify'])
    : new Set(WORKSPACE_VIEWS.map(view => view.id)));
  const [policy, setPolicy] = useState('Unused items in original packaging can be returned within 14 days of delivery. Final-sale and clearance items are not refundable.');
  const [question, setQuestion] = useState('Can I return my clearance jacket for a refund?');
  const [answer, setAnswer] = useState(sample.answer);
  const [customerContextText, setCustomerContextText] = useState('');
  const [report, setReport] = useState<GroundedVerificationReport>(() => parseReport(sample));
  const [isSample, setIsSample] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [lastRequest, setLastRequest] = useState<{
    policy: string; question: string; answer: string; customer_context?: Record<string, unknown>;
  } | null>(null);
  const [replayStatus, setReplayStatus] = useState('');
  const [modelReview, setModelReview] = useState(false);
  const [inlineGuardrail, setInlineGuardrail] = useState(false);
  const [activePolicyGuardrail, setActivePolicyGuardrail] = useState(false);
  const [activePolicyResolvedAt, setActivePolicyResolvedAt] = useState('');
  const [deliveryDecision, setDeliveryDecision] = useState<DeliveryDecision | null>(null);
  const [activePolicyReference, setActivePolicyReference] = useState<ActivePolicyReference | null>(null);
  const [activeReplayRequest, setActiveReplayRequest] = useState<{
    answer: string; question: string; resolved_at: string; publication_hash: string; snapshot_id: string;
    customer_context?: Record<string, unknown>;
    use_tier_a_decomposer?: boolean;
  } | null>(null);
  const [policyDiagnostics, setPolicyDiagnostics] = useState<ActivePolicyDiagnostic[]>([]);
  const [policyDiagnosticsTruncated, setPolicyDiagnosticsTruncated] = useState(false);
  const [impactReviewSaving, setImpactReviewSaving] = useState(false);
  const [impactReviewStoreStatus, setImpactReviewStoreStatus] = useState('');
  const [policyCoverage, setPolicyCoverage] = useState<ActivePolicyCoverage | null>(null);
  const [impactReview, setImpactReview] = useState<ActivePolicyImpactReview | null>(null);
  const [tierADecomposer, setTierADecomposer] = useState(false);
  const [observations, setObservations] = useState<ModelObservation[]>([]);
  const [serviceReadiness, setServiceReadiness] = useState<ServiceReadiness | null>(null);
  const [readinessRefreshing, setReadinessRefreshing] = useState(false);

  function navigateToView(view: WorkspaceView) {
    setActiveView(view);
    setVisitedViews(previous => new Set(previous).add(view));
    document.getElementById(`view-${view}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  useEffect(() => {
    if (IS_PUBLIC_DEMO) return;
    const controller = new AbortController();
    void refreshReadiness(controller.signal);
    return () => controller.abort();
  }, []);

  async function refreshReadiness(signal?: AbortSignal) {
    setReadinessRefreshing(true);
    try {
      const response = await fetch('/health/ready', { signal });
      const body: unknown = await response.json();
      const parsed = parseServiceReadiness(body);
      if (!parsed) throw new Error('Invalid readiness response.');
      setServiceReadiness(parsed);
    } catch (cause) {
      if (cause instanceof DOMException && cause.name === 'AbortError') return;
      setServiceReadiness({ status: 'unavailable', production_ready: false });
    } finally {
      if (!signal?.aborted) setReadinessRefreshing(false);
    }
  }

  async function check(event: React.FormEvent) {
    event.preventDefault();
    if (IS_PUBLIC_DEMO) return;
    setBusy(true);
    setError('');
    setReplayStatus('');
    setObservations([]);
    setDeliveryDecision(null);
    setActivePolicyReference(null);
    setActiveReplayRequest(null);
    setPolicyDiagnostics([]);
    setPolicyDiagnosticsTruncated(false);
    setPolicyCoverage(null);
    setImpactReview(null);
    try {
      const parsedContext = customerContextText.trim() ? parseJsonStrict(customerContextText) : undefined;
      if (parsedContext !== undefined && (typeof parsedContext !== 'object' || parsedContext === null || Array.isArray(parsedContext))) {
        throw new Error('Customer context must be a JSON object.');
      }
      const customerContext = parsedContext as Record<string, unknown> | undefined;
      const request = { policy, question, answer, ...(customerContext ? { customer_context: customerContext } : {}),
        ...(tierADecomposer ? { use_tier_a_decomposer: true } : {}) };
      const apiRequest = activePolicyGuardrail
        ? { question, answer,
          ...(customerContext ? { customer_context: customerContext } : {}),
          ...(activePolicyResolvedAt ? { resolved_at: new Date(activePolicyResolvedAt).toISOString() } : {}),
          ...(tierADecomposer ? { use_tier_a_decomposer: true } : {}) }
        : parseRequest({ policy_set: policy, question, answer,
          ...(customerContext ? { customer_context: customerContext } : {}),
          ...(inlineGuardrail ? { mode: 'inline' as const } : {}),
          ...(tierADecomposer ? { use_tier_a_decomposer: true } : {}) });
      const response = await apiFetch(modelReview ? '/v1/model-review' : activePolicyGuardrail ? '/v1/guardrail/active' : inlineGuardrail ? '/v1/guardrail' : '/v1/verify', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(apiRequest),
      });
      if (!response.ok) {
        const body: unknown = await response.json().catch(() => null);
        throw new Error(apiErrorMessage(body, `Verification request failed (${response.status}).`));
      }
      const body: unknown = await response.json();
      if (modelReview) {
        if (!isModelReview(body)) throw new Error('The model-review service returned an invalid response.');
        setReport(parseReport(body.report));
        setObservations(body.model_analysis.observations);
      } else if (inlineGuardrail) {
        if (typeof body !== 'object' || body === null || !('report' in body) || !('delivery' in body)) {
          throw new Error('The guardrail service returned an invalid response.');
        }
        const delivery = body.delivery;
        if (typeof delivery !== 'object' || delivery === null || !('action' in delivery) ||
            !('provisional' in delivery) || !('reason' in delivery) ||
            !['allow', 'block', 'handoff'].includes(String(delivery.action)) || delivery.provisional !== true ||
            typeof delivery.reason !== 'string') throw new Error('The guardrail decision is invalid.');
        setDeliveryDecision(delivery as DeliveryDecision);
        setReport(parseReport(body.report));
      } else if (activePolicyGuardrail) {
        if (typeof body !== 'object' || body === null || !('report' in body) || !('delivery' in body) ||
            !('publication_hash' in body) || !('snapshot_id' in body) ||
            !('policy_diagnostics' in body) || !Array.isArray(body.policy_diagnostics) ||
            !body.policy_diagnostics.every(isActivePolicyDiagnostic) ||
            !('policy_diagnostics_truncated' in body) || typeof body.policy_diagnostics_truncated !== 'boolean' ||
            !('policy_coverage' in body) || !isActivePolicyCoverage(body.policy_coverage) ||
            ('impact_review' in body && !isActivePolicyImpactReview(body.impact_review)) ||
            !('tenant_id' in body) || !('resolved_at' in body) ||
            typeof body.tenant_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(body.tenant_id) ||
            typeof body.resolved_at !== 'string' || Number.isNaN(Date.parse(body.resolved_at)) ||
            typeof body.publication_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(body.publication_hash) ||
            typeof body.snapshot_id !== 'string' || !body.snapshot_id.trim()) {
          throw new Error('The active-policy guardrail returned an invalid response.');
        }
        const delivery = body.delivery;
        if (typeof delivery !== 'object' || delivery === null || !('action' in delivery) ||
            !('provisional' in delivery) || !('reason' in delivery) ||
            !['allow', 'block', 'handoff'].includes(String(delivery.action)) || delivery.provisional !== true ||
            typeof delivery.reason !== 'string') throw new Error('The active-policy delivery decision is invalid.');
        const activeCoverage = body.policy_coverage as ActivePolicyCoverage;
        const activeDiagnostics = body.policy_diagnostics as ActivePolicyDiagnostic[];
        const activeImpactReview = 'impact_review' in body
          ? body.impact_review as ActivePolicyImpactReview : null;
        const policyReport = parseReport(body.report);
        if (activeCoverage.policy_coverage_verified
          ? body.policy_diagnostics_truncated === true || activeDiagnostics.length !== activeCoverage.answer_claim_count ||
            activeDiagnostics.some(item => item.diagnostic_status !== 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY' ||
              item.answer_verdict !== policyReport.answer_verdict)
          : activeDiagnostics.some(item => item.diagnostic_status === 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY')) {
          throw new Error('The active-policy coverage and applied diagnostics are inconsistent.');
        }
        if (activeImpactReview && (activeImpactReview.snapshot_id !== body.snapshot_id ||
            activeImpactReview.diagnostics_truncated !== body.policy_diagnostics_truncated ||
            activeImpactReview.dependencies.claims.length !== activeDiagnostics.length ||
            activeImpactReview.dependencies.claims.some((claim, index) =>
              claim.claim_id !== activeDiagnostics[index].claim_id ||
              claim.binding_ids[0] !== activeDiagnostics[index].binding.binding_id ||
              claim.binding_phrases[0] !== activeDiagnostics[index].binding.phrase))) {
          throw new Error('The signed-policy drift dependencies do not match the verified diagnostics.');
        }
        setDeliveryDecision(delivery as DeliveryDecision);
        setActivePolicyReference({ tenant_id: body.tenant_id, resolved_at: body.resolved_at,
          snapshot_id: body.snapshot_id, publication_hash: body.publication_hash });
        setActiveReplayRequest({ answer, question, resolved_at: body.resolved_at,
          publication_hash: body.publication_hash, snapshot_id: body.snapshot_id,
          ...(customerContext ? { customer_context: customerContext } : {}),
          ...(tierADecomposer ? { use_tier_a_decomposer: true } : {}) });
        setPolicyDiagnostics(body.policy_diagnostics);
        setPolicyDiagnosticsTruncated(body.policy_diagnostics_truncated);
        setPolicyCoverage(body.policy_coverage);
        setImpactReview(activeImpactReview);
        setReport(policyReport);
      } else {
        setReport(parseReport(body));
      }
      setLastRequest(activePolicyGuardrail ? null : request);
      setIsSample(false);
    } catch (cause) {
      const message = cause instanceof TypeError
        ? 'Unable to reach the local verification API. Start it using the README instructions.'
        : cause instanceof Error ? cause.message : 'Unable to complete the verification request.';
      setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function replay() {
    if (!lastRequest && !activeReplayRequest) return;
    setBusy(true);
    setError('');
    setReplayStatus('');
    try {
      const activeReplay = activeReplayRequest !== null;
      const response = await apiFetch(activeReplay ? '/v1/replay/active' : '/v1/replay', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(activeReplay
          ? { report, ...activeReplayRequest }
          : { report, request: lastRequest }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Replay failed.');
      setReplayStatus(body.matched
        ? activeReplay ? 'Historical signed-policy replay matched the report hash.' : 'Local replay matched the report hash.'
        : 'Replay did not match the report hash.');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to replay the report.');
    } finally {
      setBusy(false);
    }
  }

  function downloadImpactReview() {
    if (!impactReview) return;
    const blob = new Blob([`${JSON.stringify([impactReview], null, 2)}\n`], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `grounded-impact-reviews-${impactReview.snapshot_id.slice(-12)}.json`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  async function saveImpactReview() {
    if (!impactReview || impactReviewSaving) return;
    setImpactReviewSaving(true);
    setImpactReviewStoreStatus('');
    try {
      const response = await apiFetch('/v1/impact-reviews', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ review: impactReview }) });
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Could not save candidate dependencies.'));
      if (typeof body !== 'object' || body === null || !('digest' in body) || typeof body.digest !== 'string' ||
          !/^sha256:[0-9a-f]{64}$/.test(body.digest) || !('inserted' in body) || typeof body.inserted !== 'boolean') {
        throw new Error('The API returned an invalid impact review receipt.');
      }
      setImpactReviewStoreStatus(body.inserted ? 'Candidate dependencies saved to the tenant store.' : 'These candidate dependencies are already saved.');
    } catch (cause) {
      setImpactReviewStoreStatus(cause instanceof Error ? cause.message : 'Could not save candidate dependencies.');
    } finally {
      setImpactReviewSaving(false);
    }
  }

  const activeViewLabel = WORKSPACE_VIEWS.find(view => view.id === activeView)?.label ?? 'Verify';

  return <div className="dashboard-shell">
    <aside className="sidebar" aria-label="Grounded or Not workspace">
      <div className="sidebar-brand"><span className="brand-mark" aria-hidden="true">G<span>•</span></span><span>Grounded <b>or Not</b><small>POLICY INTELLIGENCE</small></span></div>
      <p className="sidebar-label">WORKSPACE</p>
      <nav className="side-navigation" aria-label="Workspace sections">
        {VISIBLE_WORKSPACE_VIEWS.map(view => <button key={view.id} type="button" className={`side-nav-item${activeView === view.id ? ' active' : ''}`}
          aria-current={activeView === view.id ? 'page' : undefined} onClick={() => navigateToView(view.id)}>
          <span className="side-nav-icon"><WorkspaceGlyph view={view.id}/></span><span className="side-nav-copy"><strong>{view.label}</strong><small>{view.detail}</small></span>
          {activeView === view.id && <span className="side-nav-indicator" aria-hidden="true"/>}
        </button>)}
      </nav>
      {!IS_PUBLIC_DEMO && <div className="sidebar-bottom">
        <div className="sidebar-runtime"><span className={`runtime-light${serviceReadiness?.status === 'ready' ? ' is-ready' : ''}`}/><div><small>API CONNECTION</small><strong>{serviceReadiness?.status === 'ready' ? 'Connected' : serviceReadiness ? 'Unavailable' : 'Connecting'}</strong></div></div>
        <p>Verification is provisional. Keep a human reviewer in the loop.</p>
        <a className="repo-link" href="https://github.com/KanavjeetS/Grounded-or-Not" target="_blank" rel="noreferrer">View project on GitHub <span aria-hidden="true">↗</span></a>
      </div>}
    </aside>
    <main className="app-main">
      <header className="topbar">
        <div className="breadcrumb"><span>Workspace</span><span aria-hidden="true">/</span><strong>{activeViewLabel}</strong></div>
        <div className="topbar-status">
          {IS_PUBLIC_DEMO
            ? <span className="service-status preview-status"><i aria-hidden="true"/>STATIC PREVIEW</span>
          : <span className={`service-status ${serviceReadiness?.status === 'ready' ? 'service-ready' : 'service-down'}`} aria-live="polite" aria-label="API readiness"><i aria-hidden="true"/>{serviceReadiness?.status === 'ready' ? 'LOCAL API READY' : serviceReadiness ? 'LOCAL API UNAVAILABLE' : 'CONNECTING TO API'}</span>}
          <span className={`sample ${isSample ? 'sample-mode' : 'live-mode'}`}>{isSample ? 'SAMPLE REPORT' : 'LIVE REVIEW'}</span>
        </div>
      </header>
      <div className="main-content">
        {!IS_PUBLIC_DEMO && <TenantAccess />}
        {IS_PUBLIC_DEMO && <div className="demo-notice" role="note"><strong>Sample walkthrough · live verification is off</strong><span>This hosted page displays the bundled example report. It does not send, verify, or store submitted text.</span></div>}
        {visitedViews.has('verify') && <section className="workspace-view" id="view-verify" aria-labelledby="view-title-verify">
          <section className="hero-banner">
            <div className="hero-copy">
              <p className="hero-kicker"><span aria-hidden="true"/> TRUST, WITH A PAPER TRAIL</p>
              <h1 id="view-title-verify">Make every answer<br/><em>traceable.</em></h1>
              <p>Compare customer-support answers with their governing policy. Follow the exact claim spans, evidence, and open questions.</p>
              <div className="hero-actions"><button type="button" className="hero-cta" onClick={() => IS_PUBLIC_DEMO
                ? document.getElementById('report-result')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                : document.getElementById('policy')?.focus()}>{IS_PUBLIC_DEMO ? 'Explore the example' : 'Start a verification'} <span aria-hidden="true">→</span></button><span className="hero-note">{IS_PUBLIC_DEMO ? 'Bundled example · no API' : 'Review-first · Evidence-led · Provisional'}</span></div>
            </div>
            <div className="hero-visual" aria-hidden="true">
              <div className="visual-grid"/><div className="visual-orbit orbit-one"/><div className="visual-orbit orbit-two"/>
              <div className="visual-center"><span>G</span><i/></div>
              <div className="visual-card visual-policy"><small>01 · SOURCE</small><strong>Policy</strong><span className="visual-lines"><i/><i/><i/></span></div>
              <div className="visual-card visual-answer"><small>02 · RESPONSE</small><strong>Answer</strong><span className="visual-lines"><i/><i/></span></div>
              <div className="visual-link"><span/><span/><span/></div>
              <div className="visual-proof"><span className="proof-mark">✓</span><span><small>REVIEW PATH</small><strong>Trace each claim</strong></span></div>
            </div>
          </section>
          <section className="summary-grid" aria-label="Current report summary">
            <article className="summary-card summary-verdict"><span className="summary-label">ANSWER VERDICT</span><strong>Summary · {label(report.answer_verdict)}</strong><small>{isSample ? 'Illustrative sample · review required' : 'Current verification report'}</small></article>
            <article className="summary-card"><span className="summary-label">CLAIMS REVIEWED</span><strong>{String(report.claims.length).padStart(2, '0')}</strong><small>Source-spanned candidates</small></article>
            <article className="summary-card"><span className="summary-label">REQUIRED FACTS OPEN</span><strong>{String(report.missing_required_facts.length).padStart(2, '0')}</strong><small>Exact phrase checks only</small></article>
          </section>
          <div className="layout"><section className="card"><div className="cardhead"><div><p className="eyebrow">PLAYGROUND</p><h2>Check an answer</h2></div></div>
      <form onSubmit={check}>
        <label htmlFor="policy">POLICY TEXT{activePolicyGuardrail ? ' · NOT USED WITH ACTIVE POLICY' : ''}</label>
        <textarea id="policy" required={!activePolicyGuardrail} disabled={IS_PUBLIC_DEMO || activePolicyGuardrail} value={policy}
          onChange={event => { setPolicy(event.target.value); setDeliveryDecision(null); }} rows={5}/>
        <label htmlFor="question">CUSTOMER QUESTION</label>
        <textarea id="question" disabled={IS_PUBLIC_DEMO} value={question} onChange={event => { setQuestion(event.target.value); setDeliveryDecision(null); }} rows={2}/>
        <label htmlFor="customer-context">CUSTOMER CONTEXT · OPTIONAL JSON OBJECT</label>
        <textarea id="customer-context" disabled={IS_PUBLIC_DEMO} value={customerContextText}
          onChange={event => { setCustomerContextText(event.target.value); setDeliveryDecision(null); }} rows={3}
          placeholder={'{"item.category":"clearance"}'}/>
        <label htmlFor="answer">ASSISTANT ANSWER</label>
        <textarea id="answer" required disabled={IS_PUBLIC_DEMO} value={answer} onChange={event => { setAnswer(event.target.value); setDeliveryDecision(null); }} rows={3}/>
        {activePolicyGuardrail && <>
          <label htmlFor="active-policy-time">RESOLVE SIGNED POLICY ACTIVE AT (LOCAL TIME, OPTIONAL)</label>
          <input id="active-policy-time" type="datetime-local" value={activePolicyResolvedAt} disabled={busy}
            onChange={event => { setActivePolicyResolvedAt(event.target.value); setDeliveryDecision(null); setActivePolicyReference(null); }} />
          <p className="sub">Leave blank to use the currently active publication. The selected time is sent as a UTC instant.</p>
        </>}
        {!IS_PUBLIC_DEMO && <>
          <label className="checkbox-toggle"><input type="checkbox" checked={tierADecomposer} disabled={busy}
            onChange={event => { setTierADecomposer(event.target.checked); setDeliveryDecision(null); }} />
            Use Tier A clause parser (requires the decomposer extra on the API)</label>
          <label className="checkbox-toggle"><input type="checkbox" checked={modelReview} disabled={busy || inlineGuardrail || activePolicyGuardrail}
            onChange={event => { setModelReview(event.target.checked); setDeliveryDecision(null); }} />
            Include experimental model observations</label>
          <label className="checkbox-toggle"><input type="checkbox" checked={inlineGuardrail} disabled={busy || modelReview || activePolicyGuardrail}
            onChange={event => { setInlineGuardrail(event.target.checked); setDeliveryDecision(null); setActivePolicyReference(null); }} />
            Include provisional inline decision using the supplied policy</label>
          <label className="checkbox-toggle"><input type="checkbox" checked={activePolicyGuardrail} disabled={busy || modelReview || inlineGuardrail}
            onChange={event => { setActivePolicyGuardrail(event.target.checked); setDeliveryDecision(null); setActivePolicyReference(null); }} />
            Verify against the tenant's signed active policy</label>
        </>}
        <button disabled={IS_PUBLIC_DEMO || busy}>{IS_PUBLIC_DEMO ? 'Sample walkthrough only' : busy ? 'Checking…' : 'Check answer'}</button>
      </form>
      {error && <p className="error" role="alert">{error}</p>}
    </section>
    <aside className="card" id="report-result"><p className="sr-only" role="status" aria-live="polite" aria-atomic="true">{isSample ? 'Sample report displayed.' : `Review complete. Answer verdict: ${label(report.answer_verdict)}. ${report.claims.length} claims reviewed.`}</p><div className="cardhead"><div><p className="eyebrow">VERIFICATION REPORT</p><h2>{isSample ? 'Example result' : 'Review result'}</h2></div><span className="badge">{label(report.answer_verdict)}</span></div>
      {deliveryDecision && <section className="evidence" aria-live="polite"><p className="label">PROVISIONAL DELIVERY DECISION · {deliveryDecision.action.toUpperCase()}</p><p>{label(deliveryDecision.reason)}. The production gateway still needs tenant intent rules, regeneration, and fallback delivery.</p>{activePolicyReference && <p className="sub">Tenant {activePolicyReference.tenant_id} · resolved {activePolicyReference.resolved_at} · signed publication {activePolicyReference.snapshot_id} · {activePolicyReference.publication_hash}</p>}</section>}
      {activePolicyReference && <section className="evidence"><p className="label">{policyCoverage?.policy_coverage_verified ? 'SIGNED POLICY VERDICT' : 'SIGNED POLICY REVIEW CANDIDATES'}</p>{policyCoverage && <><p className="sub">Exact phrase matches: {policyCoverage.uniquely_bound_claim_count} of {policyCoverage.answer_claim_count} answer claims uniquely bound; {policyCoverage.ambiguous_binding_claim_count} have ambiguous bindings; {policyCoverage.unbound_claim_count} are unbound.</p><p className="sub">Signed source-clause review: {policyCoverage.source_review.complete ? 'complete' : 'incomplete'} · {policyCoverage.source_review.approved_clause_count}/{policyCoverage.source_review.source_clause_count} clauses approved by all publication signers · {policyCoverage.source_review.governing_clause_count} governing · {policyCoverage.source_review.non_governing_clause_count} non-governing · {policyCoverage.source_review.unresolved_clause_count} unresolved. Automatic claim verdicts require this complete review, unique signed phrase bindings for every claim, decisive structured diagnostics, and a verified required-facts registry ({policyCoverage.active_required_fact_count} active facts).</p>{policyCoverage.source_review.unresolved_clause_ids.length > 0 && <p className="sub">Unresolved clauses: {policyCoverage.source_review.unresolved_clause_ids.join(', ')}{policyCoverage.source_review.unresolved_clause_ids_truncated ? ' …' : ''}</p>}</>}{policyDiagnostics.length ? policyDiagnostics.map(item => <div key={item.claim_id}><p><strong>{item.claim_id}</strong> · {item.binding.binding_id} · {item.binding.phrase}</p><p className="sub">{item.policy_coverage_verified ? 'Signed policy verdict applied' : 'Structured candidate only'}: {label(String(item.claim_diagnostic.diagnostic_verdict ?? 'unknown'))}. Answer verdict: {label(item.answer_verdict)}.</p><p className="sub">Signed reviewer IDs: {item.binding.reviewer_ids.join(', ')}. Reviewer identities are not externally mapped to people.</p></div>) : <p className="sub">No uniquely matched exact approved phrase binding produced a diagnostic. Claims without complete signed coverage remain under review.</p>}{policyDiagnosticsTruncated && <p className="sub">Only the first 25 matching signed phrase candidates are shown.</p>}{impactReview && <div><p className="sub">Candidate drift dependencies are incomplete and are not a safety proof. The file is formatted for Compare snapshots.</p><button type="button" onClick={downloadImpactReview}>Download candidate impact review JSON</button> <button type="button" disabled={impactReviewSaving} onClick={() => void saveImpactReview()}>{impactReviewSaving ? 'Saving…' : 'Save to tenant store'}</button>{impactReviewStoreStatus && <p className="sub" role="status">{impactReviewStoreStatus}</p>}</div>}</section>}
      {report.missing_required_facts.length > 0 && <section className="evidence" aria-labelledby="missing-required-facts-heading">
        <p className="label" id="missing-required-facts-heading">MISSING REQUIRED FACTS</p>
        <p className="sub">This check uses signer-approved exact phrase variants. It does not interpret negation, scope, or equivalent wording.</p>
        <ul className="slots">{report.missing_required_facts.map((finding, index) => <li key={`${finding.clause}-${finding.fact}-${index}`}>
          <strong>{finding.fact}</strong> · source {finding.clause} · {label(finding.materiality)}
        </li>)}</ul>
      </section>}
      <p className="label">ANSWER REVIEWED · CLAIM SPANS HIGHLIGHTED</p><AnswerHighlights report={report} />
      {report.segmentation && <p className="sub">Claim segmentation: {label(report.segmentation.method)}. {report.segmentation.reason}</p>}
      {report.claims.map(claim => <div key={claim.claim_id}><div className="claim"><span className="dot"/><div><strong>{label(claim.verdict)}</strong><p>{claim.text}</p></div></div>{claim.decided_by === 'exact_policy_echo_v1' && <p className="sub">Decision basis: exact match to one policy paragraph (text identity only).</p>}{claim.decided_by === 'exact_duration_subset_v1' && <p className="sub">Decision basis: exact wording outside one anchored duration, with the claimed duration contained by the sole policy paragraph.</p>}{claim.decided_by === 'exact_duration_conflict_v1' && <p className="sub">Decision basis: wording matches outside an anchored duration; the policy excludes at least one duration allowed by the claim.</p>}{claim.rule_trace?.duration_comparison && <details><summary>Duration rule trace</summary><pre>{JSON.stringify(claim.rule_trace.duration_comparison, null, 2)}</pre></details>}{claim.claim_kind && <p className="sub">Content type (provisional): {label(claim.claim_kind)} · {label(claim.classification_method ?? 'unknown rule')}</p>}{!!claim.context_references?.length && <><p className="label">CONTEXT REFERENCES · NOT RESOLVED</p><ul className="slots">{claim.context_references.map((reference, index) => <li key={`${reference.kind}-${reference.span[0]}-${index}`}><strong>{label(reference.kind)}</strong> · {codePointSlice(report.answer, reference.span)}</li>)}</ul></>}{!!claim.syntactic_slots?.length && <><p className="label">SYNTACTIC ROLE PROPOSALS · NOT SEMANTIC BINDINGS</p><ul className="slots">{claim.syntactic_slots.map((slot, index) => <li key={`${slot.role}-${slot.span[0]}-${index}`}><strong>{label(slot.role)}</strong> · {codePointSlice(report.answer, slot.span)}</li>)}</ul></>}{!!claim.condition_spans?.length && <><p className="label">DETECTED CONDITION PHRASES · SCOPE NOT INFERRED</p><ul className="slots">{claim.condition_spans.map((span, index) => <li key={`${span[0]}-${index}`}>{codePointSlice(report.answer, span)}</li>)}</ul></>}{claim.source_text && claim.source_text !== claim.text && <p className="sub">Source wording: “{claim.source_text}”</p>}{claim.verdict === 'NOT_CHECKWORTHY' && <p className="sub">This standalone conversational phrase matched the exact allowlist; it was not checked against policy.</p>}{claim.no_evidence_reason && <p className="sub">{claim.no_evidence_reason}</p>}{!!claim.slots?.markers?.length && <><p className="label">SURFACE MARKERS · SCOPE NOT INFERRED</p><ul className="slots">{claim.slots.markers.map((marker, index) => <li key={`${marker.kind}-${marker.span[0]}-${index}`}><strong>{label(marker.kind)}</strong> · “{marker.text}”</li>)}</ul></>}{!!claim.slots?.amounts?.length && <><p className="label">NORMALIZED MONEY · CURRENCY UNRESOLVED WHEN AMBIGUOUS</p><ul className="slots">{claim.slots.amounts.map((amount, index) => <li key={`${amount.span[0]}-${index}`}><strong>“{amount.text}”</strong> · {amount.currency ? `${amount.currency} ` : ''}{amount.value}{amount.currency ? '' : ' (currency unresolved)'}</li>)}</ul></>}{!!claim.slots?.quantities?.length && <><p className="label">NORMALIZED QUANTITIES · SURFACE COMPARATORS</p><ul className="slots">{claim.slots.quantities.map((quantity, index) => <li key={`${quantity.span[0]}-${index}`}><strong>“{quantity.text}”</strong> · {quantity.comparator ? `${quantity.comparator} ` : ""}{quantity.value}{quantity.unit ? ` ${label(quantity.unit)}` : ""}</li>)}</ul></>}{!!claim.slots?.dates?.length && <><p className="label">NORMALIZED ABSOLUTE DATES · RELATIVE DATES NOT RESOLVED</p><ul className="slots">{claim.slots.dates.map((date, index) => <li key={`${date.span[0]}-${index}`}><strong>“{date.text}”</strong> · {date.value}</li>)}</ul></>}{!!claim.slots?.durations?.length && <><p className="label">EXTRACTED DURATIONS</p><ul className="slots">{claim.slots.durations.map((duration, index) => <li key={`${duration.text}-${index}`}><strong>“{duration.text}”</strong> · {'range' in duration ? `${duration.range[0]}–${duration.range[1]}` : `${duration.comparator ? `${duration.comparator} ` : ''}${duration.value}`} {label(duration.unit)}{duration.anchor ? ` · anchor: ${duration.anchor}` : ''}</li>)}</ul></>}{claim.evidence.map(evidence => <div className="evidence" key={`${evidence.clause}-${evidence.role}`}><span>{evidence.clause} · {evidence.role}</span><blockquote>{evidence.text}</blockquote></div>)}</div>)}
      {observations.length > 0 && <><p className="label">EXPERIMENTAL MODEL OBSERVATIONS</p><p className="sub">Scores use the full supplied policy and provisional claims. They are uncalibrated, can miss context and do not change the verdict.</p>{observations.map(item => <div className="evidence" key={item.claim_id}><span>{item.claim_id} · {item.status}</span>{item.reason && <p className="sub">{item.reason}</p>}{item.signals && <><p>Support: {item.signals.support.score.toFixed(4)}</p>{Object.entries(item.signals.nli.scores).map(([name, value]) => <p key={name}>{name}: {value.toFixed(4)}</p>)}</>}</div>)}</>}
      {report.claims.map(claim => claim.candidate_retrieval && <details key={`candidates-${claim.claim_id}`}><summary>Policy candidates for review ({claim.candidate_retrieval.total_clauses} paragraphs)</summary><p className="sub">These are unranked policy paragraphs. Their relevance and meaning have not been verified.</p>{claim.candidate_retrieval.status === 'limit_exceeded' ? <p className="sub">The policy exceeds the 200-paragraph exhaustive limit.</p> : claim.candidate_retrieval.candidates.map(candidate => <div className="evidence" key={candidate.clause}><span>Characters {String(candidate.chars[0])}–{String(candidate.chars[1])}</span><blockquote>{candidate.text}</blockquote></div>)}</details>)}
      <p className="foot">Snapshot · {report.provenance.snapshot}</p>{!isSample && <><button type="button" disabled={busy || (!lastRequest && !activeReplayRequest)} onClick={replay}>{activeReplayRequest ? 'Replay signed policy' : 'Replay locally'}</button>{replayStatus && <p className="sub" role="status">{replayStatus} This does not verify replay across replicas.</p>}</>}</aside></div>
          <p className="disclaimer">{isSample ? 'This example report is fixed.' : 'Only exact standalone conversational phrases are marked non-checkworthy, and an exact policy paragraph echo may be supported in a narrow context-free case; all other factual claims route to review while semantic evidence checks are under development.'}</p>
        </section>}
        {visitedViews.has('investigate') && <section className="workspace-view" id="view-investigate" aria-labelledby="view-title-investigate">
          <div className="view-heading"><div><p className="eyebrow">EVIDENCE WORKBENCH</p><h1 id="view-title-investigate">Investigate the evidence</h1><p>Trace source text, candidate clauses, and duration assumptions behind a review.</p></div></div>
          <div className="panel-stack"><WorkspacePanel><EvidenceExplorer answer={answer} /></WorkspacePanel><WorkspacePanel><GroundingDiagnostic policy={policy} answer={answer} /></WorkspacePanel><WorkspacePanel><DurationComparator /></WorkspacePanel></div>
        </section>}
        {visitedViews.has('policy') && <section className="workspace-view" id="view-policy" aria-labelledby="view-title-policy">
          <div className="view-heading"><div><p className="eyebrow">POLICY GOVERNANCE</p><h1 id="view-title-policy">Policy Studio</h1><p>Prepare signed artifacts and compare how approved policy changes affect prior reviews.</p></div></div>
          <div className="panel-stack"><WorkspacePanel><SnapshotDiff /></WorkspacePanel><WorkspacePanel><PolicyPublication /></WorkspacePanel></div>
        </section>}
        {visitedViews.has('evaluate') && <section className="workspace-view" id="view-evaluate" aria-labelledby="view-title-evaluate">
          <div className="view-heading"><div><p className="eyebrow">QUALITY & REVIEW</p><h1 id="view-title-evaluate">Evaluation workbench</h1><p>Inspect quality signals and manage human-labelled review workflows.</p></div></div>
          <div className="panel-stack"><WorkspacePanel><EvaluationPanel /></WorkspacePanel><WorkspacePanel><RetrievalEvaluationPanel /></WorkspacePanel><WorkspacePanel><ReviewAnnotation /></WorkspacePanel><WorkspacePanel><ReviewAgreement /></WorkspacePanel></div>
        </section>}
        {visitedViews.has('operations') && <section className="workspace-view" id="view-operations" aria-labelledby="view-title-operations">
          <div className="view-heading"><div><p className="eyebrow">SERVICE HEALTH</p><h1 id="view-title-operations">Operations</h1><p>Separate process readiness from the evaluation and operational gates required for production.</p></div></div>
          <div className="panel-stack"><OperationsPanel readiness={serviceReadiness} refreshing={readinessRefreshing} onRefresh={() => void refreshReadiness()} /><WorkspacePanel><BatchPanel /></WorkspacePanel></div>
        </section>}
      </div>
    </main>
  </div>;
}

createRoot(document.getElementById('root')!).render(<App />);

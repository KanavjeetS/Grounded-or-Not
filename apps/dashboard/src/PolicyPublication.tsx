import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';
import { parsePolicyTestRun } from './contracts/policyTestRun';
import type { ReviewedStructuredPolicyTestRun as PolicyTestRun } from './contracts/policy-test-run.generated';
import { apiErrorMessage, apiFetch } from './api';

type JsonObject = Record<string, unknown>;
type PreparedApproval = { bundle_hash: string; merkle_root: string; message_base64: string };
type Publication = JsonObject & { publication_hash: string; bundle_hash: string; merkle_root: string };
type SourceCitationReview = {
  schema_version: '0.1'; method: 'rule_source_span_intersection'; source_clause_count: number;
  fully_cited_clause_count: number; partially_cited_clause_count: number; uncited_clause_count: number;
  partially_cited_clause_ids: string[]; partially_cited_clause_ids_truncated: boolean;
  uncited_clause_ids: string[]; uncited_clause_ids_truncated: boolean;
  coverage_review_count: number; coverage_review_approved_count: number;
  governing_clause_review_count: number; non_governing_clause_review_count: number;
  coverage_review_missing_clause_count: number; coverage_review_unresolved_count: number;
  coverage_review_missing_clause_ids: string[]; coverage_review_missing_clause_ids_truncated: boolean;
  coverage_review_unresolved_clause_ids: string[]; coverage_review_unresolved_clause_ids_truncated: boolean;
  coverage_review_complete: boolean;
  citation_spans_structurally_valid: true; semantic_policy_coverage_verified: false;
};
type PublicationReadiness = {
  ready: boolean;
  issues: string[];
  reviewer_identities_authenticated: false;
  signed_snapshot_published: false;
  source_citation_review: SourceCitationReview | null;
};
type PolicyTestCandidates = {
  generation_status: string;
  coverage_verified: false;
  registry_review_verified: false;
  natural_language_coverage: false;
  summary: { generated: number; excluded: number };
  cases: { case_id: string; scenario: string; expected_diagnostic_verdict: string; claim: JsonObject; review_status: string }[];
  excluded_candidates: { case_id: string; reason: string }[];
};
type PolicyTestReviewDraft = {
  reviewerOneId: string; reviewerOneVerdict: string;
  reviewerTwoId: string; reviewerTwoVerdict: string;
  adjudicatorId: string; adjudicatedVerdict: string; rationale: string;
};
const POLICY_DIAGNOSTIC_VERDICTS = ['SUPPORTED', 'CONDITION_OMITTED', 'CONTRADICTED', 'ABSTAIN'];
type StoreState = {
  valid: true; event_count: number; publication_count: number; current_publication_hash: string | null;
  current_bundle_hash: string | null; current_snapshot_id: string | null;
  events: { sequence: number; action: string; publication_hash: string; recorded_at: string; event_hash: string }[];
};
type PolicyStoreAnchor = {
  schema_version: '0.1'; anchor_date: string; event_count: number; event_hash: string;
  publication_count: number; anchor_hash: string;
};

function previousUtcDate(): string {
  const now = new Date();
  now.setUTCDate(now.getUTCDate() - 1);
  return now.toISOString().slice(0, 10);
}

function isPolicyStoreAnchor(value: unknown): value is PolicyStoreAnchor {
  return isJsonObject(value) && value.schema_version === '0.1' &&
    typeof value.anchor_date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value.anchor_date) &&
    Number.isSafeInteger(value.event_count) && (value.event_count as number) > 0 &&
    Number.isSafeInteger(value.publication_count) && (value.publication_count as number) > 0 &&
    typeof value.event_hash === 'string' && /^sha256:[0-9a-f]{64}$/.test(value.event_hash) &&
    typeof value.anchor_hash === 'string' && /^sha256:[0-9a-f]{64}$/.test(value.anchor_hash);
}

async function requestFingerprint(value: string): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value)));
  return Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
}

function asObject(value: unknown): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('Expected a JSON object.');
  return value as JsonObject;
}

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isPolicyTestCandidates(value: unknown): value is PolicyTestCandidates {
  if (!isJsonObject(value) || typeof value.generation_status !== 'string' || value.coverage_verified !== false ||
      value.registry_review_verified !== false || value.natural_language_coverage !== false ||
      !isJsonObject(value.summary) || !Number.isInteger(value.summary.generated) || !Number.isInteger(value.summary.excluded) ||
      (value.summary.generated as number) < 0 || (value.summary.excluded as number) < 0 ||
      !Array.isArray(value.cases) || !Array.isArray(value.excluded_candidates)) return false;
  const casesValid = value.cases.every(item => isJsonObject(item) &&
    typeof item.case_id === 'string' && typeof item.scenario === 'string' &&
    typeof item.expected_diagnostic_verdict === 'string' && typeof item.review_status === 'string' && isJsonObject(item.claim));
  const excludedValid = value.excluded_candidates.every(item => isJsonObject(item) &&
    typeof item.case_id === 'string' && typeof item.reason === 'string');
  return casesValid && excludedValid && value.summary.generated === value.cases.length &&
    value.summary.excluded === value.excluded_candidates.length;
}

export default function PolicyPublication() {
  const [snapshot, setSnapshot] = useState<JsonObject | null>(null);
  const [rules, setRules] = useState<JsonObject | null>(null);
  const [snapshotDraft, setSnapshotDraft] = useState('');
  const [rulesDraft, setRulesDraft] = useState('');
  const [snapshotEditorMode, setSnapshotEditorMode] = useState<'guided' | 'json'>('guided');
  const [clauseSpanDrafts, setClauseSpanDrafts] = useState<Record<string, { start: string; end: string }>>({});
  const [clauseSpanDirty, setClauseSpanDirty] = useState(false);
  const [dirtyClauseId, setDirtyClauseId] = useState('');
  const [clauseSpanBusy, setClauseSpanBusy] = useState(false);
  const [clauseSpanError, setClauseSpanError] = useState('');
  const [sourceReviewPage, setSourceReviewPage] = useState(0);
  const [ruleEditorMode, setRuleEditorMode] = useState<'guided' | 'json'>('guided');
  const [ruleNestedDrafts, setRuleNestedDrafts] = useState<Record<string, string>>({});
  const [ruleNestedErrors, setRuleNestedErrors] = useState<Record<string, string>>({});
  const [draftErrors, setDraftErrors] = useState<{ snapshot: string; rules: string }>({ snapshot: '', rules: '' });
  const [readiness, setReadiness] = useState<PublicationReadiness | null>(null);
  const [readinessBusy, setReadinessBusy] = useState(false);
  const [readinessError, setReadinessError] = useState('');
  const [policyTests, setPolicyTests] = useState<PolicyTestCandidates | null>(null);
  const [policyTestsBusy, setPolicyTestsBusy] = useState(false);
  const [policyTestsError, setPolicyTestsError] = useState('');
  const [policyTestReviews, setPolicyTestReviews] = useState<Record<string, PolicyTestReviewDraft>>({});
  const [policyTestRun, setPolicyTestRun] = useState<PolicyTestRun | null>(null);
  const [policyTestRunBusy, setPolicyTestRunBusy] = useState(false);
  const [testRegistry, setTestRegistry] = useState('{"conditions":[],"exception_ids":[]}');
  const [approvals, setApprovals] = useState<JsonObject | null>(null);
  const [keyring, setKeyring] = useState<JsonObject | null>(null);
  const [asOf, setAsOf] = useState('');
  const [prepared, setPrepared] = useState<PreparedApproval | null>(null);
  const [publication, setPublication] = useState<Publication | null>(null);
  const [proof, setProof] = useState<JsonObject | null>(null);
  const [proofKind, setProofKind] = useState<'clause' | 'rule' | 'claim_binding'>('clause');
  const [proofItemId, setProofItemId] = useState('');
  const [storeState, setStoreState] = useState<StoreState | null>(null);
  const [storeBackup, setStoreBackup] = useState<JsonObject | null>(null);
  const [storeAnchorDate, setStoreAnchorDate] = useState(previousUtcDate);
  const [storeAnchor, setStoreAnchor] = useState<PolicyStoreAnchor | null>(null);
  const [resolutionAt, setResolutionAt] = useState('');
  const [resolvedPublication, setResolvedPublication] = useState<Publication | null>(null);
  const [historicalClaim, setHistoricalClaim] = useState('{"subject":"customer","action":"receive_refund","object":"item","conditions":[]}');
  const [historicalRegistry, setHistoricalRegistry] = useState('{"conditions":[],"exception_ids":[]}');
  const [historicalAnswer, setHistoricalAnswer] = useState('');
  const [historicalContext, setHistoricalContext] = useState('{}');
  const [historicalDiagnostic, setHistoricalDiagnostic] = useState<JsonObject | null>(null);
  const [diagnosticBusy, setDiagnosticBusy] = useState(false);
  const [storeBusy, setStoreBusy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [compileBusy, setCompileBusy] = useState(false);
  const [compileFiles, setCompileFiles] = useState<File[]>([]);
  const [compileMetadata, setCompileMetadata] = useState('');
  const [pdfParser, setPdfParser] = useState<'pypdf' | 'docling'>('pypdf');
  const [pdfOcrLanguage, setPdfOcrLanguage] = useState('iso:en');
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const readIds = useRef(new Map<string, number>());
  const readinessRequestId = useRef(0);
  const policyTestsRequestId = useRef(0);
  const policyTestRunRequestId = useRef(0);
  const idempotencyKeys = useRef(new Map<string, string>());
  const compileFileInput = useRef<HTMLInputElement>(null);

  async function readFile(file: File | undefined, field: string, setter: (value: JsonObject | null) => void, changesBundle = false) {
    const current = (readIds.current.get(field) ?? 0) + 1;
    readIds.current.set(field, current);
    if (changesBundle) {
      readinessRequestId.current += 1;
      policyTestsRequestId.current += 1;
      policyTestRunRequestId.current += 1;
      setReadiness(null); setReadinessBusy(false); setReadinessError(''); setPrepared(null); setApprovals(null); setKeyring(null);
      setPolicyTests(null); setPolicyTestsError(''); setPolicyTestsBusy(false);
      setPolicyTestReviews({}); setPolicyTestRun(null); setPolicyTestRunBusy(false);
      setClauseSpanBusy(false);
    }
    setPublication(null); setProof(null); setStatus(''); setError('');
    setter(null);
    if (!file) return;
    try {
      const source = await file.text();
      const value = asObject(parseJsonStrict(source));
      if (current === readIds.current.get(field)) {
        setter(value);
        if (field === 'snapshot') {
          setSnapshotDraft(JSON.stringify(value, null, 2)); setDraftErrors(previous => ({ ...previous, snapshot: '' }));
          setSnapshotEditorMode('guided'); setClauseSpanDrafts({}); setClauseSpanDirty(false); setClauseSpanError('');
          setDirtyClauseId(''); setClauseSpanBusy(false);
        }
        if (field === 'rules') {
          setRulesDraft(JSON.stringify(value, null, 2)); setDraftErrors(previous => ({ ...previous, rules: '' }));
          setRuleNestedDrafts({}); setRuleNestedErrors({}); setRuleEditorMode('guided');
        }
      }
    } catch (cause) {
      if (current === readIds.current.get(field)) {
        if (field === 'snapshot' || field === 'rules') {
          setter(null);
          const message = cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name}.`;
          setDraftErrors(previous => ({ ...previous, [field]: message }));
        } else setError(cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name}.`);
      }
    }
  }

  async function compileUploadedFiles() {
    if (!compileFiles.length) { setError('Choose one or more policy documents to compile.'); return; }
    setCompileBusy(true); setBusy(true); setError(''); setStatus('');
    const body = new FormData();
    compileFiles.forEach(file => body.append('files', file));
    body.append('pdf_parser', pdfParser);
    body.append('pdf_ocr_language', pdfOcrLanguage);
    if (compileMetadata.trim()) body.append('metadata_json', compileMetadata);
    try {
      const response = await apiFetch('/v1/policy/compile', { method: 'POST', body });
      const result: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(result, `Policy compilation failed (${response.status}).`));
      if (!isJsonObject(result) || !isJsonObject(result.snapshot) || !Array.isArray(result.snapshot.clauses) ||
          result.draft_only !== true || result.rules !== null) {
        throw new Error('The compiler returned an invalid draft response.');
      }
      const incomingSnapshot = result.snapshot;
      readIds.current.set('snapshot', (readIds.current.get('snapshot') ?? 0) + 1);
      readIds.current.set('rules', (readIds.current.get('rules') ?? 0) + 1);
      readinessRequestId.current += 1; policyTestsRequestId.current += 1; policyTestRunRequestId.current += 1;
      setSnapshot(incomingSnapshot); setSnapshotDraft(JSON.stringify(incomingSnapshot, null, 2));
      setRules(null); setRulesDraft(''); setDraftErrors({ snapshot: '', rules: '' });
      setSnapshotEditorMode('guided'); setRuleEditorMode('json');
      setClauseSpanDrafts({}); setClauseSpanDirty(false); setClauseSpanError(''); setDirtyClauseId(''); setClauseSpanBusy(false);
      setRuleNestedDrafts({}); setRuleNestedErrors({}); setReadiness(null); setReadinessBusy(false); setReadinessError('');
      setPolicyTests(null); setPolicyTestsError(''); setPolicyTestsBusy(false); setPolicyTestReviews({});
      setPolicyTestRun(null); setPolicyTestRunBusy(false); setPrepared(null); setApprovals(null); setKeyring(null);
      setPublication(null); setProof(null); setCompileFiles([]);
      setCompileMetadata('');
      setAsOf('');
      if (compileFileInput.current) compileFileInput.current.value = '';
      setStatus(`Created draft snapshot ${String(incomingSnapshot.snapshot_id ?? '')}. Source rules need separate review and authoring.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to compile the uploaded policy documents.');
    } finally { setCompileBusy(false); setBusy(false); }
  }

  function updateDraft(kind: 'snapshot' | 'rules', source: string) {
    readIds.current.set(kind, (readIds.current.get(kind) ?? 0) + 1);
    readinessRequestId.current += 1;
    policyTestsRequestId.current += 1;
    policyTestRunRequestId.current += 1;
    setReadiness(null); setReadinessBusy(false); setReadinessError('');
    setPolicyTests(null); setPolicyTestsError(''); setPolicyTestsBusy(false);
    setPolicyTestReviews({}); setPolicyTestRun(null); setPolicyTestRunBusy(false);
    setClauseSpanDrafts({}); setClauseSpanDirty(false); setClauseSpanError('');
    setDirtyClauseId(''); setClauseSpanBusy(false);
    if (kind === 'snapshot') setSnapshotDraft(source); else setRulesDraft(source);
    setPrepared(null); setApprovals(null); setKeyring(null); setPublication(null); setProof(null); setStatus(''); setError('');
    try {
      const value = asObject(parseJsonStrict(source));
      if (kind === 'snapshot') { setSnapshot(value); setDraftErrors(previous => ({ ...previous, snapshot: '' })); }
      else { setRules(value); setDraftErrors(previous => ({ ...previous, rules: '' })); }
    } catch (cause) {
      if (kind === 'snapshot') setSnapshot(null); else setRules(null);
      const message = cause instanceof Error ? cause.message : 'Expected a valid JSON object.';
      setDraftErrors(previous => ({ ...previous, [kind]: message }));
    }
  }

  function editClauseSpanDraft(clauseId: string, field: 'start' | 'end', value: string, span: [number, number]) {
    setClauseSpanDrafts(previous => ({
      ...previous,
      [clauseId]: { start: previous[clauseId]?.start ?? String(span[0]), end: previous[clauseId]?.end ?? String(span[1]), [field]: value },
    }));
    setClauseSpanDirty(true); setDirtyClauseId(clauseId); setClauseSpanBusy(false); setClauseSpanError('');
    readinessRequestId.current += 1; setReadiness(null); setReadinessBusy(false); setReadinessError('');
    policyTestsRequestId.current += 1; setPolicyTests(null); setPolicyTestsBusy(false); setPolicyTestsError('');
    policyTestRunRequestId.current += 1; setPolicyTestReviews({}); setPolicyTestRun(null); setPolicyTestRunBusy(false);
    setPrepared(null); setApprovals(null); setKeyring(null); setPublication(null); setProof(null); setStatus(''); setError('');
  }

  async function saveClauseSpan(clauseId: string, startText: string, endText: string) {
    if (!snapshot || !rules) return;
    if (!startText.trim() || !endText.trim()) {
      setClauseSpanError('Enter both source offsets before saving.'); return;
    }
    const start = Number(startText); const end = Number(endText);
    if (!Number.isInteger(start) || !Number.isInteger(end)) {
      setClauseSpanError('Source offsets must be whole numbers.'); return;
    }
    const snapshotRevision = readIds.current.get('snapshot') ?? 0;
    const rulesRevision = readIds.current.get('rules') ?? 0;
    setClauseSpanBusy(true); setClauseSpanError('');
    try {
      const response = await apiFetch('/v1/policy-clause-span', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, clause_id: clauseId, start, end }),
      });
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(isJsonObject(body) && typeof body.detail === 'string' ? body.detail : 'Clause span could not be saved.');
      if (!isJsonObject(body) || !isJsonObject(body.snapshot) || !isJsonObject(body.rules) || !Array.isArray(body.snapshot.clauses)) {
        throw new Error('The clause-edit response did not match the expected format.');
      }
      if (snapshotRevision !== (readIds.current.get('snapshot') ?? 0) || rulesRevision !== (readIds.current.get('rules') ?? 0)) return;
      updateDraft('snapshot', JSON.stringify(body.snapshot, null, 2));
      updateDraft('rules', JSON.stringify(body.rules, null, 2));
      setClauseSpanBusy(false);
      setStatus('Clause span saved. Snapshot integrity and rule source references were rebuilt.');
    } catch (cause) {
      if (snapshotRevision === (readIds.current.get('snapshot') ?? 0) && rulesRevision === (readIds.current.get('rules') ?? 0)) {
        setClauseSpanError(cause instanceof Error ? cause.message : 'Clause span could not be saved.');
      }
    } finally {
      if (snapshotRevision === (readIds.current.get('snapshot') ?? 0) && rulesRevision === (readIds.current.get('rules') ?? 0)) setClauseSpanBusy(false);
    }
  }

  function updateRule(index: number, field: string, value: unknown) {
    if (!rules || !Array.isArray(rules.rules)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const nextRules = next.rules as unknown[];
    const rule = nextRules[index];
    if (!isJsonObject(rule)) return;
    const previousId = typeof rule.rule_id === 'string' ? rule.rule_id : null;
    rule[field] = value;
    if (field === 'rule_id' && previousId && typeof value === 'string' && previousId !== value &&
        Array.isArray(next.source_coverage_reviews)) {
      for (const item of next.source_coverage_reviews) {
        if (isJsonObject(item) && Array.isArray(item.rule_ids)) {
          item.rule_ids = item.rule_ids.map(ruleId => ruleId === previousId ? value : ruleId);
        }
      }
    }
    invalidateSourceCoverageReviews(next);
    updateDraft('rules', JSON.stringify(next, null, 2));
  }

  function invalidateSourceCoverageReviews(next: JsonObject) {
    if (!Array.isArray(next.source_coverage_reviews)) return;
    for (const item of next.source_coverage_reviews) {
      if (!isJsonObject(item) || !isJsonObject(item.review)) continue;
      item.review = { status: 'proposed', by: [] };
    }
  }

  function initializeSourceCoverageReviews() {
    if (!snapshot || !rules || !Array.isArray(snapshot.clauses)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const existing = Array.isArray(next.source_coverage_reviews) ? next.source_coverage_reviews : [];
    const reviewedClauseIds = new Set(existing.filter(isJsonObject).flatMap(item =>
      typeof item.clause_id === 'string' ? [item.clause_id] : []));
    next.source_coverage_reviews = [...existing, ...snapshot.clauses.flatMap(item => {
      if (!isJsonObject(item) || typeof item.clause_id !== 'string') return [];
      if (reviewedClauseIds.has(item.clause_id)) return [];
      return [{ clause_id: item.clause_id, disposition: 'UNRESOLVED', rule_ids: [], rationale: '',
        review: { status: 'proposed', by: [] } }];
    })];
    setSourceReviewPage(0);
    updateDraft('rules', JSON.stringify(next, null, 2));
  }

  function updateSourceCoverageReview(index: number, field: string, value: unknown) {
    if (!rules || !Array.isArray(rules.source_coverage_reviews)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const review = (next.source_coverage_reviews as unknown[])[index];
    if (!isJsonObject(review)) return;
    review[field] = value;
    if (isJsonObject(review.review)) review.review = { ...review.review, status: 'proposed', by: [] };
    updateDraft('rules', JSON.stringify(next, null, 2));
  }

  function updateSourceCoverageReviewers(index: number, field: 'status' | 'by', value: string) {
    if (!rules || !Array.isArray(rules.source_coverage_reviews)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const item = (next.source_coverage_reviews as unknown[])[index];
    if (!isJsonObject(item)) return;
    const review = isJsonObject(item.review) ? item.review : {};
    review[field] = field === 'by' ? value.split(',').map(id => id.trim()).filter(Boolean) : value;
    if (field === 'by') review.status = 'proposed';
    item.review = review;
    updateDraft('rules', JSON.stringify(next, null, 2));
  }

  function addRule() {
    if (!rules || !Array.isArray(rules.rules)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    (next.rules as unknown[]).push({
      rule_id: `rule-${(next.rules as unknown[]).length + 1}`,
      kind: 'PERMISSION', subject: '', action: '', object: '', applies_to: {}, conditions: [],
      exceptions: [], overridden_by: [], materiality: 'informational', source: [],
      review: { status: 'proposed', by: [] },
    });
    invalidateSourceCoverageReviews(next);
    updateDraft('rules', JSON.stringify(next, null, 2));
    setRuleNestedDrafts({}); setRuleNestedErrors({});
  }

  function removeRule(index: number) {
    if (!rules || !Array.isArray(rules.rules)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const removed = (next.rules as unknown[]).splice(index, 1)[0];
    const removedId = isJsonObject(removed) && typeof removed.rule_id === 'string' ? removed.rule_id : null;
    if (removedId && Array.isArray(next.source_coverage_reviews)) {
      for (const item of next.source_coverage_reviews) {
        if (isJsonObject(item) && Array.isArray(item.rule_ids)) {
          item.rule_ids = item.rule_ids.filter(ruleId => ruleId !== removedId);
        }
      }
    }
    invalidateSourceCoverageReviews(next);
    updateDraft('rules', JSON.stringify(next, null, 2));
    setRuleNestedDrafts({}); setRuleNestedErrors({});
  }

  function updateBinding(index: number, field: string, value: unknown) {
    if (!rules || !Array.isArray(rules.claim_bindings)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const bindings = next.claim_bindings as unknown[];
    const binding = bindings[index];
    if (!isJsonObject(binding)) return;
    binding[field] = value;
    updateDraft('rules', JSON.stringify(next, null, 2));
  }

  function updateBindingClaim(index: number, field: string, value: unknown) {
    if (!rules || !Array.isArray(rules.claim_bindings)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const binding = (next.claim_bindings as unknown[])[index];
    if (!isJsonObject(binding)) return;
    const claim = isJsonObject(binding.claim) ? binding.claim : {};
    claim[field] = value;
    binding.claim = claim;
    updateDraft('rules', JSON.stringify(next, null, 2));
  }

  function updateBindingRequiredMentions(
    index: number, update: (mentions: unknown[]) => unknown[],
  ) {
    if (!rules || !Array.isArray(rules.claim_bindings)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const binding = (next.claim_bindings as unknown[])[index];
    if (!isJsonObject(binding)) return;
    const registry = isJsonObject(binding.registry) ? binding.registry : { conditions: [], exception_ids: [] };
    const mentions = Array.isArray(registry.must_mention) ? registry.must_mention : [];
    registry.must_mention = update(mentions);
    binding.registry = registry;
    updateDraft('rules', JSON.stringify(next, null, 2));
    const key = `binding:${index}:registry`;
    setRuleNestedDrafts(previous => {
      const updated = { ...previous };
      delete updated[key];
      return updated;
    });
    setRuleNestedErrors(previous => ({ ...previous, [key]: '' }));
  }

  function addBindingRequiredMention(index: number) {
    updateBindingRequiredMentions(index, mentions => [...mentions, {
      id: `required-fact-${mentions.length + 1}`, rule_id: '', fact: '', phrases: [],
    }]);
  }

  function editBindingRequiredMention(
    index: number, mentionIndex: number, field: 'id' | 'rule_id' | 'fact' | 'phrases', value: string,
  ) {
    updateBindingRequiredMentions(index, mentions => mentions.map((mention, currentIndex) => {
      if (currentIndex !== mentionIndex || !isJsonObject(mention)) return mention;
      return { ...mention, [field]: field === 'phrases'
        ? value.split('\n').map(phrase => phrase.trim()).filter(Boolean) : value };
    }));
  }

  function removeBindingRequiredMention(index: number, mentionIndex: number) {
    updateBindingRequiredMentions(index, mentions => mentions.filter((_, currentIndex) => currentIndex !== mentionIndex));
  }

  function addBinding() {
    if (!rules) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    const bindings = Array.isArray(next.claim_bindings) ? next.claim_bindings : [];
    bindings.push({
      binding_id: `phrase-${bindings.length + 1}`, phrase: '',
      claim: { subject: '', action: '', object: '', conditions: [] },
      registry: { conditions: [], exception_ids: [] }, review: { status: 'proposed', by: [] },
    });
    next.claim_bindings = bindings;
    updateDraft('rules', JSON.stringify(next, null, 2));
    setRuleNestedDrafts({}); setRuleNestedErrors({});
  }

  function removeBinding(index: number) {
    if (!rules || !Array.isArray(rules.claim_bindings)) return;
    const next = JSON.parse(JSON.stringify(rules)) as JsonObject;
    (next.claim_bindings as unknown[]).splice(index, 1);
    updateDraft('rules', JSON.stringify(next, null, 2));
    setRuleNestedDrafts({}); setRuleNestedErrors({});
  }

  function editNestedBindingField(index: number, field: 'conditions' | 'registry', source: string) {
    const key = `binding:${index}:${field}`;
    setRuleNestedDrafts(previous => ({ ...previous, [key]: source }));
    readinessRequestId.current += 1;
    setReadiness(null); setReadinessBusy(false); setReadinessError('');
    setPrepared(null); setApprovals(null); setKeyring(null); setPublication(null); setProof(null); setStatus(''); setError('');
    try {
      const value: unknown = parseJsonStrict(source);
      const validShape = field === 'registry' ? isJsonObject(value) : Array.isArray(value);
      if (!validShape) throw new Error(field === 'registry' ? 'Expected a JSON object.' : 'Expected a JSON array.');
      if (field === 'registry') updateBinding(index, field, value);
      else updateBindingClaim(index, field, value);
      setRuleNestedErrors(previous => ({ ...previous, [key]: '' }));
    } catch (cause) {
      if (cause instanceof Error) setRuleNestedErrors(previous => ({ ...previous, [key]: cause.message }));
    }
  }

  function editNestedRuleField(index: number, field: string, source: string) {
    const key = `${index}:${field}`;
    setRuleNestedDrafts(previous => ({ ...previous, [key]: source }));
    readinessRequestId.current += 1;
    setReadiness(null); setReadinessBusy(false); setReadinessError('');
    setPrepared(null); setApprovals(null); setKeyring(null); setPublication(null); setProof(null); setStatus(''); setError('');
    try {
      const value: unknown = parseJsonStrict(source);
      const objectField = field === 'applies_to' || field === 'effective';
      const validShape = objectField ? isJsonObject(value) : Array.isArray(value);
      if (!validShape) throw new Error(objectField ? 'Expected a JSON object.' : 'Expected a JSON array.');
      updateRule(index, field, value);
      setRuleNestedErrors(previous => ({ ...previous, [key]: '' }));
    } catch (cause) {
      if (cause instanceof SyntaxError || cause instanceof Error) {
        setRuleNestedErrors(previous => ({ ...previous, [key]: cause.message }));
      }
    }
  }

  async function checkReadiness() {
    if (!snapshot || !rules || clauseSpanDirty || draftErrors.snapshot || draftErrors.rules || hasNestedEditorErrors) return;
    const current = ++readinessRequestId.current;
    setReadiness(null); setReadinessError(''); setReadinessBusy(true);
    try {
      const result = await request('/v1/publication-readiness', {
        snapshot, rules, require_source_coverage_review: true, ...(asOf ? { as_of: asOf } : {}),
      });
      if (typeof result.ready !== 'boolean' || !Array.isArray(result.issues)
        || result.issues.some(issue => typeof issue !== 'string')
        || result.reviewer_identities_authenticated !== false || result.signed_snapshot_published !== false
        || !(result.source_citation_review === null || isSourceCitationReview(result.source_citation_review))) {
        throw new Error('The API returned a readiness response that did not match the publication contract.');
      }
      if (current === readinessRequestId.current) setReadiness(result as PublicationReadiness);
    } catch (cause) {
      if (current === readinessRequestId.current) setReadinessError(cause instanceof Error ? cause.message : 'Unable to check publication readiness.');
    } finally {
      if (current === readinessRequestId.current) setReadinessBusy(false);
    }
  }

  async function generatePolicyTests() {
    if (!snapshot || !rules || clauseSpanDirty) return;
    setPolicyTests(null); setPolicyTestsError(''); setPolicyTestsBusy(true);
    setPolicyTestReviews({}); setPolicyTestRun(null); setPrepared(null); setApprovals(null); setPublication(null);
    policyTestRunRequestId.current += 1;
    const currentRequest = ++policyTestsRequestId.current;
    try {
      const registry: unknown = parseJsonStrict(testRegistry);
      if (!isJsonObject(registry)) throw new Error('The required-facts registry must be a JSON object.');
      const response = await apiFetch('/v1/policy-test-candidates', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, registry, customer_context: {}, as_of: asOf || null }),
      });
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(isJsonObject(body) && typeof body.detail === 'string' ? body.detail : 'Policy test candidate generation failed.');
      if (!isPolicyTestCandidates(body)) {
        throw new Error('The policy test response did not match the expected format.');
      }
      if (currentRequest === policyTestsRequestId.current) setPolicyTests(body);
    } catch (cause) {
      if (currentRequest === policyTestsRequestId.current) setPolicyTestsError(cause instanceof Error ? cause.message : 'Unable to generate policy test candidates.');
    } finally { if (currentRequest === policyTestsRequestId.current) setPolicyTestsBusy(false); }
  }

  function updatePolicyTestReview(caseId: string, field: keyof PolicyTestReviewDraft, value: string) {
    setPolicyTestReviews(previous => {
      const current = previous[caseId] ?? { reviewerOneId: '', reviewerOneVerdict: '', reviewerTwoId: '',
        reviewerTwoVerdict: '', adjudicatorId: '', adjudicatedVerdict: '', rationale: '' };
      return { ...previous, [caseId]: { ...current, [field]: value } };
    });
    policyTestRunRequestId.current += 1;
    setPolicyTestRunBusy(false);
    setPolicyTestRun(null); setPrepared(null); setApprovals(null); setPublication(null); setProof(null);
    setStatus(''); setError('');
  }

  function reviewedPolicyTestInput(): { registry: JsonObject; candidate_suite: JsonObject } {
    if (!policyTests) throw new Error('Generate policy test candidates before reviewing them.');
    const registry: unknown = parseJsonStrict(testRegistry);
    if (!isJsonObject(registry)) throw new Error('The required-facts registry must be a JSON object.');
    const cases = policyTests.cases.map(item => {
      const draft = policyTestReviews[item.case_id];
      if (!draft?.reviewerOneId.trim() || !draft.reviewerOneVerdict || !draft.reviewerTwoId.trim() || !draft.reviewerTwoVerdict) {
        throw new Error(`Complete two reviewer decisions for ${item.case_id}.`);
      }
      const disagree = draft.reviewerOneVerdict !== draft.reviewerTwoVerdict;
      if (disagree && (!draft.adjudicatorId.trim() || !draft.adjudicatedVerdict || !draft.rationale.trim())) {
        throw new Error(`Resolve the disagreement for ${item.case_id} with a distinct adjudicator, verdict, and rationale.`);
      }
      return { ...item, review: {
        reviewer_decisions: [
          { reviewer_id: draft.reviewerOneId.trim(), verdict: draft.reviewerOneVerdict },
          { reviewer_id: draft.reviewerTwoId.trim(), verdict: draft.reviewerTwoVerdict },
        ],
        adjudication: disagree ? { reviewer_id: draft.adjudicatorId.trim(), verdict: draft.adjudicatedVerdict,
          rationale: draft.rationale.trim() } : null,
      } };
    });
    return { registry, candidate_suite: { ...policyTests, cases } };
  }

  async function runPolicyTests() {
    if (!snapshot || !rules || !policyTests || !policyTests.cases.length) return;
    const currentRequest = ++policyTestRunRequestId.current;
    setPolicyTestRun(null); setPolicyTestRunBusy(true); setPolicyTestsError('');
    try {
      const reviewedSuite = reviewedPolicyTestInput();
      const response = await apiFetch('/v1/policy-tests/run', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, ...reviewedSuite,
          customer_context: {}, as_of: asOf || null }),
      });
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Reviewed policy tests could not run.'));
      const validatedRun = parsePolicyTestRun(body);
      if (currentRequest === policyTestRunRequestId.current) {
        setPolicyTestRun(validatedRun);
        if (validatedRun.publication_gate_passed !== true) { setPrepared(null); setApprovals(null); setPublication(null); }
      }
    } catch (cause) {
      if (currentRequest === policyTestRunRequestId.current) {
        setPolicyTestsError(cause instanceof Error ? cause.message : 'Unable to run reviewed policy tests.');
      }
    } finally { if (currentRequest === policyTestRunRequestId.current) setPolicyTestRunBusy(false); }
  }

  function downloadPolicyTests() {
    if (!policyTests) return;
    const url = URL.createObjectURL(new Blob([`${JSON.stringify(policyTests, null, 2)}\n`], { type: 'application/json' }));
    const link = document.createElement('a'); link.href = url; link.download = 'grounded-policy-test-candidates.json'; link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  async function request(path: string, body: JsonObject) {
    const bodyJson = JSON.stringify(body);
    const write = path === '/v1/policy-store/install' || path === '/v1/policy-store/activate'
      || path === '/v1/policy-store/restore';
    let idempotencySupported = false;
    if (write) {
      try {
        const capabilityResponse = await apiFetch('/v1/auth/identity');
        const capability: unknown = await capabilityResponse.json();
        idempotencySupported = capabilityResponse.ok && isJsonObject(capability) && capability.idempotency_enabled === true;
      } catch {
        // Keep the write available when capability discovery is unavailable; omit the optional header.
      }
    }
    const operation = write && idempotencySupported ? `${path}:${await requestFingerprint(bodyJson)}` : '';
    let idempotencyKey: string | undefined;
    if (operation) {
      idempotencyKey = idempotencyKeys.current.get(operation);
      if (!idempotencyKey) {
        idempotencyKey = crypto.randomUUID();
        if (idempotencyKeys.current.size >= 32) {
          const oldest = idempotencyKeys.current.keys().next().value;
          if (oldest) idempotencyKeys.current.delete(oldest);
        }
        idempotencyKeys.current.set(operation, idempotencyKey);
      }
    }
    const response = await apiFetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}) },
      body: bodyJson,
    });
    const result: unknown = await response.json();
    if (!response.ok) {
      throw new Error(apiErrorMessage(result, `Request failed (${response.status}).`));
    }
    const object = asObject(result);
    if (operation) idempotencyKeys.current.delete(operation);
    return object;
  }

  async function prepare(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules || clauseSpanDirty || busy || compileBusy) return;
    if (policyTests?.cases.length && !policyTestRun?.publication_gate_passed) {
      setError('Run and pass every reviewed policy test before preparing approval bytes.'); return;
    }
    setBusy(true); setError(''); setStatus(''); setPrepared(null); setPublication(null); setProof(null);
    try {
      const result = await request('/v1/approval-message', {
        snapshot, rules, require_source_coverage_review: true, ...(asOf ? { as_of: asOf } : {}),
      });
      setPrepared(result as PreparedApproval);
      setStatus('Canonical approval message prepared. Have each authorized reviewer sign these bytes using external key management.');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to prepare the approval message.');
    } finally {
      setBusy(false);
    }
  }

  async function publish(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules || !approvals || !keyring || busy || compileBusy) return;
    if (policyTests?.cases.length && !policyTestRun?.publication_gate_passed) {
      setError('Run and pass every reviewed policy test before creating a publication.'); return;
    }
    setBusy(true); setError(''); setStatus(''); setPublication(null); setProof(null);
    try {
      const testGate = policyTests?.cases.length ? reviewedPolicyTestInput() : {};
      const artifact = await request('/v1/policy-publication', {
        snapshot, rules, approvals, keyring, require_source_coverage_review: true, ...testGate,
        ...(asOf ? { as_of: asOf } : {}),
      }) as Publication;
      const verified = await request('/v1/policy-publication/verify', { publication: artifact, keyring });
      if (verified.valid !== true || verified.publication_hash !== artifact.publication_hash) {
        throw new Error('The API returned a publication that did not pass independent verification.');
      }
      setPublication(artifact);
      setStatus(`Publication verified for reviewers ${(verified.reviewers as string[]).join(', ')}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to create and verify the publication.');
    } finally {
      setBusy(false);
    }
  }

  async function prove(event: React.FormEvent) {
    event.preventDefault();
    if (!publication || !keyring || !proofItemId) return;
    setBusy(true); setError(''); setProof(null);
    try {
      const result = await request('/v1/policy-publication/proof', {
        publication, keyring, kind: proofKind, item_id: proofItemId,
      });
      const verified = await request('/v1/policy-publication/proof/verify', {
        publication, keyring, proof: result.proof as JsonObject,
      });
      if (verified.valid !== true) throw new Error('The inclusion proof did not match the signed Merkle root.');
      setProof(result);
      const proofLabel = proofKind === 'claim_binding' ? 'claim phrase binding' : proofKind;
      setStatus(`Verified ${proofLabel} inclusion for ${proofItemId}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to create and verify the inclusion proof.');
    } finally {
      setBusy(false);
    }
  }

  async function refreshStore() {
    if (!keyring) return;
    setStoreBusy(true); setError('');
    try {
      setStoreState(await request('/v1/policy-store/inspect', { keyring }) as StoreState);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to inspect local policy history.');
    } finally {
      setStoreBusy(false);
    }
  }

  async function downloadStoreBackup() {
    if (!keyring) return;
    setStoreBusy(true); setError('');
    try {
      const backup = await request('/v1/policy-store/backup', { keyring });
      if (typeof backup.backup_hash !== 'string' || !Array.isArray(backup.events) || !Array.isArray(backup.publications)) {
        throw new Error('The API returned an incomplete policy-store backup.');
      }
      const url = URL.createObjectURL(new Blob([`${JSON.stringify(backup, null, 2)}\n`], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url; link.download = `grounded-policy-store-${backup.backup_hash.slice(7, 19)}.json`;
      link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
      setStatus(`Downloaded verified store backup ${backup.backup_hash}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to back up local policy history.');
    } finally { setStoreBusy(false); }
  }

  async function downloadStoreAnchor() {
    if (!keyring) return;
    setStoreBusy(true); setError(''); setStatus('');
    try {
      const anchor = await request('/v1/policy-store/anchor', { anchor_date: storeAnchorDate, keyring });
      if (!isPolicyStoreAnchor(anchor)) throw new Error('The API returned an invalid policy-store anchor.');
      const url = URL.createObjectURL(new Blob([`${JSON.stringify(anchor, null, 2)}\n`], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url; link.download = `grounded-policy-anchor-${anchor.anchor_date}.json`;
      link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
      setStatus(`Downloaded verified policy-store anchor ${anchor.anchor_hash}. Store it in your write-once archive.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to create a policy-store anchor.');
    } finally { setStoreBusy(false); }
  }

  async function loadStoreAnchor(file: File | undefined) {
    setStoreAnchor(null); setError(''); setStatus('');
    if (!file) return;
    try {
      const anchor = asObject(parseJsonStrict(await file.text()));
      if (!isPolicyStoreAnchor(anchor)) throw new Error('The file is not a valid policy-store anchor.');
      setStoreAnchor(anchor);
      setStatus(`Loaded retained policy-store anchor ${anchor.anchor_hash}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to read the policy-store anchor.');
    }
  }

  async function verifyStoreAnchor() {
    if (!keyring || !storeAnchor) return;
    setStoreBusy(true); setError(''); setStatus('');
    try {
      const result = await request('/v1/policy-store/anchor/verify', { anchor: storeAnchor, keyring });
      if (result.valid !== true || result.anchor_hash !== storeAnchor.anchor_hash) {
        throw new Error('The retained anchor did not match the current verified policy history.');
      }
      setStatus(`Verified retained policy-store anchor ${storeAnchor.anchor_hash}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to verify the retained policy-store anchor.');
    } finally { setStoreBusy(false); }
  }

  async function loadStoreBackup(file: File | undefined) {
    setStoreBackup(null); setError(''); setStatus('');
    if (!file) return;
    try {
      setStoreBackup(asObject(parseJsonStrict(await file.text())));
      setStatus(`Loaded policy-store backup ${file.name}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to read the policy-store backup.');
    }
  }

  async function restoreStoreBackup() {
    if (!storeBackup || !keyring) return;
    setStoreBusy(true); setError(''); setStatus('');
    try {
      const result = await request('/v1/policy-store/restore', { backup: storeBackup, keyring });
      if (result.restored !== true || typeof result.configured_store_dir !== 'string') {
        throw new Error('The API did not confirm a staged policy-store restore.');
      }
      setStatus(`Backup verified and restored to ${result.configured_store_dir}. Point GROUNDED_POLICY_STORE_DIR there and restart the API to activate it.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to restore the policy-store backup.');
    } finally { setStoreBusy(false); }
  }

  async function installInStore() {
    if (!publication || !keyring) return;
    setStoreBusy(true); setError('');
    try {
      const result = await request('/v1/policy-store/install', { publication, keyring });
      setStatus(`Local store action: ${String(result.action)}.`);
      setStoreState(await request('/v1/policy-store/inspect', { keyring }) as StoreState);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to install the publication in local history.');
    } finally {
      setStoreBusy(false);
    }
  }

  async function rollbackInStore(publicationHash: string) {
    if (!keyring) return;
    setStoreBusy(true); setError('');
    try {
      await request('/v1/policy-store/activate', { publication_hash: publicationHash, keyring });
      setStoreState(await request('/v1/policy-store/inspect', { keyring }) as StoreState);
      setStatus(`Local policy history now activates ${publicationHash}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to roll back local policy history.');
    } finally {
      setStoreBusy(false);
    }
  }

  async function resolveInStore(event: React.FormEvent) {
    event.preventDefault();
    if (!keyring || !resolutionAt) return;
    setStoreBusy(true); setError(''); setResolvedPublication(null);
    try {
      const result = await request('/v1/policy-store/resolve', {
        keyring, timestamp: new Date(resolutionAt).toISOString(),
      });
      setResolvedPublication(result.publication as Publication);
      setHistoricalDiagnostic(null);
      setStatus(`Resolved activation event ${String((result.activation_event as JsonObject).recorded_at)}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to resolve policy history at that time.');
    } finally {
      setStoreBusy(false);
    }
  }

  async function diagnoseAtResolvedPolicy(event: React.FormEvent) {
    event.preventDefault();
    if (!keyring || !resolutionAt || !resolvedPublication) return;
    setDiagnosticBusy(true); setError(''); setHistoricalDiagnostic(null);
    try {
      const claim = asObject(parseJsonStrict(historicalClaim));
      const registry = asObject(parseJsonStrict(historicalRegistry));
      setHistoricalDiagnostic(await request('/v1/policy-store/claim-diagnostic', {
        keyring, timestamp: new Date(resolutionAt).toISOString(), claim, registry,
      }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to diagnose against the historical policy.');
    } finally { setDiagnosticBusy(false); }
  }

  async function diagnosePhraseAtResolvedPolicy(event: React.FormEvent) {
    event.preventDefault();
    if (!keyring || !resolutionAt || !resolvedPublication || !historicalAnswer.trim()) return;
    setDiagnosticBusy(true); setError(''); setHistoricalDiagnostic(null);
    try {
      const parsedContext = asObject(parseJsonStrict(historicalContext));
      setHistoricalDiagnostic(await request('/v1/policy-store/phrase-diagnostic', {
        keyring, timestamp: new Date(resolutionAt).toISOString(), answer: historicalAnswer, customer_context: parsedContext,
      }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to diagnose the phrase against the historical policy.');
    } finally { setDiagnosticBusy(false); }
  }

  function download() {
    if (!publication) return;
    const url = URL.createObjectURL(new Blob([`${JSON.stringify(publication, null, 2)}\n`], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url; link.download = `policy-publication-${publication.bundle_hash.slice(7, 19)}.json`;
    link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  function downloadDraft(kind: 'snapshot' | 'rules') {
    const value = kind === 'snapshot' ? snapshot : rules;
    if (!value) return;
    const fallback = kind === 'snapshot' ? 'draft-snapshot' : 'draft-rules';
    const sourceId = kind === 'snapshot' ? value.snapshot_id : undefined;
    const safeId = typeof sourceId === 'string' ? sourceId.replaceAll(/[^a-zA-Z0-9._-]/g, '_') : fallback;
    const url = URL.createObjectURL(new Blob([`${JSON.stringify(value, null, 2)}\n`], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url; link.download = `${safeId}.json`; link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  function downloadProof() {
    if (!proof) return;
    const result = proof.proof as JsonObject;
    const filename = `policy-${String(result.kind)}-${String(result.item_id).replaceAll(/[^a-zA-Z0-9._-]/g, '_')}-proof.json`;
    const url = URL.createObjectURL(new Blob([`${JSON.stringify(proof, null, 2)}\n`], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url; link.download = filename; link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  function getLeafIds(kind: 'clause' | 'rule' | 'claim_binding') {
    const values = kind === 'clause' ? snapshot?.clauses : kind === 'rule' ? rules?.rules : rules?.claim_bindings;
    if (!Array.isArray(values)) return [];
    const property = kind === 'clause' ? 'clause_id' : kind === 'rule' ? 'rule_id' : 'binding_id';
    return values.flatMap(value => {
      if (typeof value !== 'object' || value === null || !(property in value) || typeof value[property] !== 'string') return [];
      return [value[property]];
    });
  }

  const editableRules = Array.isArray(rules?.rules) ? rules.rules : null;
  const editableBindings = Array.isArray(rules?.claim_bindings) ? rules.claim_bindings : [];
  const editableCoverageReviews = Array.isArray(rules?.source_coverage_reviews) ? rules.source_coverage_reviews : [];
  const sourceReviewPageCount = Math.ceil(editableCoverageReviews.length / 50);
  const visibleCoverageReviews = editableCoverageReviews.slice(sourceReviewPage * 50, (sourceReviewPage + 1) * 50);
  const editableClauses = Array.isArray(snapshot?.clauses) ? snapshot.clauses : null;
  const sourceClauseText = (clauseId: string) => {
    const clause = editableClauses?.find(item => isJsonObject(item) && item.clause_id === clauseId);
    return isJsonObject(clause) && typeof clause.text === 'string' ? clause.text : null;
  };
  const hasNestedEditorErrors = Object.values(ruleNestedErrors).some(Boolean);

  return <section className="card explorer policy-publication">
    <p className="eyebrow">POLICY STUDIO · APPROVAL</p><h2>Prepare and verify publication</h2>
    <p className="sub">Use externally managed reviewer keys. This workspace prepares the canonical message, checks reviewer signatures, and downloads a verified artifact. It does not deploy policy or store reviewer keys.</p>
    <div className="explorer-grid"><div>
      <form onSubmit={prepare}>
        <div className="policy-draft-editors">
          <div>
            <h3>Draft snapshot</h3>
            <label htmlFor="policy-source-files">COMPILE SOURCE DOCUMENTS</label>
            <input id="policy-source-files" ref={compileFileInput} type="file" accept=".txt,.pdf,.docx,.html,.htm" multiple
              onChange={event => { setCompileFiles(Array.from(event.target.files ?? [])); setCompileMetadata(''); }} />
            {compileFiles.length > 0 && <p className="sub">Metadata document IDs follow this order: {compileFiles.map((file, index) =>
              <React.Fragment key={`${file.name}-${index}`}>{index ? ', ' : ''}<code>documents/{String(index + 1).padStart(4, '0')}{file.name.includes('.') ? file.name.slice(file.name.lastIndexOf('.')).toLowerCase() : ''}</code></React.Fragment>)}</p>}
            <label htmlFor="policy-upload-metadata">OPTIONAL COMPLETE DOCUMENT METADATA JSON</label>
            <textarea id="policy-upload-metadata" value={compileMetadata} onChange={event => setCompileMetadata(event.target.value)} rows={5} spellCheck={false}
              placeholder={'{"schema_version":"0.1","documents":{"documents/0001.pdf":{"owner":"Policy team","effective":{"from":"2026-01-01","to":null},"precedence":0}}}'} />
            <p className="sub">If supplied, the manifest must include a valid owner, effective date range, and precedence for every selected file.</p>
            <div className="guided-rule-fields">
              <div className="guided-rule-field"><label htmlFor="policy-pdf-parser">PDF EXTRACTION</label>
                <select id="policy-pdf-parser" value={pdfParser} onChange={event => setPdfParser(event.target.value === 'docling' ? 'docling' : 'pypdf')}>
                  <option value="pypdf">Embedded text (pypdf)</option><option value="docling">Local OCR and layout (Docling)</option>
                </select>
              </div>
              {pdfParser === 'docling' && <div className="guided-rule-field">
                <label htmlFor="policy-pdf-ocr-language">OCR LANGUAGE</label>
                <input id="policy-pdf-ocr-language" value={pdfOcrLanguage} maxLength={64} autoCapitalize="off" spellCheck={false}
                  onChange={event => setPdfOcrLanguage(event.target.value)} placeholder="iso:en" />
                <p className="sub">One BCP-47 language tag, such as <code>iso:en</code> or <code>iso:fr</code>. The engine and language are recorded in the draft snapshot.</p>
              </div>}
              <div className="guided-rule-field"><span>UPLOAD</span><button type="button" disabled={!compileFiles.length || compileBusy || busy}
                onClick={() => void compileUploadedFiles()}>{compileBusy ? 'Compiling…' : `Compile ${compileFiles.length || ''} source files`}</button></div>
            </div>
            <p className="sub">Uploads are compiled in temporary server staging and deleted after the draft is returned. The API request limit defaults to 16 MiB; administrators can raise <code>GROUNDED_MAX_REQUEST_BYTES</code> for larger files. Compilation does not extract or approve rules.</p>
            <label htmlFor="publication-snapshot">LOAD SNAPSHOT JSON</label>
            <input id="publication-snapshot" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'snapshot', setSnapshot, true)} />
            <div className="rule-editor-toolbar">
              <button type="button" disabled={!snapshot} aria-pressed={snapshotEditorMode === 'guided'} onClick={() => setSnapshotEditorMode(mode => mode === 'guided' ? 'json' : 'guided')}>
                {snapshotEditorMode === 'guided' ? 'Edit raw snapshot JSON' : 'Use guided clause fields'}
              </button>
            </div>
            {snapshotEditorMode === 'json' || !snapshot ? <>
              <label htmlFor="publication-snapshot-editor">EDIT SNAPSHOT JSON</label>
              <textarea id="publication-snapshot-editor" value={snapshotDraft} onChange={event => updateDraft('snapshot', event.target.value)} rows={12} spellCheck={false} aria-invalid={Boolean(draftErrors.snapshot)} aria-describedby={draftErrors.snapshot ? 'publication-snapshot-error' : undefined} placeholder="Load a snapshot JSON file or paste a draft snapshot here." />
            </> : editableClauses ? <div className="guided-clause-list" aria-label="Guided source clause editor">
              <p className="sub">Adjust each clause’s source boundaries using zero-based Unicode character offsets. Source document text stays unchanged; edits are rejected if they overlap another clause, cross a PDF page or structural block, or invalidate a rule citation.</p>
              {editableClauses.map((item, index) => {
                const clause = isJsonObject(item) ? item : {};
                const clauseId = typeof clause.clause_id === 'string' ? clause.clause_id : `Clause ${index + 1}`;
                const span = Array.isArray(clause.chars) && clause.chars.length === 2 && clause.chars.every(Number.isInteger)
                  ? clause.chars as [number, number] : null;
                const text = typeof clause.text === 'string' ? clause.text : '';
                const draft = clauseSpanDrafts[clauseId] ?? (span ? { start: String(span[0]), end: String(span[1]) } : { start: '', end: '' });
                const documentText = Array.isArray(snapshot?.documents)
                  ? snapshot.documents.map(value => isJsonObject(value) && value.document_id === clause.document_id ? value.text : null).find(value => typeof value === 'string')
                  : null;
                const previewStart = Number(draft.start); const previewEnd = Number(draft.end);
                const preview = typeof documentText === 'string' && Number.isInteger(previewStart) && Number.isInteger(previewEnd)
                  ? documentText.slice(previewStart, previewEnd) : '';
                return <fieldset className="guided-rule guided-clause" key={`${index}-${clauseId}`}>
                  <legend>{clauseId}</legend>
                  <p className="sub">{typeof clause.document_id === 'string' ? clause.document_id : 'Source document unavailable'}{typeof clause.page === 'number' ? ` · page ${clause.page}` : ''}{Array.isArray(clause.source_path) ? ` · structural path ${(clause.source_path as unknown[]).join('/')}` : ''}</p>
                  <label htmlFor={`clause-${index}-text`}>SOURCE TEXT · READ ONLY</label>
                  <textarea id={`clause-${index}-text`} value={text} readOnly rows={Math.min(8, Math.max(2, text.split('\n').length))} />
                  <div className="guided-rule-fields">
                    <div className="guided-rule-field"><label htmlFor={`clause-${index}-start`}>SOURCE START OFFSET</label>
                      <input id={`clause-${index}-start`} type="number" min={0} value={draft.start} disabled={!span || clauseSpanBusy} onChange={event => span && editClauseSpanDraft(clauseId, 'start', event.target.value, span)} /></div>
                    <div className="guided-rule-field"><label htmlFor={`clause-${index}-end`}>SOURCE END OFFSET</label>
                      <input id={`clause-${index}-end`} type="number" min={1} value={draft.end} disabled={!span || clauseSpanBusy} onChange={event => span && editClauseSpanDraft(clauseId, 'end', event.target.value, span)} /></div>
                  </div>
                  <p className="sub" aria-live="polite"><strong>Revised source excerpt preview:</strong> {preview || 'The current offsets do not select non-empty text.'}</p>
                  <button type="button" disabled={!span || !rules || dirtyClauseId !== clauseId || !clauseSpanDirty || clauseSpanBusy} onClick={() => saveClauseSpan(clauseId, draft.start, draft.end)}>
                    {clauseSpanBusy ? 'Saving clause…' : 'Save revised source span'}
                  </button>
                </fieldset>;
              })}
              {clauseSpanError && <p className="error" role="alert">{clauseSpanError}</p>}
              {clauseSpanDirty && <p className="sub" role="status">Unsaved clause offsets invalidate readiness, tests, and publication artifacts. Save this span before continuing.</p>}
            </div> : <p className="error" role="alert">The snapshot must contain a clauses array. Switch to raw JSON to correct the draft.</p>}
            {draftErrors.snapshot && <p id="publication-snapshot-error" className="error" role="alert">Snapshot JSON: {draftErrors.snapshot}</p>}
            <button type="button" disabled={!snapshot || clauseSpanDirty} onClick={() => downloadDraft('snapshot')}>Download snapshot draft</button>
          </div>
          <div>
            <h3>Rules</h3>
            <label htmlFor="publication-rules">LOAD RULES JSON</label>
            <input id="publication-rules" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'rules', setRules, true)} />
            <div className="rule-editor-toolbar">
              <button type="button" disabled={!rules} aria-pressed={ruleEditorMode === 'guided'} onClick={() => {
                setRuleEditorMode(mode => mode === 'guided' ? 'json' : 'guided');
                setRuleNestedDrafts({}); setRuleNestedErrors({});
              }}>{ruleEditorMode === 'guided' ? 'Edit raw rules JSON' : 'Use guided rule fields'}</button>
              {ruleEditorMode === 'guided' && editableRules && <button type="button" disabled={hasNestedEditorErrors} onClick={addRule}>Add rule</button>}
            </div>
            {ruleEditorMode === 'json' || !rules ? <>
              <label htmlFor="publication-rules-editor">EDIT RULES JSON</label>
              <textarea id="publication-rules-editor" value={rulesDraft} onChange={event => updateDraft('rules', event.target.value)} rows={12} spellCheck={false} aria-invalid={Boolean(draftErrors.rules)} aria-describedby={draftErrors.rules ? 'publication-rules-error' : undefined} placeholder="Load rules JSON or paste a draft rule set here." />
            </> : editableRules ? <div className="guided-rule-list" aria-label="Guided rule fields">
              {editableRules.map((item, index) => {
                const rule = isJsonObject(item) ? item : {};
                const review = isJsonObject(rule.review) ? rule.review : {};
                const ruleId = typeof rule.rule_id === 'string' ? rule.rule_id : `Rule ${index + 1}`;
                const textInput = (field: string, label: string, placeholder: string) => <div className="guided-rule-field" key={field}>
                  <label htmlFor={`rule-${index}-${field}`}>{label}</label>
                  <input id={`rule-${index}-${field}`} value={typeof rule[field] === 'string' ? rule[field] as string : ''} placeholder={placeholder} onChange={event => updateRule(index, field, event.target.value)} />
                </div>;
                const enumInput = (field: string, label: string, options: string[]) => <div className="guided-rule-field" key={field}>
                  <label htmlFor={`rule-${index}-${field}`}>{label}</label>
                  <select id={`rule-${index}-${field}`} value={typeof rule[field] === 'string' ? rule[field] as string : ''} onChange={event => updateRule(index, field, event.target.value)}>
                    <option value="">Choose…</option>{options.map(option => <option key={option} value={option}>{option.replaceAll('_', ' ')}</option>)}
                  </select>
                </div>;
                const nestedInput = (field: string, label: string, defaultValue: unknown) => {
                  const key = `${index}:${field}`;
                  const value = ruleNestedDrafts[key] ?? JSON.stringify(rule[field] ?? defaultValue, null, 2);
                  return <div className="guided-rule-field guided-rule-wide" key={field}>
                    <label htmlFor={`rule-${index}-${field}`}>{label} JSON</label>
                    <textarea id={`rule-${index}-${field}`} value={value} rows={3} spellCheck={false} aria-invalid={Boolean(ruleNestedErrors[key])} aria-describedby={ruleNestedErrors[key] ? `rule-${index}-${field}-error` : undefined} onChange={event => editNestedRuleField(index, field, event.target.value)} />
                    {ruleNestedErrors[key] && <span id={`rule-${index}-${field}-error`} className="error" role="alert">{ruleNestedErrors[key]}</span>}
                  </div>;
                };
                return <fieldset className="guided-rule" key={`${index}-${ruleId}`}>
                  <legend>{ruleId}</legend>
                  <div className="guided-rule-fields">
                    {textInput('rule_id', 'RULE ID', 'refunds/R-4.2')}
                    {enumInput('kind', 'RULE KIND', ['PERMISSION', 'OBLIGATION', 'PROHIBITION', 'DEFINITION', 'FACT'])}
                    {textInput('subject', 'SUBJECT', 'customer')}
                    {textInput('action', 'ACTION', 'receive_refund')}
                    {textInput('object', 'OBJECT', 'item')}
                    {enumInput('materiality', 'MATERIALITY', ['money', 'time_limit', 'eligibility', 'legal_right', 'procedure', 'informational'])}
                    <div className="guided-rule-field">
                      <label htmlFor={`rule-${index}-review-status`}>REVIEW STATUS</label>
                      <select id={`rule-${index}-review-status`} value={typeof review.status === 'string' ? review.status : ''} onChange={event => updateRule(index, 'review', { ...review, status: event.target.value })}>
                        <option value="proposed">proposed</option><option value="approved">approved</option><option value="rejected">rejected</option>
                      </select>
                    </div>
                    <div className="guided-rule-field guided-rule-wide">
                      <label htmlFor={`rule-${index}-reviewers`}>REVIEWER IDS (COMMA SEPARATED)</label>
                      <input id={`rule-${index}-reviewers`} value={Array.isArray(review.by) ? review.by.filter(value => typeof value === 'string').join(', ') : ''} onChange={event => updateRule(index, 'review', { ...review, by: event.target.value.split(',').map(value => value.trim()).filter(Boolean) })} placeholder="reviewer-a, reviewer-b" />
                    </div>
                  </div>
                  <details className="guided-rule-advanced">
                    <summary>Conditions, scope, exceptions, and source pointers</summary>
                    <div className="guided-rule-fields">
                      {nestedInput('conditions', 'CONDITIONS', [])}
                      {nestedInput('applies_to', 'APPLIES TO', {})}
                      {nestedInput('exceptions', 'EXCEPTIONS', [])}
                      {nestedInput('overridden_by', 'OVERRIDDEN BY', [])}
                      {nestedInput('effective', 'EFFECTIVE DATE RANGE', {})}
                      {nestedInput('source', 'SOURCE POINTERS', [])}
                    </div>
                  </details>
                  <button type="button" className="secondary" disabled={hasNestedEditorErrors} onClick={() => removeRule(index)}>Remove rule</button>
                </fieldset>;
              })}
              {editableRules.length === 0 && <p className="sub">No rules yet. Add a rule or switch to raw JSON to edit the ontology and claim bindings.</p>}
              <section className="guided-binding-list" aria-label="Source coverage reviews">
                <div className="rule-editor-toolbar"><h3>Source clause coverage reviews</h3>
                  {(editableCoverageReviews.length < (editableClauses?.length ?? 0)) && <button type="button" disabled={!snapshot || !Array.isArray(snapshot.clauses) || (editableClauses?.length ?? 0) > 10000} onClick={initializeSourceCoverageReviews}>Add missing clause review records</button>}
                </div>
            <p className="sub">The dashboard requires a signed completeness review for every source clause before publication. Classify each as governing, non-governing, or unresolved. Governing clauses must link to rules whose citation spans cover the full clause. Non-governing clauses need a rationale. Each clause needs two reviewers, and every publication signer must be listed in each review. Rule edits reset these approvals.</p>
                {visibleCoverageReviews.map((entry, offset) => {
                  const index = sourceReviewPage * 50 + offset;
                  const review = isJsonObject(entry) ? entry : {};
                  const approval = isJsonObject(review.review) ? review.review : {};
                  const clauseId = typeof review.clause_id === 'string' ? review.clause_id : `Clause review ${index + 1}`;
                  return <fieldset className="guided-rule" key={`${index}-${clauseId}`}>
                    <legend>{clauseId}</legend>
                    {sourceClauseText(clauseId) && <p className="sub">{sourceClauseText(clauseId)}</p>}
                    <div className="guided-rule-fields">
                      <div className="guided-rule-field"><label htmlFor={`source-review-${index}-disposition`}>DISPOSITION</label>
                        <select id={`source-review-${index}-disposition`} value={typeof review.disposition === 'string' ? review.disposition : 'UNRESOLVED'} onChange={event => updateSourceCoverageReview(index, 'disposition', event.target.value)}>
                          <option value="UNRESOLVED">Unresolved</option><option value="GOVERNING">Governing policy</option><option value="NON_GOVERNING">Non-governing text</option>
                        </select>
                      </div>
                      <div className="guided-rule-field guided-rule-wide"><label htmlFor={`source-review-${index}-rules`}>LINKED RULE IDS (COMMA SEPARATED)</label>
                        <input id={`source-review-${index}-rules`} value={Array.isArray(review.rule_ids) ? review.rule_ids.filter(value => typeof value === 'string').join(', ') : ''} onChange={event => updateSourceCoverageReview(index, 'rule_ids', event.target.value.split(',').map(id => id.trim()).filter(Boolean))} placeholder="policy/R-1, policy/R-2" />
                      </div>
                      <div className="guided-rule-field guided-rule-wide"><label htmlFor={`source-review-${index}-rationale`}>REVIEW RATIONALE</label>
                        <textarea id={`source-review-${index}-rationale`} value={typeof review.rationale === 'string' ? review.rationale : ''} rows={2} maxLength={4000} onChange={event => updateSourceCoverageReview(index, 'rationale', event.target.value)} placeholder="Required when marking this clause non-governing." />
                      </div>
                      <div className="guided-rule-field"><label htmlFor={`source-review-${index}-status`}>REVIEW STATUS</label>
                        <select id={`source-review-${index}-status`} value={typeof approval.status === 'string' ? approval.status : 'proposed'} onChange={event => updateSourceCoverageReviewers(index, 'status', event.target.value)}>
                          <option value="proposed">proposed</option><option value="approved">approved</option><option value="rejected">rejected</option>
                        </select>
                      </div>
                      <div className="guided-rule-field guided-rule-wide"><label htmlFor={`source-review-${index}-reviewers`}>REVIEWER IDS (COMMA SEPARATED)</label>
                        <input id={`source-review-${index}-reviewers`} value={Array.isArray(approval.by) ? approval.by.filter(value => typeof value === 'string').join(', ') : ''} onChange={event => updateSourceCoverageReviewers(index, 'by', event.target.value)} placeholder="reviewer-a, reviewer-b" />
                      </div>
                    </div>
                  </fieldset>;
                })}
                {sourceReviewPageCount > 1 && <div className="rule-editor-toolbar" aria-label="Source review pages">
                  <button type="button" disabled={sourceReviewPage === 0} onClick={() => setSourceReviewPage(page => Math.max(0, page - 1))}>Previous 50 clauses</button>
                  <span className="sub">Page {sourceReviewPage + 1} of {sourceReviewPageCount}</span>
                  <button type="button" disabled={sourceReviewPage + 1 >= sourceReviewPageCount} onClick={() => setSourceReviewPage(page => Math.min(sourceReviewPageCount - 1, page + 1))}>Next 50 clauses</button>
                </div>}
                {editableCoverageReviews.length > 0 && <p className="sub">{editableCoverageReviews.length} of {editableClauses?.length ?? 0} source clause review records exist. The readiness report will show missing, unresolved, and unapproved reviews.</p>}
                {(editableClauses?.length ?? 0) > 10000 && <p className="error" role="alert">This review format supports up to 10,000 source clauses. Split the source into smaller policy snapshots before publication.</p>}
              </section>
              {rules && <section className="guided-binding-list" aria-label="Guided claim phrase bindings">
                <div className="rule-editor-toolbar"><h3>Claim phrase bindings</h3><button type="button" disabled={hasNestedEditorErrors} onClick={addBinding}>Add claim phrase binding</button></div>
                <p className="sub">A binding maps one exact answer phrase to a structured claim and required-facts registry. Each binding needs independent reviewer approval.</p>
                {editableBindings.map((item, index) => {
                  const binding = isJsonObject(item) ? item : {};
                  const claim = isJsonObject(binding.claim) ? binding.claim : {};
                  const registry = isJsonObject(binding.registry) ? binding.registry : {};
                  const requiredMentions = Array.isArray(registry.must_mention)
                    ? registry.must_mention.filter(isJsonObject) : [];
                  const review = isJsonObject(binding.review) ? binding.review : {};
                  const bindingId = typeof binding.binding_id === 'string' ? binding.binding_id : `Binding ${index + 1}`;
                  const bindingTextInput = (field: string, label: string, value: unknown, placeholder: string, onChange: (value: string) => void) => <div className="guided-rule-field">
                    <label htmlFor={`binding-${index}-${field}`}>{label}</label>
                    <input id={`binding-${index}-${field}`} value={typeof value === 'string' ? value : ''} placeholder={placeholder} onChange={event => onChange(event.target.value)} />
                  </div>;
                  const bindingNestedInput = (field: 'conditions' | 'registry', label: string, value: unknown, defaultValue: unknown) => {
                    const key = `binding:${index}:${field}`;
                    const source = ruleNestedDrafts[key] ?? JSON.stringify(value ?? defaultValue, null, 2);
                    return <div className="guided-rule-field guided-rule-wide">
                      <label htmlFor={`binding-${index}-${field}`}>{label} JSON</label>
                      <textarea id={`binding-${index}-${field}`} value={source} rows={3} spellCheck={false} aria-invalid={Boolean(ruleNestedErrors[key])} aria-describedby={ruleNestedErrors[key] ? `binding-${index}-${field}-error` : undefined} onChange={event => editNestedBindingField(index, field, event.target.value)} />
                      {ruleNestedErrors[key] && <span id={`binding-${index}-${field}-error`} className="error" role="alert">{ruleNestedErrors[key]}</span>}
                    </div>;
                  };
                  return <fieldset className="guided-rule" key={`${index}-${bindingId}`}>
                    <legend>{bindingId}</legend>
                    <div className="guided-rule-fields">
                      {bindingTextInput('binding_id', 'BINDING ID', binding.binding_id, 'refunds/refund-window-v1', value => updateBinding(index, 'binding_id', value))}
                      <div className="guided-rule-field guided-rule-wide">
                        <label htmlFor={`binding-${index}-phrase`}>EXACT ANSWER PHRASE</label>
                        <textarea id={`binding-${index}-phrase`} value={typeof binding.phrase === 'string' ? binding.phrase : ''} rows={2} maxLength={2000} onChange={event => updateBinding(index, 'phrase', event.target.value)} />
                      </div>
                      {bindingTextInput('subject', 'CLAIM SUBJECT', claim.subject, 'customer', value => updateBindingClaim(index, 'subject', value))}
                      {bindingTextInput('action', 'CLAIM ACTION', claim.action, 'receive_refund', value => updateBindingClaim(index, 'action', value))}
                      {bindingTextInput('object', 'CLAIM OBJECT', claim.object, 'item', value => updateBindingClaim(index, 'object', value))}
                      <div className="guided-rule-field">
                        <label htmlFor={`binding-${index}-review-status`}>REVIEW STATUS</label>
                        <select id={`binding-${index}-review-status`} value={typeof review.status === 'string' ? review.status : ''} onChange={event => updateBinding(index, 'review', { ...review, status: event.target.value })}>
                          <option value="proposed">proposed</option><option value="approved">approved</option><option value="rejected">rejected</option>
                        </select>
                      </div>
                      <div className="guided-rule-field guided-rule-wide">
                        <label htmlFor={`binding-${index}-reviewers`}>REVIEWER IDS (COMMA SEPARATED)</label>
                        <input id={`binding-${index}-reviewers`} value={Array.isArray(review.by) ? review.by.filter(value => typeof value === 'string').join(', ') : ''} onChange={event => updateBinding(index, 'review', { ...review, by: event.target.value.split(',').map(value => value.trim()).filter(Boolean) })} placeholder="reviewer-a, reviewer-b" />
                      </div>
                    </div>
                    <details className="guided-rule-advanced">
                      <summary>Claim conditions and required-facts registry</summary>
                      <div className="guided-rule-fields">
                        {bindingNestedInput('conditions', 'CLAIM CONDITIONS', claim.conditions, [])}
                        <div className="guided-rule-field guided-rule-wide">
                          <div className="rule-editor-toolbar"><p className="label">MANDATORY ANSWER FACTS</p><button type="button" onClick={() => addBindingRequiredMention(index)}>Add required fact</button></div>
                          <p className="sub">Map each fact to one approved unconditional obligation. Phrase variants use normalized exact matching; negation and equivalent wording are not interpreted.</p>
                          {requiredMentions.map((mention, mentionIndex) => <fieldset className="guided-rule" key={`${String(mention.id)}-${mentionIndex}`}>
                            <legend>{typeof mention.id === 'string' && mention.id ? mention.id : `Required fact ${mentionIndex + 1}`}</legend>
                            <div className="guided-rule-fields">
                              {(['id', 'rule_id', 'fact'] as const).map(field => <div className="guided-rule-field guided-rule-wide" key={field}>
                                <label htmlFor={`binding-${index}-must-mention-${mentionIndex}-${field}`}>{field === 'id' ? 'STABLE FACT ID' : field === 'rule_id' ? 'OBLIGATION RULE ID' : 'REQUIRED FACT'}</label>
                                <input id={`binding-${index}-must-mention-${mentionIndex}-${field}`}
                                  value={typeof mention[field] === 'string' ? mention[field] as string : ''}
                                  onChange={event => editBindingRequiredMention(index, mentionIndex, field, event.target.value)} />
                              </div>)}
                              <div className="guided-rule-field guided-rule-wide">
                                <label htmlFor={`binding-${index}-must-mention-${mentionIndex}-phrases`}>APPROVED EXACT PHRASE VARIANTS (ONE PER LINE)</label>
                                <textarea id={`binding-${index}-must-mention-${mentionIndex}-phrases`}
                                  value={Array.isArray(mention.phrases) ? mention.phrases.filter((phrase): phrase is string => typeof phrase === 'string').join('\n') : ''}
                                  rows={3} spellCheck={false}
                                  onChange={event => editBindingRequiredMention(index, mentionIndex, 'phrases', event.target.value)} />
                              </div>
                            </div>
                            <button type="button" className="secondary" onClick={() => removeBindingRequiredMention(index, mentionIndex)}>Remove required fact</button>
                          </fieldset>)}
                          {requiredMentions.length === 0 && <p className="sub">No mandatory facts registered for this answer phrase.</p>}
                        </div>
                        {bindingNestedInput('registry', 'REQUIRED-FACTS REGISTRY', binding.registry, { conditions: [], exception_ids: [] })}
                      </div>
                    </details>
                    <button type="button" className="secondary" disabled={hasNestedEditorErrors} onClick={() => removeBinding(index)}>Remove binding</button>
                  </fieldset>;
                })}
                {editableBindings.length === 0 && <p className="sub">No phrase bindings yet. Add one after the rule scope and required facts have been reviewed.</p>}
                <p className="sub">Ontology values remain editable in raw JSON mode.</p>
              </section>}
            </div> : <p className="error" role="alert">The rules property must be an array. Switch to raw JSON to correct the draft.</p>}
            {draftErrors.rules && <p id="publication-rules-error" className="error" role="alert">Rules JSON: {draftErrors.rules}</p>}
            <button type="button" disabled={!rules || hasNestedEditorErrors} onClick={() => downloadDraft('rules')}>Download rules draft</button>
          </div>
        </div>
        <label htmlFor="publication-as-of">POLICY EFFECTIVE DATE (OPTIONAL)</label>
        <input id="publication-as-of" type="date" value={asOf} onChange={event => {
          readinessRequestId.current += 1; setReadiness(null); setReadinessBusy(false); setReadinessError('');
          policyTestsRequestId.current += 1; policyTestRunRequestId.current += 1;
          setPolicyTests(null); setPolicyTestsError(''); setPolicyTestsBusy(false); setPolicyTestReviews({}); setPolicyTestRun(null); setPolicyTestRunBusy(false);
          setAsOf(event.target.value); setPrepared(null); setApprovals(null); setKeyring(null); setPublication(null); setProof(null); setStatus(''); setError('');
        }} />
        <section className="evidence policy-test-review" aria-label="Policy test candidates">
          <p className="label">DRAFT POLICY TESTS</p>
          <p className="sub">Generate structured test candidates from these rules and a required-facts registry. They are review material, not policy-coverage or natural-language evaluation evidence.</p>
          <label htmlFor="publication-test-registry">REQUIRED-FACTS REGISTRY JSON</label>
          <textarea id="publication-test-registry" value={testRegistry} rows={4} spellCheck={false} onChange={event => {
            policyTestsRequestId.current += 1; policyTestRunRequestId.current += 1;
            setTestRegistry(event.target.value); setPolicyTests(null); setPolicyTestsError(''); setPolicyTestsBusy(false);
            setPolicyTestReviews({}); setPolicyTestRun(null); setPolicyTestRunBusy(false);
            setPrepared(null); setApprovals(null); setPublication(null); setProof(null);
          }} />
          <button type="button" disabled={!snapshot || !rules || clauseSpanDirty || policyTestsBusy || hasNestedEditorErrors} onClick={generatePolicyTests}>
            {policyTestsBusy ? 'Generating…' : 'Generate draft policy tests'}
          </button>
          {policyTestsError && <p className="error" role="alert">{policyTestsError}</p>}
          {policyTests && <div role="status" aria-live="polite">
            <strong>Draft policy tests · {policyTests.summary.generated} generated · {policyTests.summary.excluded} excluded</strong>
            <p className="sub">Natural-language coverage, policy coverage, and registry review remain unverified. Every case requires policy-owner review.</p>
            <button type="button" onClick={downloadPolicyTests}>Download candidate JSON</button>
            {policyTests.cases.map(item => <div className="evidence" key={item.case_id}>
              <span>{item.scenario.replaceAll('_', ' ')} · expected {item.expected_diagnostic_verdict}</span>
              <pre>{JSON.stringify(item.claim, null, 2)}</pre>
              <fieldset>
                <legend>Independent structured verdict review · {item.case_id}</legend>
                <label htmlFor={`policy-test-r1-${item.case_id}`}>REVIEWER 1 ID</label>
                <input id={`policy-test-r1-${item.case_id}`} value={policyTestReviews[item.case_id]?.reviewerOneId ?? ''}
                  onChange={event => updatePolicyTestReview(item.case_id, 'reviewerOneId', event.target.value)} />
                <label htmlFor={`policy-test-v1-${item.case_id}`}>REVIEWER 1 VERDICT</label>
                <select id={`policy-test-v1-${item.case_id}`} value={policyTestReviews[item.case_id]?.reviewerOneVerdict ?? ''}
                  onChange={event => updatePolicyTestReview(item.case_id, 'reviewerOneVerdict', event.target.value)}>
                  <option value="">Choose verdict</option>{POLICY_DIAGNOSTIC_VERDICTS.map(verdict => <option key={verdict}>{verdict}</option>)}
                </select>
                <label htmlFor={`policy-test-r2-${item.case_id}`}>REVIEWER 2 ID</label>
                <input id={`policy-test-r2-${item.case_id}`} value={policyTestReviews[item.case_id]?.reviewerTwoId ?? ''}
                  onChange={event => updatePolicyTestReview(item.case_id, 'reviewerTwoId', event.target.value)} />
                <label htmlFor={`policy-test-v2-${item.case_id}`}>REVIEWER 2 VERDICT</label>
                <select id={`policy-test-v2-${item.case_id}`} value={policyTestReviews[item.case_id]?.reviewerTwoVerdict ?? ''}
                  onChange={event => updatePolicyTestReview(item.case_id, 'reviewerTwoVerdict', event.target.value)}>
                  <option value="">Choose verdict</option>{POLICY_DIAGNOSTIC_VERDICTS.map(verdict => <option key={verdict}>{verdict}</option>)}
                </select>
                {policyTestReviews[item.case_id]?.reviewerOneVerdict && policyTestReviews[item.case_id]?.reviewerTwoVerdict
                  && policyTestReviews[item.case_id].reviewerOneVerdict !== policyTestReviews[item.case_id].reviewerTwoVerdict && <>
                  <p className="sub">Reviewers disagree. A third adjudicator must resolve this case before it can run.</p>
                  <label htmlFor={`policy-test-adjudicator-${item.case_id}`}>ADJUDICATOR ID</label>
                  <input id={`policy-test-adjudicator-${item.case_id}`} value={policyTestReviews[item.case_id]?.adjudicatorId ?? ''}
                    onChange={event => updatePolicyTestReview(item.case_id, 'adjudicatorId', event.target.value)} />
                  <label htmlFor={`policy-test-adjudicated-${item.case_id}`}>ADJUDICATED VERDICT</label>
                  <select id={`policy-test-adjudicated-${item.case_id}`} value={policyTestReviews[item.case_id]?.adjudicatedVerdict ?? ''}
                    onChange={event => updatePolicyTestReview(item.case_id, 'adjudicatedVerdict', event.target.value)}>
                    <option value="">Choose verdict</option>{POLICY_DIAGNOSTIC_VERDICTS.map(verdict => <option key={verdict}>{verdict}</option>)}
                  </select>
                  <label htmlFor={`policy-test-rationale-${item.case_id}`}>ADJUDICATION RATIONALE</label>
                  <textarea id={`policy-test-rationale-${item.case_id}`} value={policyTestReviews[item.case_id]?.rationale ?? ''}
                    onChange={event => updatePolicyTestReview(item.case_id, 'rationale', event.target.value)} />
                </>}
              </fieldset>
            </div>)}
            {policyTests.excluded_candidates.map(item => <p className="sub" key={item.case_id}>{item.case_id}: {item.reason}</p>)}
            {policyTests.cases.length > 0 && <>
              <button type="button" disabled={policyTestRunBusy || clauseSpanDirty} onClick={runPolicyTests}>
                {policyTestRunBusy ? 'Running reviewed tests…' : 'Run reviewed policy tests'}
              </button>
              {policyTestRun && <div role="status" aria-live="polite">
                <strong>{policyTestRun.status} · {policyTestRun.summary.passed}/{policyTestRun.summary.total} structured tests passed</strong>
                <p className="sub">Suite {policyTestRun.suite_hash}. Reviewer identities are caller supplied and unauthenticated. This run does not verify natural-language coverage, policy coverage, or registry quality.</p>
                {policyTestRun.results.map(result => <p className="sub" key={result.case_id}>{result.status} · {result.case_id} · expected {result.expected_diagnostic_verdict}, observed {result.observed_diagnostic_verdict}{result.adjudicated ? ' · adjudicated' : ''}</p>)}
              </div>}
            </>}
          </div>}
        </section>
        <button type="button" disabled={!snapshot || !rules || clauseSpanDirty || Boolean(draftErrors.snapshot || draftErrors.rules) || hasNestedEditorErrors || readinessBusy || busy} onClick={checkReadiness}>
          {readinessBusy ? 'Checking readiness…' : 'Check publication readiness'}
        </button>
        {readinessError && <p className="error" role="alert">{readinessError}</p>}
        {readiness && <div className="evidence" role="status" aria-live="polite">
          <strong>{readiness.ready ? 'Policy content is ready for reviewer approval' : 'Policy content is not ready for publication'}</strong>
          {readiness.issues.length > 0 && <ul>{readiness.issues.map((issue, index) => <li key={`${index}-${issue}`}>{issue}</li>)}</ul>}
          {readiness.source_citation_review && <div><p className="sub">Source citation inventory: {readiness.source_citation_review.fully_cited_clause_count} fully cited, {readiness.source_citation_review.partially_cited_clause_count} partially cited, {readiness.source_citation_review.uncited_clause_count} uncited of {readiness.source_citation_review.source_clause_count} source clauses. “Fully cited” means rule citation spans cover the clause text; it does not mean rules faithfully represent the source or establish semantic policy coverage.</p>
            {readiness.source_citation_review.partially_cited_clause_ids.map(clauseId => <p className="sub" key={`partial-${clauseId}`}><strong>Partially cited · {clauseId}</strong>{sourceClauseText(clauseId) && ` · ${sourceClauseText(clauseId)}`}</p>)}
            {readiness.source_citation_review.uncited_clause_ids.map(clauseId => <p className="sub" key={`uncited-${clauseId}`}><strong>Uncited · {clauseId}</strong>{sourceClauseText(clauseId) && ` · ${sourceClauseText(clauseId)}`}</p>)}
            {readiness.source_citation_review.partially_cited_clause_ids_truncated && <p className="sub">Additional partially cited clauses were omitted from this response.</p>}
            {readiness.source_citation_review.uncited_clause_ids_truncated && <p className="sub">Additional uncited clauses were omitted from this response.</p>}
          </div>}
          {readiness.source_citation_review && <div><p className="sub">Signed coverage review records: {readiness.source_citation_review.coverage_review_approved_count}/{readiness.source_citation_review.source_clause_count} approved; {readiness.source_citation_review.coverage_review_missing_clause_count} missing and {readiness.source_citation_review.coverage_review_unresolved_count} unresolved. {readiness.source_citation_review.coverage_review_complete ? 'Every clause has a two-reviewer disposition.' : 'Complete the clause review records before treating source coverage as reviewed.'}</p>
            {readiness.source_citation_review.coverage_review_missing_clause_ids.map(clauseId => <p className="sub" key={`review-missing-${clauseId}`}><strong>Review missing · {clauseId}</strong>{sourceClauseText(clauseId) && ` · ${sourceClauseText(clauseId)}`}</p>)}
            {readiness.source_citation_review.coverage_review_unresolved_clause_ids.map(clauseId => <p className="sub" key={`review-unresolved-${clauseId}`}><strong>Review unresolved · {clauseId}</strong>{sourceClauseText(clauseId) && ` · ${sourceClauseText(clauseId)}`}</p>)}
            {readiness.source_citation_review.coverage_review_missing_clause_ids_truncated && <p className="sub">Additional missing review clauses were omitted from this response.</p>}
            {readiness.source_citation_review.coverage_review_unresolved_clause_ids_truncated && <p className="sub">Additional unresolved review clauses were omitted from this response.</p>}
          </div>}
          <p className="sub">This check validates policy content and rule readiness. Reviewer identity is not authenticated, and no signed publication has been created.</p>
        </div>}
        <button disabled={!snapshot || !rules || clauseSpanDirty || Boolean(draftErrors.snapshot || draftErrors.rules) || hasNestedEditorErrors || busy || policyTestRunBusy || Boolean(policyTests?.cases.length && !policyTestRun?.publication_gate_passed)}>{compileBusy ? 'Compiling…' : busy ? 'Preparing…' : 'Prepare reviewer message'}</button>
      </form>
      {prepared && <div className="evidence" aria-live="polite"><span>SHA-256 POLICY BUNDLE · {prepared.bundle_hash}</span>
        <p className="sub">Signed Merkle root · {prepared.merkle_root}</p>
        <label htmlFor="approval-message">BASE64 MESSAGE FOR EXTERNAL SIGNING</label>
        <textarea id="approval-message" readOnly value={prepared.message_base64} rows={4} onFocus={event => event.currentTarget.select()} />
        <p className="sub">Sign the decoded message bytes with each reviewer’s authorized external tool. Do not provide private keys here.</p>
      </div>}
      {prepared && <form onSubmit={publish}>
        <label htmlFor="publication-approvals">REVIEWER SIGNATURES JSON</label>
        <input id="publication-approvals" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'approvals', setApprovals)} />
        <label htmlFor="publication-keyring">TRUSTED PUBLIC KEYRING JSON</label>
        <input id="publication-keyring" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'keyring', setKeyring)} />
        <button disabled={!approvals || !keyring || busy}>{busy ? 'Verifying…' : 'Verify and create publication'}</button>
      </form>}
      {error && <p className="error" role="alert">{error}</p>}
      {status && <p className="sub" role="status">{status}</p>}
      <div className="evidence policy-store-controls">
        <p className="label">LOCAL POLICY HISTORY</p>
        <p className="sub">Inspect or back up the API’s configured <code>GROUNDED_POLICY_STORE_DIR</code>, including after a fresh dashboard load.</p>
        <label htmlFor="policy-store-keyring">TRUSTED PUBLIC KEYRING JSON</label>
        <input id="policy-store-keyring" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'keyring', setKeyring)} />
        <button type="button" disabled={!keyring || storeBusy} onClick={refreshStore}>{storeBusy ? 'Loading…' : 'Inspect local policy history'}</button>
        <button type="button" disabled={!keyring || storeBusy} onClick={downloadStoreBackup}>{storeBusy ? 'Preparing…' : 'Download verified store backup'}</button>
        {storeState && <p className="sub" aria-live="polite">{storeState.event_count} events · {storeState.publication_count} versions · active {storeState.current_publication_hash ?? 'none'}</p>}
        <label htmlFor="policy-store-anchor-date">COMPLETED UTC DAY TO ANCHOR</label>
        <input id="policy-store-anchor-date" type="date" max={previousUtcDate()} value={storeAnchorDate} onChange={event => setStoreAnchorDate(event.target.value)} />
        <button type="button" disabled={!keyring || storeBusy || !storeAnchorDate} onClick={downloadStoreAnchor}>{storeBusy ? 'Preparing…' : 'Download verified daily anchor'}</button>
        <label htmlFor="policy-store-anchor-file">VERIFY RETAINED POLICY-STORE ANCHOR</label>
        <input id="policy-store-anchor-file" type="file" accept=".json,application/json" onChange={event => loadStoreAnchor(event.target.files?.[0])} />
        <button type="button" disabled={!keyring || !storeAnchor || storeBusy} onClick={verifyStoreAnchor}>{storeBusy ? 'Verifying…' : 'Verify retained anchor'}</button>
        <p className="sub">Store downloaded anchors in a separately administered write-once location. Verification checks the saved checkpoint against the complete signed ledger currently configured on the API.</p>
        <label htmlFor="policy-store-backup-file">RESTORE VERIFIED POLICY STORE BACKUP</label>
        <input id="policy-store-backup-file" type="file" accept=".json,application/json" onChange={event => loadStoreBackup(event.target.files?.[0])} />
        <button type="button" disabled={!keyring || !storeBackup || storeBusy} onClick={restoreStoreBackup}>{storeBusy ? 'Verifying and restoring…' : 'Restore backup to staging'}</button>
        <p className="sub">Restore requires <code>GROUNDED_POLICY_STORE_RESTORE_DIR</code> to name a separate new directory path on the API host that does not already exist. After verification, point <code>GROUNDED_POLICY_STORE_DIR</code> to that directory and restart the service to activate it.</p>
      </div>
      {publication && <div className="evidence"><span>VERIFIED PUBLICATION · {publication.publication_hash}</span><p>Bundle {publication.bundle_hash}</p><p>Signed Merkle root · {publication.merkle_root}</p><button type="button" onClick={download}>Download publication JSON</button>
        <div className="policy-store-controls"><p className="label">LOCAL POLICY HISTORY</p>
          <p className="sub">The API stores only under its configured <code>GROUNDED_POLICY_STORE_DIR</code>.</p>
          <button type="button" disabled={!keyring || storeBusy} onClick={installInStore}>{storeBusy ? 'Saving…' : 'Install in local policy store'}</button>
          {storeState && <><p className="sub" aria-live="polite">{storeState.event_count} events · {storeState.publication_count} versions · active {storeState.current_publication_hash ?? 'none'}</p>
            {[...new Map([...storeState.events].reverse().map(item => [item.publication_hash, item])).values()].map(item => <div className="store-event" key={item.publication_hash}>
              <span>{item.action} · {item.publication_hash}</span>
              {item.publication_hash !== storeState.current_publication_hash && <button type="button" disabled={storeBusy} onClick={() => rollbackInStore(item.publication_hash)}>Activate this version</button>}
            </div>)}
            <form onSubmit={resolveInStore}>
              <label htmlFor="policy-history-at">RESOLVE POLICY ACTIVE AT (LOCAL TIME)</label>
              <input id="policy-history-at" type="datetime-local" value={resolutionAt} onChange={event => { setResolutionAt(event.target.value); setResolvedPublication(null); }} required />
              <button disabled={!resolutionAt || storeBusy}>{storeBusy ? 'Resolving…' : 'Resolve historical publication'}</button>
            </form>
            {resolvedPublication && <div className="evidence"><span>HISTORICAL POLICY · {resolvedPublication.publication_hash}</span>
              <p className="sub">Resolved publication snapshot {String((resolvedPublication.snapshot as JsonObject).snapshot_id)}. Exact phrase diagnostics use only two-reviewer bindings contained in the verified signed rule set. Findings remain candidates because policy coverage is not yet verified.</p>
              <button type="button" onClick={() => {
                const url = URL.createObjectURL(new Blob([`${JSON.stringify(resolvedPublication, null, 2)}\n`], { type: 'application/json' }));
                const link = document.createElement('a'); link.href = url; link.download = `historical-policy-${resolvedPublication.bundle_hash.slice(7, 19)}.json`;
                link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
              }}>Download resolved publication</button>
              <form onSubmit={diagnoseAtResolvedPolicy}>
                <label htmlFor="historical-claim">STRUCTURED CLAIM JSON</label>
                <textarea id="historical-claim" value={historicalClaim} onChange={event => { setHistoricalClaim(event.target.value); setHistoricalDiagnostic(null); }} rows={4} />
                <label htmlFor="historical-registry">REQUIRED-FACTS REGISTRY JSON</label>
                <textarea id="historical-registry" value={historicalRegistry} onChange={event => { setHistoricalRegistry(event.target.value); setHistoricalDiagnostic(null); }} rows={4} />
                <button disabled={!keyring || diagnosticBusy}>{diagnosticBusy ? 'Diagnosing…' : 'Diagnose at this historical policy'}</button>
              </form>
              <form onSubmit={diagnosePhraseAtResolvedPolicy}>
                <label htmlFor="historical-answer">COMPLETE SINGLE-CLAIM ANSWER</label>
                <textarea id="historical-answer" value={historicalAnswer} onChange={event => { setHistoricalAnswer(event.target.value); setHistoricalDiagnostic(null); }} rows={3} maxLength={100000} />
                <label htmlFor="historical-context">CUSTOMER CONTEXT JSON</label>
                <textarea id="historical-context" value={historicalContext} onChange={event => { setHistoricalContext(event.target.value); setHistoricalDiagnostic(null); }} rows={3} />
                <button disabled={!keyring || !historicalAnswer.trim() || diagnosticBusy}>{diagnosticBusy ? 'Diagnosing…' : 'Match signed phrase and diagnose'}</button>
              </form>
              {historicalDiagnostic && <div className="scenario" role="status"><strong>{historicalDiagnostic.natural_language_mapping_verified === true ? `${String(historicalDiagnostic.diagnostic_status ?? 'Phrase diagnostic').replaceAll('_', ' ')} · ${String((isJsonObject(historicalDiagnostic.claim_diagnostic) ? historicalDiagnostic.claim_diagnostic.diagnostic_verdict : undefined) ?? 'no verdict').replaceAll('_', ' ').toLowerCase()}` : `Diagnostic candidate · ${String((isJsonObject(historicalDiagnostic.claim_diagnostic) ? historicalDiagnostic.claim_diagnostic.diagnostic_verdict : undefined) ?? 'no verdict').replaceAll('_', ' ').toLowerCase()}`}</strong><p className="sub">Store integrity and publication signatures were checked against the supplied keyring. {historicalDiagnostic.natural_language_mapping_verified === true ? 'The approved exact phrase and registry mapping were verified.' : 'Natural-language mapping and registry review remain unverified.'} Source coverage, policy coverage, answer-level verdict, and keyring ownership remain unverified.</p>{isJsonObject(historicalDiagnostic.binding) && <p className="sub">Binding {String(historicalDiagnostic.binding.binding_id)} · reviewers {String(Array.isArray(historicalDiagnostic.binding.reviewers) ? historicalDiagnostic.binding.reviewers.join(', ') : 'unknown')}</p>}{isJsonObject(historicalDiagnostic.claim_diagnostic) && <details><summary>Structured diagnostic and counterexample</summary><pre>{JSON.stringify(historicalDiagnostic.claim_diagnostic, null, 2)}</pre></details>}</div>}
            </div>}
          </>}
        </div>
        <form onSubmit={prove}>
          <label htmlFor="proof-kind">INCLUSION PROOF ITEM TYPE</label>
          <select id="proof-kind" value={proofKind} onChange={event => { setProofKind(event.target.value as 'clause' | 'rule' | 'claim_binding'); setProofItemId(''); setProof(null); }}>
            <option value="clause">Clause</option><option value="rule">Rule</option><option value="claim_binding">Claim phrase binding</option>
          </select>
          <label htmlFor="proof-item">POLICY ITEM</label>
          <select id="proof-item" value={proofItemId} onChange={event => { setProofItemId(event.target.value); setProof(null); }} required>
            <option value="">Choose an item</option>{getLeafIds(proofKind).map(id => <option key={id} value={id}>{id}</option>)}
          </select>
          <button disabled={!proofItemId || busy}>{busy ? 'Verifying…' : 'Create inclusion proof'}</button>
        </form>
        {proof && <button type="button" onClick={downloadProof}>Download verified inclusion proof</button>}
      </div>}
    </div><div>
      <p className="label">REVIEWER WORKFLOW</p>
      <ol><li>Load or paste a draft snapshot and rules, then edit the JSON in place.</li><li>Prepare the canonical approval message and send the bytes to each authorized reviewer’s signing tool.</li><li>Load the approval signatures and trusted public-key registry.</li><li>Verify all signatures and download the immutable publication envelope.</li></ol>
      <p className="sub">All signers must be listed in every rule and claim phrase binding’s <code>review.by</code>. The keyring is trusted only because you supplied it; this prototype does not authenticate key ownership or manage rotation and revocation.</p>
    </div></div>
  </section>;
}

function isSourceCitationReview(value: unknown): value is SourceCitationReview {
  if (!isJsonObject(value)) return false;
  const counts = [value.source_clause_count, value.fully_cited_clause_count,
    value.partially_cited_clause_count, value.uncited_clause_count];
  return value.schema_version === '0.1' && value.method === 'rule_source_span_intersection' &&
    counts.every(count => Number.isSafeInteger(count) && Number(count) >= 0) &&
    Number(value.fully_cited_clause_count) + Number(value.partially_cited_clause_count) +
      Number(value.uncited_clause_count) === Number(value.source_clause_count) &&
    Array.isArray(value.partially_cited_clause_ids) && value.partially_cited_clause_ids.every(id => typeof id === 'string') &&
    Array.isArray(value.uncited_clause_ids) && value.uncited_clause_ids.every(id => typeof id === 'string') &&
    [value.coverage_review_count, value.coverage_review_approved_count, value.governing_clause_review_count,
      value.non_governing_clause_review_count, value.coverage_review_missing_clause_count,
      value.coverage_review_unresolved_count].every(count => Number.isSafeInteger(count) && Number(count) >= 0) &&
    Array.isArray(value.coverage_review_missing_clause_ids) && value.coverage_review_missing_clause_ids.every(id => typeof id === 'string') &&
    Array.isArray(value.coverage_review_unresolved_clause_ids) && value.coverage_review_unresolved_clause_ids.every(id => typeof id === 'string') &&
    typeof value.coverage_review_complete === 'boolean' &&
    typeof value.coverage_review_missing_clause_ids_truncated === 'boolean' &&
    typeof value.coverage_review_unresolved_clause_ids_truncated === 'boolean' &&
    typeof value.partially_cited_clause_ids_truncated === 'boolean' &&
    typeof value.uncited_clause_ids_truncated === 'boolean' &&
    value.citation_spans_structurally_valid === true && value.semantic_policy_coverage_verified === false;
}

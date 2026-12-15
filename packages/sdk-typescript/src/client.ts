import type { ValidateFunction } from 'ajv';
import { Ajv2020 } from 'ajv/dist/2020.js';
import formatsModule from 'ajv-formats';
import requestSchema from './contracts/request.schema.json' with { type: 'json' };
import reportSchema from './contracts/report.schema.json' with { type: 'json' };
import actionAnalysisRequestSchema from './contracts/action-analysis-request.schema.json' with { type: 'json' };
import actionAnalysisResponseSchema from './contracts/action-analysis-response.schema.json' with { type: 'json' };
import policyTestRunSchema from './contracts/policy-test-run.schema.json' with { type: 'json' };
import policyTestsRunRequestSchema from './contracts/policy-tests-run-request.schema.json' with { type: 'json' };
import evaluationResponseSchema from './contracts/evaluation-response.schema.json' with { type: 'json' };
import impactReviewSchema from './contracts/impact-review.schema.json' with { type: 'json' };
import type { GroundedVerificationRequest } from './contracts/request.generated.js';
import type { GroundedVerificationReport } from './contracts/report.generated.js';
import type { GroundedDraftActionAnalysisRequest } from './contracts/action-analysis-request.generated.js';
import type { GroundedDraftActionAnalysisResponse as ActionAnalysisResponse } from './contracts/action-analysis-response.generated.js';
import type { ReviewedStructuredPolicyTestRun } from './contracts/policy-test-run.generated.js';
import type { GroundedOrNotEvaluationResponse } from './contracts/evaluation-response.generated.js';
import type { CandidatePolicyImpactDependencies } from './contracts/impact-review.generated.js';

export type { GroundedVerificationRequest } from './contracts/request.generated.js';
export type { GroundedVerificationReport } from './contracts/report.generated.js';
export type GroundedActionAnalysisRequest = GroundedDraftActionAnalysisRequest;
export type GroundedActionAnalysisResponse = ActionAnalysisResponse;
export type GroundedPolicyTestRun = ReviewedStructuredPolicyTestRun;
export type { GroundedOrNotEvaluationResponse } from './contracts/evaluation-response.generated.js';
export type { CandidatePolicyImpactDependencies } from './contracts/impact-review.generated.js';

export interface GroundedImpactReviewReceipt {
  schema_version: '0.1';
  snapshot_id: string;
  digest: `sha256:${string}`;
  inserted: boolean;
}

export interface GroundedImpactReviewList {
  schema_version: '0.1';
  snapshot_id: string;
  reviews: CandidatePolicyImpactDependencies[];
  count: number;
  coverage_verified: false;
}

export interface GroundedImpactReviewDelete {
  schema_version: '0.1';
  cutoff: string;
  deleted: number;
  audit_recorded: boolean;
}

export interface GroundedImpactReviewHold {
  digest: `sha256:${string}`;
  held: true;
  reason: string;
  actor: string;
  occurred_at: string;
}

export interface GroundedImpactReviewHoldReceipt {
  schema_version: '0.1';
  digest: `sha256:${string}`;
  held: boolean;
  reason: string;
  actor: string;
  occurred_at: string;
  changed: boolean;
}

export interface GroundedImpactReviewHoldList {
  schema_version: '0.1';
  holds: GroundedImpactReviewHold[];
  count: number;
}

export interface GroundedImpactReviewHoldAuditEvent {
  digest: `sha256:${string}`;
  action: 'placed' | 'released';
  reason: string;
  actor: string;
  occurred_at: string;
}

export interface GroundedImpactReviewHoldAudit {
  schema_version: '0.1';
  events: GroundedImpactReviewHoldAuditEvent[];
  count: number;
}

export interface GroundedImpactReviewRetentionAuditEvent {
  digest: `sha256:${string}`;
  snapshot_id: string;
  recorded_at: string;
  deleted_at: string;
}

export interface GroundedImpactReviewRetentionAudit {
  schema_version: '0.1';
  events: GroundedImpactReviewRetentionAuditEvent[];
  count: number;
}

export class GroundedAPIError extends Error {
  readonly statusCode: number;
  readonly detail: unknown;
  readonly requestId?: string;
  readonly retryAfter?: string;

  constructor(statusCode: number, detail: unknown, requestId: string | null, retryAfter: string | null = null) {
    const description = typeof detail === 'string' ? detail : detail === undefined ? '' : JSON.stringify(detail);
    super(`Grounded API returned HTTP ${statusCode}${description ? `: ${description}` : ''}${requestId ? ` (request ID: ${requestId})` : ''}`);
    this.name = 'GroundedAPIError';
    this.statusCode = statusCode;
    this.detail = detail;
    if (requestId) this.requestId = requestId;
    if (retryAfter) this.retryAfter = retryAfter;
  }
}

export class GroundedProtocolError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'GroundedProtocolError';
  }
}

export class GroundedTransportError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'GroundedTransportError';
  }
}

export class GroundedContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'GroundedContractError';
  }
}

export interface GroundedClientOptions {
  baseUrl: string;
  timeoutMs?: number;
  headers?: HeadersInit;
  fetch?: typeof globalThis.fetch;
}

export interface RequestOptions {
  signal?: AbortSignal;
  idempotencyKey?: string;
}

export interface GroundedSnapshotReviewOptions extends RequestOptions {
  action?: string;
  indexPath?: string;
  includeModels?: boolean;
  bindings?: Array<Record<string, unknown>>;
  customerContext?: Record<string, unknown>;
  asOf?: string;
}

export interface GroundedLiveness {
  status: string;
  service: string;
}

export type GroundedBatchStatus = 'queued' | 'running' | 'succeeded' | 'completed_with_errors' | 'cancelled';

export interface GroundedBatch {
  batch_id: string;
  status: GroundedBatchStatus;
  total: number;
  succeeded: number;
  failed: number;
  pending: number;
  running: number;
  cancel_requested: boolean;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface GroundedBatchItem {
  ordinal: number;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  report: Record<string, unknown> | null;
  error_code: string | null;
  updated_at: string;
}

export interface GroundedReplayInputs {
  answer: string;
  policy: string;
  question?: string;
  conversation?: Array<{ role: 'user' | 'assistant'; content: string }>;
  customer_context?: Record<string, unknown>;
  use_tier_a_decomposer?: boolean;
}

export interface GroundedActiveReplayInputs {
  answer: string;
  resolved_at: string;
  publication_hash: string;
  snapshot_id: string;
  question?: string;
  conversation?: Array<{ role: 'user' | 'assistant'; content: string }>;
  customer_context?: Record<string, unknown>;
  use_tier_a_decomposer?: boolean;
}

export interface GroundedActivePolicyDiagnostic {
  claim_id: string;
  diagnostic_status: 'VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE' | 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY';
  answer_verdict: 'GROUNDED' | 'PARTIALLY_GROUNDED' | 'POLICY_VIOLATION' | 'NEEDS_REVIEW';
  binding: { binding_id: string; phrase: string; reviewer_ids: string[] };
  claim_diagnostic: Record<string, unknown>;
  dependencies?: GroundedSignedPhraseDiagnosticDependencies;
  phrase_binding_verified: true;
  binding_review_record_signed: true;
  reviewer_identities_authenticated: false;
  policy_coverage_verified: boolean;
}

export interface GroundedSignedPhraseDiagnosticDependencies {
  method: 'signed_phrase_diagnostic_dependencies'; coverage_verified: false;
  binding_ids: [string]; binding_phrases: [string]; rules: string[]; clauses: string[];
}

export interface GroundedActivePolicyImpactClaim {
  claim_id: string; action: string | null; clauses: string[]; rules: string[];
  binding_ids: [string]; binding_phrases: [string];
}

export interface GroundedActivePolicyImpactReview {
  snapshot_id: string; diagnostics_truncated: boolean;
  dependencies: {
    method: 'signed_phrase_diagnostic_dependencies'; coverage_verified: false;
    claims: GroundedActivePolicyImpactClaim[];
  };
}

export interface GroundedActivePolicyCoverage {
  schema_version: '0.2'; answer_claim_count: number; uniquely_bound_claim_count: number;
  ambiguous_binding_claim_count: number; unbound_claim_count: number;
  exact_phrase_matching_only: true; required_facts_registry_verified: boolean;
  active_required_fact_count: number; policy_coverage_verified: boolean;
  source_review: GroundedSignedSourceCoverage;
}

export interface GroundedSignedSourceCoverage {
  schema_version: '0.1'; complete: boolean; source_clause_count: number; reviewed_clause_count: number;
  approved_clause_count: number; governing_clause_count: number; non_governing_clause_count: number;
  unresolved_clause_count: number; unresolved_clause_ids: string[]; unresolved_clause_ids_truncated: boolean;
  semantic_policy_coverage_verified: false;
}

export interface GroundedReplayResult {
  schema_version: '0.1';
  expected_hash: string;
  actual_hash: string;
  matched: boolean;
  pipeline: string;
  scope: 'local_current_pipeline' | 'historical_signed_publication';
  degraded: boolean;
  replica_guarantee_verified: false;
  resolved_at?: string;
  publication_hash?: string;
  snapshot_id?: string;
}

export interface GroundedPreparedApproval {
  bundle_hash: string;
  merkle_root: string;
  message_base64: string;
}

export interface GroundedPolicyClauseSpanResult {
  snapshot: Record<string, unknown> & { snapshot_id: string; clauses: unknown[] };
  rules: Record<string, unknown> & { rules: unknown[] };
}

export interface GroundedReviewedPolicyTests {
  registry: Record<string, unknown>;
  candidateSuite: Record<string, unknown>;
  customerContext?: Record<string, unknown>;
}

export interface GroundedPolicyPublication extends Record<string, unknown> {
  publication_hash: string;
  bundle_hash: string;
  merkle_root: string;
}

export interface GroundedPublicationVerification {
  valid: true;
  publication_hash: string;
  reviewers: string[];
}

export type GroundedPolicyLeafKind = 'clause' | 'rule' | 'claim_binding';

export interface GroundedPolicyInclusionProof extends Record<string, unknown> {
  schema_version: '0.1';
  publication_hash: string;
  bundle_hash: string;
  merkle_root: string;
  proof: Record<string, unknown> & { kind: GroundedPolicyLeafKind; item_id: string };
}

const ajv = new Ajv2020({ allErrors: true, strict: false });
const addFormats = (formatsModule as unknown as { default: (instance: Ajv2020) => Ajv2020 }).default;
addFormats(ajv);
const validateRequest: ValidateFunction = ajv.compile(requestSchema);
const validateReport: ValidateFunction = ajv.compile(reportSchema);
const validateActionAnalysisRequest: ValidateFunction = ajv.compile(actionAnalysisRequestSchema);
const validateActionAnalysisResponse: ValidateFunction = ajv.compile(actionAnalysisResponseSchema);
const validatePolicyTestRun: ValidateFunction = ajv.compile(policyTestRunSchema);
const validatePolicyTestsRunRequest: ValidateFunction = ajv.compile(policyTestsRunRequestSchema);
const validateEvaluationResponse: ValidateFunction = ajv.compile(evaluationResponseSchema);
const validateImpactReview: ValidateFunction = ajv.compile(impactReviewSchema);

function contractError(label: string, validate: ValidateFunction): GroundedContractError {
  const first = validate.errors?.[0];
  const location = first?.instancePath || '/';
  return new GroundedContractError(`${label} does not match the shared contract at ${location}: ${first?.message ?? 'invalid value'}`);
}

export class GroundedClient {
  private readonly baseUrl: string;
  private readonly timeoutMs: number;
  private readonly headers: HeadersInit;
  private readonly fetchImpl: typeof globalThis.fetch;

  constructor(options: GroundedClientOptions) {
    if (!options.baseUrl.trim()) throw new TypeError('baseUrl must not be empty');
    const parsedBase = new URL(options.baseUrl);
    if (parsedBase.protocol !== 'http:' && parsedBase.protocol !== 'https:') {
      throw new TypeError('baseUrl must use http or https');
    }
    if (parsedBase.search || parsedBase.hash) throw new TypeError('baseUrl must not contain a query string or fragment');
    this.baseUrl = parsedBase.href.replace(/\/+$/, '');
    this.timeoutMs = options.timeoutMs ?? 30_000;
    if (!Number.isFinite(this.timeoutMs) || this.timeoutMs <= 0) throw new RangeError('timeoutMs must be greater than zero');
    this.headers = options.headers ?? {};
    this.fetchImpl = options.fetch ?? globalThis.fetch;
    if (!this.fetchImpl) throw new TypeError('A Fetch API implementation is required');
  }

  async verify(request: GroundedVerificationRequest, options: RequestOptions = {}): Promise<GroundedVerificationReport> {
    if (!validateRequest(request)) throw contractError('Verification request', validateRequest);
    const body = await this.send('/v1/verify', request, options);
    if (!validateReport(body)) throw contractError('Verification report', validateReport);
    return body as GroundedVerificationReport;
  }

  async guardrail(
    request: GroundedVerificationRequest,
    options: RequestOptions = {},
  ): Promise<{ schema_version: '0.1'; report: GroundedVerificationReport; delivery: {
    schema_version: '0.1'; action: 'allow' | 'block' | 'handoff'; reason: string;
    provisional: true; answer_verdict: string | null; report_id: string | null;
  } }> {
    const payload = { ...request, mode: 'inline' as const };
    if (!validateRequest(payload)) throw contractError('Guardrail request', validateRequest);
    const body = asRecord(await this.send('/v1/guardrail', payload, options), 'Guardrail response');
    const report = body.report;
    const delivery = body.delivery;
    if (body.schema_version !== '0.1' || report === null || typeof report !== 'object' || Array.isArray(report)
      || !validateReport(report) || delivery === null || typeof delivery !== 'object' || Array.isArray(delivery)) {
      throw new GroundedProtocolError('Guardrail response must contain a valid report and delivery decision');
    }
    const decision = delivery as Record<string, unknown>;
    const typedReport = report as GroundedVerificationReport;
    if (decision.schema_version !== '0.1' || !['allow', 'block', 'handoff'].includes(String(decision.action))
      || typeof decision.reason !== 'string' || decision.provisional !== true
      || decision.answer_verdict !== typedReport.answer_verdict || decision.report_id !== typedReport.report_id) {
      throw new GroundedProtocolError('Guardrail decision does not match the report contract');
    }
    return body as unknown as {
      schema_version: '0.1'; report: GroundedVerificationReport; delivery: {
        schema_version: '0.1'; action: 'allow' | 'block' | 'handoff'; reason: string;
        provisional: true; answer_verdict: string | null; report_id: string | null;
      };
    };
  }

  async guardrailActive(
    request: Pick<GroundedVerificationRequest, 'answer' | 'question' | 'customer_context' | 'conversation' | 'use_tier_a_decomposer'> & { resolved_at?: string },
    options: RequestOptions = {},
  ): Promise<Record<string, unknown> & {
    report: GroundedVerificationReport; policy_diagnostics: GroundedActivePolicyDiagnostic[];
    policy_diagnostics_truncated: boolean; policy_coverage: GroundedActivePolicyCoverage;
    impact_review?: GroundedActivePolicyImpactReview;
  }> {
    if (!request.answer.trim()) throw new GroundedContractError('answer must not be empty');
    if (request.resolved_at !== undefined &&
      (!/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(request.resolved_at) || Number.isNaN(Date.parse(request.resolved_at)))) {
      throw new GroundedContractError('resolved_at must be a timezone-aware ISO timestamp');
    }
    const body = asRecord(await this.send('/v1/guardrail/active', request, options), 'Active guardrail response');
    const report = body.report;
    const delivery = body.delivery;
    const coverage = body.policy_coverage;
    if (body.schema_version !== '0.1' || typeof body.tenant_id !== 'string' ||
      !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(body.tenant_id) ||
      typeof body.resolved_at !== 'string' || Number.isNaN(Date.parse(body.resolved_at)) ||
      typeof body.publication_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(body.publication_hash) ||
      typeof body.snapshot_id !== 'string' || !body.snapshot_id.trim() ||
      !Array.isArray(body.policy_diagnostics) || !body.policy_diagnostics.every(isActivePolicyDiagnostic) ||
      typeof body.policy_diagnostics_truncated !== 'boolean' ||
      !isActivePolicyCoverage(coverage) ||
      (body.impact_review !== undefined && !isActivePolicyImpactReview(body.impact_review)) ||
      report === null || typeof report !== 'object' || Array.isArray(report) || !validateReport(report) ||
      delivery === null || typeof delivery !== 'object' || Array.isArray(delivery)) {
      throw new GroundedProtocolError('Active guardrail response is missing valid publication metadata or report');
    }
    if (request.resolved_at !== undefined && Date.parse(body.resolved_at as string) !== Date.parse(request.resolved_at)) {
      throw new GroundedProtocolError('Active guardrail response does not match the requested policy activation instant');
    }
    const decision = delivery as Record<string, unknown>;
    const typedReport = report as GroundedVerificationReport;
    if (decision.schema_version !== '0.1' || !['allow', 'block', 'handoff'].includes(String(decision.action))
      || typeof decision.reason !== 'string' || decision.provisional !== true
      || decision.answer_verdict !== typedReport.answer_verdict || decision.report_id !== typedReport.report_id) {
      throw new GroundedProtocolError('Active guardrail decision does not match the report contract');
    }
    const typedCoverage = coverage as GroundedActivePolicyCoverage;
    const typedDiagnostics = body.policy_diagnostics as GroundedActivePolicyDiagnostic[];
    if (typedCoverage.policy_coverage_verified
      ? body.policy_diagnostics_truncated === true || typedDiagnostics.length !== typedCoverage.answer_claim_count ||
        typedDiagnostics.some(item => item.diagnostic_status !== 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY' ||
          item.answer_verdict !== typedReport.answer_verdict)
      : typedDiagnostics.some(item => item.diagnostic_status === 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY')) {
      throw new GroundedProtocolError('Active policy coverage and applied diagnostics are inconsistent');
    }
    return { ...body, report: typedReport, policy_diagnostics: body.policy_diagnostics,
      policy_diagnostics_truncated: body.policy_diagnostics_truncated, policy_coverage: coverage };
  }

  async analyzeAction(
    request: GroundedActionAnalysisRequest,
    options: RequestOptions = {},
  ): Promise<GroundedActionAnalysisResponse> {
    if (!validateActionAnalysisRequest(request)) throw contractError('Action analysis request', validateActionAnalysisRequest);
    const body = await this.send('/v1/action-analysis', request, options);
    if (!validateActionAnalysisResponse(body)) throw contractError('Action analysis response', validateActionAnalysisResponse);
    return body as GroundedActionAnalysisResponse;
  }

  async evaluateSuite(
    suiteYaml: string,
    gatesYaml?: string,
    options: RequestOptions = {},
  ): Promise<GroundedOrNotEvaluationResponse> {
    if (!suiteYaml.trim() || suiteYaml.length > 2_000_000) {
      throw new GroundedContractError('suiteYaml must be a non-empty string of at most 2,000,000 characters');
    }
    if (gatesYaml !== undefined && (!gatesYaml.trim() || gatesYaml.length > 100_000)) {
      throw new GroundedContractError('gatesYaml must be a non-empty string of at most 100,000 characters');
    }
    const body = await this.send('/v1/eval', {
      suite: suiteYaml, ...(gatesYaml === undefined ? {} : { gates: gatesYaml }),
    }, options);
    if (!validateEvaluationResponse(body)) throw contractError('Evaluation response', validateEvaluationResponse);
    return body as GroundedOrNotEvaluationResponse;
  }

  async reviewSnapshot(
    snapshot: Record<string, unknown>,
    rules: Record<string, unknown>,
    answer: string,
    options: GroundedSnapshotReviewOptions = {},
  ): Promise<Record<string, unknown>> {
    if (!answer.trim() || answer.length > 100_000) {
      throw new GroundedContractError('answer must be a non-empty string of at most 100,000 characters');
    }
    if (options.bindings !== undefined && options.bindings.length > 8) {
      throw new GroundedContractError('bindings must contain at most eight claim objects');
    }
    const body = {
      snapshot,
      rules,
      answer,
      ...(options.action === undefined ? {} : { action: options.action }),
      ...(options.indexPath === undefined ? {} : { index_path: options.indexPath }),
      ...(options.includeModels === undefined ? {} : { include_models: options.includeModels }),
      ...(options.bindings === undefined ? {} : { bindings: options.bindings }),
      ...(options.customerContext === undefined ? {} : { customer_context: options.customerContext }),
      ...(options.asOf === undefined ? {} : { as_of: options.asOf }),
    };
    return asRecord(await this.send('/v1/snapshot-review', body, options), 'Snapshot review response');
  }

  async saveImpactReview(
    review: CandidatePolicyImpactDependencies,
    options: RequestOptions = {},
  ): Promise<GroundedImpactReviewReceipt> {
    if (!validateImpactReview(review)) throw contractError('Impact review', validateImpactReview);
    if (!hasUniqueImpactReviewClaimIds(review)) throw new GroundedContractError('Impact review contains duplicate claim IDs');
    const projected = projectImpactReview(review);
    const body = asRecord(await this.send('/v1/impact-reviews', { review: projected }, options), 'Impact review receipt');
    if (body.schema_version !== '0.1' || body.snapshot_id !== review.snapshot_id ||
      typeof body.digest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(body.digest) || typeof body.inserted !== 'boolean') {
      throw new GroundedProtocolError('Impact review receipt does not match its contract');
    }
    return body as unknown as GroundedImpactReviewReceipt;
  }

  async listImpactReviews(snapshotId: string, options: RequestOptions = {}): Promise<GroundedImpactReviewList> {
    if (typeof snapshotId !== 'string' || snapshotId.length < 1 || snapshotId.length > 200) {
      throw new GroundedContractError('snapshotId must contain 1–200 characters');
    }
    const body = asRecord(await this.send(`/v1/impact-reviews?snapshot_id=${encodeURIComponent(snapshotId)}`, undefined, options),
      'Impact review list');
    if (body.schema_version !== '0.1' || body.snapshot_id !== snapshotId || body.coverage_verified !== false ||
      !Array.isArray(body.reviews) || typeof body.count !== 'number' || !Number.isInteger(body.count) ||
      body.count !== body.reviews.length || body.reviews.length > 1000) {
      throw new GroundedProtocolError('Impact review list does not match its contract');
    }
    const reviews = body.reviews.map((item: unknown, index: number) => {
      if (!validateImpactReview(item)) throw contractError(`Impact review ${index}`, validateImpactReview);
      if (!hasUniqueImpactReviewClaimIds(item)) throw new GroundedProtocolError(`Impact review ${index} contains duplicate claim IDs`);
      const projected = projectImpactReview(item as CandidatePolicyImpactDependencies);
      if (projected.snapshot_id !== snapshotId) throw new GroundedProtocolError('Impact review list contains a different snapshot identity');
      return projected;
    });
    return { ...body, reviews } as unknown as GroundedImpactReviewList;
  }

  async deleteImpactReviewsBefore(
    before: string, limit = 1000, options: RequestOptions = {},
  ): Promise<GroundedImpactReviewDelete> {
    const cutoff = Date.parse(before);
    if (!Number.isFinite(cutoff) || !/(?:Z|\+00:00)$/.test(before) || cutoff >= Date.now()) {
      throw new GroundedContractError('before must be a past UTC timestamp');
    }
    if (!Number.isInteger(limit) || limit < 1 || limit > 10_000) {
      throw new GroundedContractError('limit must be an integer from 1 to 10000');
    }
    const query = new URLSearchParams({ before: new Date(cutoff).toISOString(), limit: String(limit) });
    const body = asRecord(await this.send(`/v1/impact-reviews?${query}`, undefined, options, 'DELETE'),
      'Impact review retention response');
    const responseCutoff = typeof body.cutoff === 'string' ? Date.parse(body.cutoff) : Number.NaN;
    if (body.schema_version !== '0.1' || responseCutoff !== cutoff || typeof body.deleted !== 'number' ||
      !Number.isInteger(body.deleted) || body.deleted < 0 || body.deleted > limit ||
      typeof body.audit_recorded !== 'boolean' || body.audit_recorded !== (body.deleted > 0)) {
      throw new GroundedProtocolError('Impact review retention response does not match its contract');
    }
    return body as unknown as GroundedImpactReviewDelete;
  }

  async listImpactReviewHolds(
    limit = 100, offset = 0, options: RequestOptions = {},
  ): Promise<GroundedImpactReviewHoldList> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 1000 || !Number.isInteger(offset) || offset < 0 || offset > 1_000_000) {
      throw new GroundedContractError('limit or offset is outside the supported range');
    }
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    const body = asRecord(await this.send(`/v1/impact-reviews/holds?${query}`, undefined, options), 'Impact review hold list');
    if (body.schema_version !== '0.1' || !Array.isArray(body.holds) || body.holds.length > limit ||
      typeof body.count !== 'number' || !Number.isInteger(body.count) || body.count !== body.holds.length) {
      throw new GroundedProtocolError('Impact review hold list does not match its contract');
    }
    const holds = body.holds.map((value: unknown) => {
      const item = asRecord(value, 'Impact review hold');
      if (typeof item.digest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(item.digest) || item.held !== true ||
        typeof item.reason !== 'string' || item.reason.length < 1 || item.reason.length > 500 ||
        typeof item.actor !== 'string' || item.actor.length < 1 || item.actor.length > 128 || typeof item.occurred_at !== 'string') {
        throw new GroundedProtocolError('Impact review hold does not match its contract');
      }
      return item as unknown as GroundedImpactReviewHold;
    });
    return { schema_version: '0.1', holds, count: holds.length };
  }

  async listImpactReviewHoldAudit(
    limit = 100, offset = 0, options: RequestOptions = {},
  ): Promise<GroundedImpactReviewHoldAudit> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 1000 || !Number.isInteger(offset) || offset < 0 || offset > 1_000_000) {
      throw new GroundedContractError('limit or offset is outside the supported range');
    }
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    const body = asRecord(await this.send(`/v1/impact-reviews/holds/audit?${query}`, undefined, options), 'Impact review hold audit');
    if (body.schema_version !== '0.1' || !Array.isArray(body.events) || body.events.length > limit ||
      typeof body.count !== 'number' || !Number.isInteger(body.count) || body.count !== body.events.length) {
      throw new GroundedProtocolError('Impact review hold audit does not match its contract');
    }
    const events = body.events.map((value: unknown) => {
      const item = asRecord(value, 'Impact review hold audit event');
      if (typeof item.digest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(item.digest) ||
        (item.action !== 'placed' && item.action !== 'released') || typeof item.reason !== 'string' ||
        typeof item.actor !== 'string' || typeof item.occurred_at !== 'string') {
        throw new GroundedProtocolError('Impact review hold audit event does not match its contract');
      }
      return item as unknown as GroundedImpactReviewHoldAuditEvent;
    });
    return { schema_version: '0.1', events, count: events.length };
  }

  async listImpactReviewRetentionAudit(
    limit = 100, offset = 0, options: RequestOptions = {},
  ): Promise<GroundedImpactReviewRetentionAudit> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 1000 || !Number.isInteger(offset) || offset < 0 || offset > 1_000_000) {
      throw new GroundedContractError('limit or offset is outside the supported range');
    }
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    const body = asRecord(await this.send(`/v1/impact-reviews/retention/audit?${query}`, undefined, options),
      'Impact review retention audit');
    if (body.schema_version !== '0.1' || !Array.isArray(body.events) || body.events.length > limit ||
      typeof body.count !== 'number' || !Number.isInteger(body.count) || body.count !== body.events.length) {
      throw new GroundedProtocolError('Impact review retention audit does not match its contract');
    }
    const events = body.events.map((value: unknown) => {
      const item = asRecord(value, 'Impact review retention audit event');
      if (typeof item.digest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(item.digest) ||
        typeof item.snapshot_id !== 'string' || !item.snapshot_id || typeof item.recorded_at !== 'string' ||
        typeof item.deleted_at !== 'string') {
        throw new GroundedProtocolError('Impact review retention audit event does not match its contract');
      }
      return item as unknown as GroundedImpactReviewRetentionAuditEvent;
    });
    return { schema_version: '0.1', events, count: events.length };
  }

  async placeImpactReviewHold(
    digest: string, reason: string, options: RequestOptions = {},
  ): Promise<GroundedImpactReviewHoldReceipt> {
    return this.mutateImpactReviewHold(digest, reason, false, options);
  }

  async releaseImpactReviewHold(
    digest: string, reason: string, options: RequestOptions = {},
  ): Promise<GroundedImpactReviewHoldReceipt> {
    return this.mutateImpactReviewHold(digest, reason, true, options);
  }

  private async mutateImpactReviewHold(
    digest: string, reason: string, release: boolean, options: RequestOptions,
  ): Promise<GroundedImpactReviewHoldReceipt> {
    if (typeof digest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(digest)) {
      throw new GroundedContractError('digest must be a lowercase SHA-256 digest');
    }
    if (typeof reason !== 'string' || !reason.trim() || reason.trim().length > 500) {
      throw new GroundedContractError('reason must contain 1–500 non-whitespace characters');
    }
    const path = release ? `/v1/impact-reviews/holds/${encodeURIComponent(digest)}/release` : '/v1/impact-reviews/holds';
    const body = asRecord(await this.send(path, release ? { reason: reason.trim() } : { digest, reason: reason.trim() }, options),
      'Impact review hold receipt');
    if (body.schema_version !== '0.1' || body.digest !== digest || body.held !== !release ||
      typeof body.reason !== 'string' || typeof body.actor !== 'string' || typeof body.occurred_at !== 'string' ||
      typeof body.changed !== 'boolean') {
      throw new GroundedProtocolError('Impact review hold receipt does not match its contract');
    }
    return body as unknown as GroundedImpactReviewHoldReceipt;
  }

  async compareReviews(
    left: Record<string, unknown>,
    right: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    return asRecord(await this.send('/v1/review-agreement', { left, right }, options), 'Review agreement response');
  }

  async adjudicateReviews(
    left: Record<string, unknown>,
    right: Record<string, unknown>,
    adjudicatorId: string,
    decisions: Array<Record<string, unknown>>,
    answerDecisions: Array<Record<string, unknown>> = [],
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    if (!adjudicatorId.trim() || adjudicatorId.length > 100) {
      throw new GroundedContractError('adjudicatorId must be non-empty and at most 100 characters');
    }
    if (decisions.length > 100_000 || answerDecisions.length > 100_000) {
      throw new GroundedContractError('adjudication arrays must contain at most 100,000 decisions');
    }
    const artifact = asRecord(await this.send('/v1/review-adjudication', {
      left, right, adjudicator_id: adjudicatorId, decisions, answer_decisions: answerDecisions,
    }, options), 'Adjudication artifact');
    const verification = await this.verifyReviewAdjudication(artifact, options);
    if (verification.artifact_sha256 !== artifact.artifact_sha256) {
      throw new GroundedProtocolError('Adjudication artifact did not match its integrity verification response');
    }
    return artifact;
  }

  async verifyReviewAdjudication(
    artifact: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    const result = asRecord(await this.send('/v1/review-adjudication/verify', { artifact }, options), 'Adjudication verification response');
    if (result.valid !== true || result.authenticity_verified !== false || !isSha256(result.artifact_sha256)) {
      throw new GroundedProtocolError('Adjudication verification response does not match the integrity-only contract');
    }
    return result;
  }

  async prepareApprovalMessage(
    snapshot: Record<string, unknown>,
    rules: Record<string, unknown>,
    asOf?: string,
    options: RequestOptions & { requireSourceCoverageReview?: boolean } = {},
  ): Promise<GroundedPreparedApproval> {
    if (asOf !== undefined && !asOf.trim()) throw new GroundedContractError('asOf must be a non-empty date string');
    if (options.requireSourceCoverageReview !== undefined && typeof options.requireSourceCoverageReview !== 'boolean') {
      throw new GroundedContractError('requireSourceCoverageReview must be a boolean');
    }
    const body = asRecord(await this.send('/v1/approval-message', {
      snapshot, rules, ...(asOf ? { as_of: asOf } : {}),
      ...(options.requireSourceCoverageReview ? { require_source_coverage_review: true } : {}),
    }, options), 'Approval response');
    if (!isSha256(body.bundle_hash) || !isSha256(body.merkle_root)
      || typeof body.message_base64 !== 'string' || !isBase64(body.message_base64)) {
      throw new GroundedProtocolError('Approval response does not match the canonical signing contract');
    }
    return body as unknown as GroundedPreparedApproval;
  }

  async adjustPolicyClauseSpan(
    snapshot: Record<string, unknown>,
    rules: Record<string, unknown>,
    clauseId: string,
    start: number,
    end: number,
    options: RequestOptions = {},
  ): Promise<GroundedPolicyClauseSpanResult> {
    if (!clauseId.trim()) throw new GroundedContractError('clauseId must be a non-empty string');
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end <= start) {
      throw new GroundedContractError('start and end must be integer offsets with 0 <= start < end');
    }
    const body = asRecord(await this.send('/v1/policy-clause-span', {
      snapshot, rules, clause_id: clauseId, start, end,
    }, options), 'Clause span response');
    const updatedSnapshot = body.snapshot;
    const updatedRules = body.rules;
    if (updatedSnapshot === null || typeof updatedSnapshot !== 'object' || Array.isArray(updatedSnapshot)
      || typeof (updatedSnapshot as Record<string, unknown>).snapshot_id !== 'string'
      || !Array.isArray((updatedSnapshot as Record<string, unknown>).clauses)
      || updatedRules === null || typeof updatedRules !== 'object' || Array.isArray(updatedRules)
      || !Array.isArray((updatedRules as Record<string, unknown>).rules)) {
      throw new GroundedProtocolError('Clause span response must contain a valid snapshot and rules bundle');
    }
    return body as unknown as GroundedPolicyClauseSpanResult;
  }

  async runPolicyTests(
    snapshot: Record<string, unknown>,
    rules: Record<string, unknown>,
    registry: Record<string, unknown>,
    candidateSuite: Record<string, unknown>,
    customerContext?: Record<string, unknown>,
    asOf?: string,
    options: RequestOptions = {},
  ): Promise<GroundedPolicyTestRun> {
    if (typeof snapshot.snapshot_id !== 'string' || !snapshot.snapshot_id.trim()) {
      throw new GroundedContractError('snapshot must contain a non-empty snapshot_id');
    }
    if (asOf !== undefined && !asOf.trim()) throw new GroundedContractError('asOf must be a non-empty date string');
    const requestBody = {
      snapshot, rules, registry, candidate_suite: candidateSuite,
      ...(customerContext === undefined ? {} : { customer_context: customerContext }),
      ...(asOf === undefined ? {} : { as_of: asOf }),
    };
    if (!validatePolicyTestsRunRequest(requestBody)) {
      throw contractError('Policy test run request', validatePolicyTestsRunRequest);
    }
    const body = asRecord(await this.send('/v1/policy-tests/run', requestBody, options), 'Policy test run response');
    if (!validatePolicyTestRun(body)) throw contractError('Policy test run response', validatePolicyTestRun);
    const result = body as unknown as GroundedPolicyTestRun;
    const { total, passed, failed } = result.summary;
    if (result.snapshot_id !== snapshot.snapshot_id || total !== result.results.length
      || passed + failed !== total || failed !== result.results.filter(item => item.status === 'FAIL').length
      || result.status !== (failed === 0 ? 'PASS' : 'FAIL')
      || result.results.some(item => item.status !== (item.expected_diagnostic_verdict === item.observed_diagnostic_verdict ? 'PASS' : 'FAIL'))) {
      throw new GroundedProtocolError('Policy test run status, snapshot, and summary do not agree');
    }
    return result;
  }

  async verifyPublication(
    publication: Record<string, unknown>,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<GroundedPublicationVerification> {
    const body = asRecord(await this.send('/v1/policy-publication/verify', { publication, keyring }, options), 'Publication verification response');
    if (body.valid !== true || !isSha256(body.publication_hash)
      || !Array.isArray(body.reviewers) || body.reviewers.length < 2
      || body.reviewers.some(item => typeof item !== 'string' || !item)
      || new Set(body.reviewers).size !== body.reviewers.length) {
      throw new GroundedProtocolError('Publication verification response does not match its contract');
    }
    return body as unknown as GroundedPublicationVerification;
  }

  async createPolicyPublicationProof(
    publication: GroundedPolicyPublication,
    keyring: Record<string, unknown>,
    kind: GroundedPolicyLeafKind,
    itemId: string,
    options: RequestOptions = {},
  ): Promise<GroundedPolicyInclusionProof> {
    if (!['clause', 'rule', 'claim_binding'].includes(kind) || !itemId.trim()) {
      throw new GroundedContractError('A supported policy leaf kind and non-empty item ID are required');
    }
    const body = asRecord(await this.send('/v1/policy-publication/proof', {
      publication, keyring, kind, item_id: itemId,
    }, options), 'Policy inclusion proof response');
    if (body.schema_version !== '0.1' || body.publication_hash !== publication.publication_hash
      || body.merkle_root !== publication.merkle_root || !isSha256(body.bundle_hash)
      || body.proof === null || typeof body.proof !== 'object' || Array.isArray(body.proof)
      || (body.proof as Record<string, unknown>).kind !== kind
      || (body.proof as Record<string, unknown>).item_id !== itemId) {
      throw new GroundedProtocolError('Policy inclusion proof does not match the requested signed publication item');
    }
    const result = body as unknown as GroundedPolicyInclusionProof;
    await this.verifyPolicyPublicationProof(publication, keyring, result.proof, options);
    return result;
  }

  async verifyPolicyPublicationProof(
    publication: GroundedPolicyPublication,
    keyring: Record<string, unknown>,
    proof: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    const body = asRecord(await this.send('/v1/policy-publication/proof/verify', {
      publication, keyring, proof,
    }, options), 'Policy inclusion proof verification response');
    if (body.valid !== true || body.publication_hash !== publication.publication_hash
      || body.merkle_root !== publication.merkle_root || body.kind !== proof.kind
      || body.item_id !== proof.item_id) {
      throw new GroundedProtocolError('Policy inclusion proof did not verify against the signed publication item');
    }
    return body;
  }

  async createPolicyPublication(
    snapshot: Record<string, unknown>,
    rules: Record<string, unknown>,
    approvals: Record<string, unknown>,
    keyring: Record<string, unknown>,
    asOf?: string,
    options: RequestOptions & {
      reviewedPolicyTests?: GroundedReviewedPolicyTests;
      requireSourceCoverageReview?: boolean;
    } = {},
  ): Promise<GroundedPolicyPublication> {
    if (asOf !== undefined && !asOf.trim()) throw new GroundedContractError('asOf must be a non-empty date string');
    if (options.requireSourceCoverageReview !== undefined && typeof options.requireSourceCoverageReview !== 'boolean') {
      throw new GroundedContractError('requireSourceCoverageReview must be a boolean');
    }
    const reviewedPolicyTests = options.reviewedPolicyTests;
    const body = asRecord(await this.send('/v1/policy-publication', {
      snapshot, rules, approvals, keyring, ...(asOf ? { as_of: asOf } : {}),
      ...(options.requireSourceCoverageReview ? { require_source_coverage_review: true } : {}),
      ...(reviewedPolicyTests === undefined ? {} : {
        registry: reviewedPolicyTests.registry,
        candidate_suite: reviewedPolicyTests.candidateSuite,
        ...(reviewedPolicyTests.customerContext === undefined ? {} : { customer_context: reviewedPolicyTests.customerContext }),
      }),
    }, options), 'Policy publication');
    if (!isSha256(body.publication_hash) || !isSha256(body.bundle_hash) || !isSha256(body.merkle_root)) {
      throw new GroundedProtocolError('Policy publication does not contain canonical hashes');
    }
    const publication = body as GroundedPolicyPublication;
    const verified = await this.verifyPublication(publication, keyring, options);
    if (verified.publication_hash !== publication.publication_hash) {
      throw new GroundedProtocolError('Created publication did not match its independent verification response');
    }
    return publication;
  }

  async installPolicyPublication(
    publication: Record<string, unknown>,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    return asRecord(await this.send('/v1/policy-store/install', { publication, keyring }, options), 'Policy store installation response');
  }

  async inspectPolicyStore(
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    return asRecord(await this.send('/v1/policy-store/inspect', { keyring }, options), 'Policy store inspection response');
  }

  async backupPolicyStore(
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    return asRecord(await this.send('/v1/policy-store/backup', { keyring }, options), 'Policy store backup response');
  }

  async createPolicyStoreAnchor(
    anchorDate: string,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    const dateParts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(anchorDate);
    const parsedDate = dateParts ? new Date(0) : null;
    if (dateParts && parsedDate) parsedDate.setUTCFullYear(
      Number(dateParts[1]), Number(dateParts[2]) - 1, Number(dateParts[3]),
    );
    if (!dateParts || Number(dateParts[1]) < 1 || !parsedDate || Number.isNaN(parsedDate.getTime()) ||
        parsedDate.toISOString().slice(0, 10) !== anchorDate) {
      throw new GroundedContractError('anchorDate must use canonical YYYY-MM-DD format');
    }
    return asRecord(await this.send('/v1/policy-store/anchor', {
      anchor_date: anchorDate, keyring,
    }, options), 'Policy store anchor response');
  }

  async verifyPolicyStoreAnchor(
    anchor: Record<string, unknown>,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    return asRecord(await this.send('/v1/policy-store/anchor/verify', {
      anchor, keyring,
    }, options), 'Policy store anchor verification response');
  }

  async restorePolicyStore(
    backup: Record<string, unknown>,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    return asRecord(await this.send('/v1/policy-store/restore', { backup, keyring }, options), 'Policy store restore response');
  }

  async activatePolicyPublication(
    publicationHash: string,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    if (!isSha256(publicationHash)) throw new GroundedContractError('publicationHash must be a sha256 content hash');
    return asRecord(await this.send('/v1/policy-store/activate', {
      publication_hash: publicationHash, keyring,
    }, options), 'Policy store activation response');
  }

  async resolvePolicyPublication(
    timestamp: string,
    keyring: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    if (!timestamp.trim()) throw new GroundedContractError('timestamp must be a non-empty UTC timestamp');
    return asRecord(await this.send('/v1/policy-store/resolve', { timestamp, keyring }, options), 'Policy resolution response');
  }

  async diagnosePublishedClaim(
    timestamp: string,
    keyring: Record<string, unknown>,
    claim: Record<string, unknown>,
    registry: Record<string, unknown>,
    customerContext?: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    if (!timestamp.trim()) throw new GroundedContractError('timestamp must be a non-empty UTC timestamp');
    return asRecord(await this.send('/v1/policy-store/claim-diagnostic', {
      timestamp, keyring, claim, registry,
      ...(customerContext === undefined ? {} : { customer_context: customerContext }),
    }, options), 'Historical claim diagnostic response');
  }

  async diagnosePublishedPhrase(
    timestamp: string,
    keyring: Record<string, unknown>,
    answer: string,
    customerContext?: Record<string, unknown>,
    options: RequestOptions = {},
  ): Promise<Record<string, unknown>> {
    if (!timestamp.trim()) throw new GroundedContractError('timestamp must be a non-empty UTC timestamp');
    if (!answer.trim() || answer.length > 100_000) throw new GroundedContractError('answer must be non-empty and at most 100000 characters');
    return asRecord(await this.send('/v1/policy-store/phrase-diagnostic', {
      timestamp, keyring, answer,
      ...(customerContext === undefined ? {} : { customer_context: customerContext }),
    }, options), 'Historical phrase diagnostic response');
  }

  async replay(
    report: GroundedVerificationReport,
    request: GroundedReplayInputs,
    options: RequestOptions = {},
  ): Promise<GroundedReplayResult> {
    if (!validateReport(report)) throw contractError('Replay report', validateReport);
    const expectedReportHash = report.provenance.report_hash;
    if (typeof expectedReportHash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(expectedReportHash)) {
      throw new GroundedContractError('Replay report must include its canonical report hash');
    }
    if (request === null || typeof request !== 'object' || Array.isArray(request)) {
      throw new GroundedContractError('Replay inputs must be a JSON object');
    }
    const replayKeys = new Set(['answer', 'policy', 'question', 'conversation', 'customer_context', 'use_tier_a_decomposer']);
    if (Object.keys(request).some(key => !replayKeys.has(key))) {
      throw new GroundedContractError('Replay request contains unsupported fields');
    }
    const { answer, policy, question, conversation, customer_context, use_tier_a_decomposer } = request;
    const verificationRequest: Record<string, unknown> = { answer, policy_set: policy };
    if (question !== undefined) verificationRequest.question = question;
    if (conversation !== undefined) verificationRequest.conversation = conversation;
    if (customer_context !== undefined) verificationRequest.customer_context = customer_context;
    if (use_tier_a_decomposer !== undefined) verificationRequest.use_tier_a_decomposer = use_tier_a_decomposer;
    if (!validateRequest(verificationRequest)) throw contractError('Replay inputs', validateRequest);
    const replayRequest: Record<string, unknown> = { answer, policy };
    if (question !== undefined) replayRequest.question = question;
    if (conversation !== undefined) replayRequest.conversation = conversation;
    if (customer_context !== undefined) replayRequest.customer_context = customer_context;
    if (use_tier_a_decomposer !== undefined) replayRequest.use_tier_a_decomposer = use_tier_a_decomposer;
    const body = await this.send('/v1/replay', { report, request: replayRequest }, options);
    if (body === null || typeof body !== 'object' || Array.isArray(body)) {
      throw new GroundedProtocolError('Replay response must be a JSON object');
    }
    const result = body as Record<string, unknown>;
    if (result.schema_version !== '0.1'
      || typeof result.expected_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(result.expected_hash)
      || typeof result.actual_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(result.actual_hash)
      || typeof result.matched !== 'boolean'
      || typeof result.pipeline !== 'string' || !result.pipeline
      || result.scope !== 'local_current_pipeline'
      || typeof result.degraded !== 'boolean'
      || result.replica_guarantee_verified !== false
      || result.matched !== (result.expected_hash === result.actual_hash)
      || result.expected_hash !== expectedReportHash
      || result.pipeline !== report.provenance.pipeline
      || result.degraded !== report.provenance.degraded) {
      throw new GroundedProtocolError('Replay response does not match the replay contract');
    }
    return body as GroundedReplayResult;
  }

  async replayActive(
    report: GroundedVerificationReport,
    request: GroundedActiveReplayInputs,
    options: RequestOptions = {},
  ): Promise<GroundedReplayResult> {
    if (!validateReport(report)) throw contractError('Active replay report', validateReport);
    const expectedReportHash = report.provenance.report_hash;
    if (typeof expectedReportHash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(expectedReportHash)) {
      throw new GroundedContractError('Active replay report must include its canonical report hash');
    }
    if (request === null || typeof request !== 'object' || Array.isArray(request)) {
      throw new GroundedContractError('Active replay inputs must be a JSON object');
    }
    const allowed = new Set(['answer', 'question', 'resolved_at', 'publication_hash', 'snapshot_id',
      'conversation', 'customer_context', 'use_tier_a_decomposer']);
    if (Object.keys(request).some(key => !allowed.has(key))) {
      throw new GroundedContractError('Active replay inputs contain unsupported fields');
    }
    const { answer, question = '', resolved_at, publication_hash, snapshot_id,
      conversation, customer_context, use_tier_a_decomposer } = request;
    if (typeof answer !== 'string' || !answer.trim() || answer.length > 100_000) {
      throw new GroundedContractError('Active replay answer must be non-empty and at most 100000 characters');
    }
    if (typeof question !== 'string' || question.length > 100_000) {
      throw new GroundedContractError('Active replay question must be a string of at most 100000 characters');
    }
    if (typeof resolved_at !== 'string' || !/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(resolved_at)
      || Number.isNaN(Date.parse(resolved_at))) {
      throw new GroundedContractError('Active replay resolved_at must be a timezone-aware ISO timestamp');
    }
    if (typeof publication_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(publication_hash)) {
      throw new GroundedContractError('Active replay publication_hash must be a SHA-256 identity');
    }
    if (typeof snapshot_id !== 'string' || !snapshot_id.trim() || snapshot_id.length > 200) {
      throw new GroundedContractError('Active replay snapshot_id must be non-empty and at most 200 characters');
    }
    if (use_tier_a_decomposer !== undefined && typeof use_tier_a_decomposer !== 'boolean') {
      throw new GroundedContractError('Active replay parser mode must be a boolean');
    }
    const body = await this.send('/v1/replay/active', request, options);
    if (body === null || typeof body !== 'object' || Array.isArray(body)) {
      throw new GroundedProtocolError('Active replay response must be a JSON object');
    }
    const result = body as Record<string, unknown>;
    if (result.schema_version !== '0.1'
      || typeof result.expected_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(result.expected_hash)
      || typeof result.actual_hash !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(result.actual_hash)
      || typeof result.matched !== 'boolean'
      || typeof result.pipeline !== 'string' || !result.pipeline
      || result.scope !== 'historical_signed_publication'
      || typeof result.degraded !== 'boolean'
      || result.replica_guarantee_verified !== false
      || result.matched !== (result.expected_hash === result.actual_hash)
      || result.expected_hash !== expectedReportHash
      || result.pipeline !== report.provenance.pipeline
      || result.degraded !== report.provenance.degraded
      || result.publication_hash !== publication_hash || result.snapshot_id !== snapshot_id
      || typeof result.resolved_at !== 'string' || Number.isNaN(Date.parse(result.resolved_at))
      || Date.parse(result.resolved_at) !== Date.parse(resolved_at)) {
      throw new GroundedProtocolError('Active replay response does not match the replay contract');
    }
    return body as GroundedReplayResult;
  }

  async healthReady(options: RequestOptions = {}): Promise<Record<string, unknown>> {
    const body = await this.send('/health/ready', undefined, options);
    if (body === null || typeof body !== 'object' || Array.isArray(body)) {
      throw new GroundedProtocolError('Readiness response must be a JSON object');
    }
    return body as Record<string, unknown>;
  }

  async submitBatch(file: Blob, filename: string, options: RequestOptions = {}): Promise<GroundedBatch> {
    if (!(file instanceof Blob) || file.size > 8 * 1024 * 1024) {
      throw new GroundedContractError('Batch file must be a Blob of at most 8 MiB');
    }
    if (!filename.trim() || !/\.(?:jsonl|ndjson)$/i.test(filename)) {
      throw new GroundedContractError('Batch filename must end with .jsonl or .ndjson');
    }
    const form = new FormData();
    form.append('file', file, filename);
    return parseBatch(await this.send('/v1/batches', form, options), 'Batch submission response');
  }

  async listBatches(limit = 50, offset = 0, options: RequestOptions = {}): Promise<{ items: GroundedBatch[] }> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 100
      || !Number.isInteger(offset) || offset < 0 || offset > 100_000) {
      throw new GroundedContractError('Batch list limit must be 1–100 and offset must be 0–100000');
    }
    const body = asRecord(await this.send(`/v1/batches?limit=${limit}&offset=${offset}`, undefined, options), 'Batch list response');
    if (!Array.isArray(body.items)) throw new GroundedProtocolError('Batch list response must contain an items array');
    return { items: body.items.map((item, index) => parseBatch(item, `Batch list item ${index + 1}`)) };
  }

  async getBatch(batchId: string, options: RequestOptions = {}): Promise<GroundedBatch> {
    return parseBatch(await this.send(`/v1/batches/${validateBatchId(batchId)}`, undefined, options), 'Batch status response');
  }

  async getBatchItems(
    batchId: string, limit = 10, offset = 0, options: RequestOptions = {},
  ): Promise<{ items: GroundedBatchItem[]; limit: number; offset: number }> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 10
      || !Number.isInteger(offset) || offset < 0 || offset > 500) {
      throw new GroundedContractError('Batch item limit must be 1–10 and offset must be 0–500');
    }
    const body = asRecord(await this.send(
      `/v1/batches/${validateBatchId(batchId)}/items?limit=${limit}&offset=${offset}`, undefined, options,
    ), 'Batch results response');
    if (!Array.isArray(body.items)) throw new GroundedProtocolError('Batch results response must contain an items array');
    return { items: body.items.map((item, index) => parseBatchItem(item, index)), limit, offset };
  }

  async cancelBatch(batchId: string, options: RequestOptions = {}): Promise<GroundedBatch> {
    return parseBatch(await this.send(`/v1/batches/${validateBatchId(batchId)}/cancel`, {}, options), 'Batch cancellation response');
  }

  async deleteBatch(batchId: string, options: RequestOptions = {}): Promise<void> {
    await this.send(`/v1/batches/${validateBatchId(batchId)}`, undefined, options, 'DELETE');
  }

  async healthLive(options: RequestOptions = {}): Promise<GroundedLiveness> {
    const body = await this.send('/health/live', undefined, options);
    if (body === null || typeof body !== 'object' || Array.isArray(body)
      || typeof (body as Record<string, unknown>).status !== 'string'
      || typeof (body as Record<string, unknown>).service !== 'string') {
      throw new GroundedProtocolError('Liveness response must contain string status and service fields');
    }
    return body as GroundedLiveness;
  }

  private async send(
    path: string, body: unknown, options: RequestOptions, method?: 'GET' | 'POST' | 'DELETE',
  ): Promise<unknown> {
    if (options.idempotencyKey !== undefined && !/^[A-Za-z0-9._~-]{1,128}$/.test(options.idempotencyKey)) {
      throw new GroundedContractError('idempotencyKey must contain 1–128 URL-safe characters');
    }
    let response: Response;
    try {
      const timeoutSignal = AbortSignal.timeout(this.timeoutMs);
      const signal = options.signal ? AbortSignal.any([timeoutSignal, options.signal]) : timeoutSignal;
      const headers = new Headers(this.headers);
      const multipart = typeof FormData !== 'undefined' && body instanceof FormData;
      if (body !== undefined && !multipart) headers.set('content-type', 'application/json');
      if (options.idempotencyKey !== undefined) {
        headers.set('idempotency-key', options.idempotencyKey);
      }
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method: method ?? (body === undefined ? 'GET' : 'POST'),
        headers,
        ...(body === undefined ? {} : { body: multipart ? body : JSON.stringify(body) }),
        signal,
      });
    } catch (error) {
      throw new GroundedTransportError(`Grounded API request failed: ${error instanceof Error ? error.message : String(error)}`);
    }

    const raw = await response.text();
    let payload: unknown;
    if (raw) {
      try {
        payload = JSON.parse(raw) as unknown;
      } catch (error) {
        if (!response.ok) throw new GroundedAPIError(response.status, raw, response.headers.get('x-request-id'), response.headers.get('retry-after'));
        throw new GroundedProtocolError(`Grounded API HTTP ${response.status} response was not valid JSON: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    if (!response.ok) {
      const detail = payload !== null && typeof payload === 'object' && 'detail' in payload
        ? (payload as { detail: unknown }).detail
        : payload;
      throw new GroundedAPIError(response.status, detail, response.headers.get('x-request-id'), response.headers.get('retry-after'));
    }
    if (payload === undefined && response.status === 204) return undefined;
    if (payload === undefined) throw new GroundedProtocolError('Grounded API returned an empty response');
    return payload;
  }
}

function asRecord(value: unknown, label: string): Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new GroundedProtocolError(`${label} must be a JSON object`);
  }
  return value as Record<string, unknown>;
}

function projectImpactReview(value: CandidatePolicyImpactDependencies): CandidatePolicyImpactDependencies {
  return {
    ...(value.schema_version === undefined ? {} : { schema_version: value.schema_version }),
    snapshot_id: value.snapshot_id,
    ...(value.diagnostics_truncated === undefined ? {} : { diagnostics_truncated: value.diagnostics_truncated }),
    dependencies: value.dependencies,
  };
}

function hasUniqueImpactReviewClaimIds(value: unknown): boolean {
  const review = value as CandidatePolicyImpactDependencies;
  const claimIds = review.dependencies.claims.map(item => (item as { claim_id: string }).claim_id);
  return new Set(claimIds).size === claimIds.length;
}

function validateBatchId(batchId: string): string {
  if (!/^[0-9a-f]{32}$/.test(batchId)) throw new GroundedContractError('batchId must be a 32-character lowercase hexadecimal ID');
  return batchId;
}

function parseBatch(value: unknown, label: string): GroundedBatch {
  const body = asRecord(value, label);
  const statuses: GroundedBatchStatus[] = ['queued', 'running', 'succeeded', 'completed_with_errors', 'cancelled'];
  const counts = ['total', 'succeeded', 'failed', 'pending', 'running'];
  if (typeof body.batch_id !== 'string' || !/^[0-9a-f]{32}$/.test(body.batch_id)
    || typeof body.status !== 'string' || !statuses.includes(body.status as GroundedBatchStatus)
    || counts.some(name => !Number.isSafeInteger(body[name]) || Number(body[name]) < 0)
    || Number(body.total) < 1 || typeof body.cancel_requested !== 'boolean'
    || typeof body.created_at !== 'string' || typeof body.updated_at !== 'string'
    || (body.completed_at !== null && typeof body.completed_at !== 'string')) {
    throw new GroundedProtocolError(`${label} does not match the durable batch status contract`);
  }
  return body as unknown as GroundedBatch;
}

function parseBatchItem(value: unknown, index: number): GroundedBatchItem {
  const label = `Batch item ${index + 1}`;
  const body = asRecord(value, label);
  const statuses = ['queued', 'running', 'succeeded', 'failed'];
  if (!Number.isSafeInteger(body.ordinal) || Number(body.ordinal) < 1
    || typeof body.status !== 'string' || !statuses.includes(body.status)
    || (body.report !== null && (typeof body.report !== 'object' || Array.isArray(body.report)))
    || (body.error_code !== null && typeof body.error_code !== 'string')
    || typeof body.updated_at !== 'string') {
    throw new GroundedProtocolError(`${label} does not match the batch result contract`);
  }
  return body as unknown as GroundedBatchItem;
}

function isSha256(value: unknown): value is string {
  return typeof value === 'string' && /^sha256:[0-9a-f]{64}$/.test(value);
}

function isActivePolicyDiagnostic(value: unknown): value is GroundedActivePolicyDiagnostic {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const candidate = value as Record<string, unknown>;
  const binding = candidate.binding;
  return typeof candidate.claim_id === 'string' &&
    ['VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE', 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY'].includes(String(candidate.diagnostic_status)) &&
    ['GROUNDED', 'PARTIALLY_GROUNDED', 'POLICY_VIOLATION', 'NEEDS_REVIEW'].includes(String(candidate.answer_verdict)) && binding !== null && typeof binding === 'object' &&
    !Array.isArray(binding) && typeof (binding as Record<string, unknown>).binding_id === 'string' &&
    typeof (binding as Record<string, unknown>).phrase === 'string' &&
    Array.isArray((binding as Record<string, unknown>).reviewer_ids) &&
    ((binding as Record<string, unknown>).reviewer_ids as unknown[]).every(id => typeof id === 'string') &&
    candidate.claim_diagnostic !== null && typeof candidate.claim_diagnostic === 'object' &&
    !Array.isArray(candidate.claim_diagnostic) && candidate.phrase_binding_verified === true &&
    (candidate.dependencies === undefined || isSignedPhraseDiagnosticDependencies(candidate.dependencies)) &&
    candidate.binding_review_record_signed === true && candidate.reviewer_identities_authenticated === false &&
    typeof candidate.policy_coverage_verified === 'boolean' &&
    (candidate.diagnostic_status === 'VERIFIED_SIGNED_EXACT_PHRASE_POLICY') === candidate.policy_coverage_verified &&
    (candidate.policy_coverage_verified || candidate.answer_verdict === 'NEEDS_REVIEW');
}

function isSignedPhraseDiagnosticDependencies(value: unknown): value is GroundedSignedPhraseDiagnosticDependencies {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const candidate = value as Record<string, unknown>;
  return candidate.method === 'signed_phrase_diagnostic_dependencies' && candidate.coverage_verified === false &&
    Array.isArray(candidate.binding_ids) && candidate.binding_ids.length === 1 &&
    candidate.binding_ids.every(item => typeof item === 'string' && item.length > 0) &&
    Array.isArray(candidate.binding_phrases) && candidate.binding_phrases.length === 1 &&
    candidate.binding_phrases.every(item => typeof item === 'string' && item.length > 0) &&
    Array.isArray(candidate.rules) && candidate.rules.every(item => typeof item === 'string') &&
    Array.isArray(candidate.clauses) && candidate.clauses.every(item => typeof item === 'string');
}

function isActivePolicyImpactReview(value: unknown): value is GroundedActivePolicyImpactReview {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const review = value as Record<string, unknown>;
  const dependencies = review.dependencies;
  if (typeof review.snapshot_id !== 'string' || !review.snapshot_id.trim() ||
    typeof review.diagnostics_truncated !== 'boolean' || dependencies === null ||
    typeof dependencies !== 'object' || Array.isArray(dependencies)) return false;
  const record = dependencies as Record<string, unknown>;
  return record.method === 'signed_phrase_diagnostic_dependencies' && record.coverage_verified === false &&
    Array.isArray(record.claims) && record.claims.length <= 25 && record.claims.every((claim: unknown) => {
      if (claim === null || typeof claim !== 'object' || Array.isArray(claim)) return false;
      const candidate = claim as Record<string, unknown>;
      return typeof candidate.claim_id === 'string' &&
        (candidate.action === null || typeof candidate.action === 'string') &&
        Array.isArray(candidate.clauses) && candidate.clauses.every((item: unknown) => typeof item === 'string') &&
        Array.isArray(candidate.rules) && candidate.rules.every((item: unknown) => typeof item === 'string') &&
        Array.isArray(candidate.binding_ids) && candidate.binding_ids.length === 1 &&
        candidate.binding_ids.every((item: unknown) => typeof item === 'string' && item.length > 0) &&
        Array.isArray(candidate.binding_phrases) && candidate.binding_phrases.length === 1 &&
        candidate.binding_phrases.every((item: unknown) => typeof item === 'string' && item.length > 0);
    });
}

function isActivePolicyCoverage(value: unknown): value is GroundedActivePolicyCoverage {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const summary = value as Record<string, unknown>;
  const counts = [summary.answer_claim_count, summary.uniquely_bound_claim_count,
    summary.ambiguous_binding_claim_count, summary.unbound_claim_count, summary.active_required_fact_count];
  return summary.schema_version === '0.2' && counts.every(count => Number.isSafeInteger(count) && Number(count) >= 0) &&
    Number(summary.uniquely_bound_claim_count) + Number(summary.ambiguous_binding_claim_count) +
      Number(summary.unbound_claim_count) === Number(summary.answer_claim_count) &&
    summary.exact_phrase_matching_only === true && typeof summary.required_facts_registry_verified === 'boolean' &&
    typeof summary.policy_coverage_verified === 'boolean' &&
    isSignedSourceCoverage(summary.source_review) && (!summary.policy_coverage_verified ||
      (Number(summary.answer_claim_count) > 0 && summary.source_review.complete === true &&
        Number(summary.uniquely_bound_claim_count) === Number(summary.answer_claim_count) &&
        summary.ambiguous_binding_claim_count === 0 && summary.unbound_claim_count === 0 &&
        summary.required_facts_registry_verified));
}

function isSignedSourceCoverage(value: unknown): value is GroundedSignedSourceCoverage {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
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

function isBase64(value: string): boolean {
  if (!value || !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) return false;
  try {
    return atob(value).length > 0;
  } catch {
    return false;
  }
}

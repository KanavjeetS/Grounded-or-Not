import type { ValidateFunction } from 'ajv';
import { Ajv2020 } from 'ajv/dist/2020.js';
import formatsModule from 'ajv-formats';
import requestSchema from './contracts/request.schema.json' with { type: 'json' };
import reportSchema from './contracts/report.schema.json' with { type: 'json' };
import actionAnalysisRequestSchema from './contracts/action-analysis-request.schema.json' with { type: 'json' };
import actionAnalysisResponseSchema from './contracts/action-analysis-response.schema.json' with { type: 'json' };
import type { GroundedVerificationRequest } from './contracts/request.generated.js';
import type { GroundedVerificationReport } from './contracts/report.generated.js';
import type { GroundedDraftActionAnalysisRequest } from './contracts/action-analysis-request.generated.js';
import type { GroundedDraftActionAnalysisResponse as ActionAnalysisResponse } from './contracts/action-analysis-response.generated.js';

export type { GroundedVerificationRequest } from './contracts/request.generated.js';
export type { GroundedVerificationReport } from './contracts/report.generated.js';
export type GroundedActionAnalysisRequest = GroundedDraftActionAnalysisRequest;
export type GroundedActionAnalysisResponse = ActionAnalysisResponse;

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

export interface GroundedReplayInputs {
  answer: string;
  policy: string;
  question?: string;
  conversation?: Array<{ role: 'user' | 'assistant'; content: string }>;
  customer_context?: Record<string, unknown>;
  use_tier_a_decomposer?: boolean;
}

export interface GroundedReplayResult {
  schema_version: '0.1';
  expected_hash: string;
  actual_hash: string;
  matched: boolean;
  pipeline: string;
  scope: 'local_current_pipeline';
  degraded: boolean;
  replica_guarantee_verified: false;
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

export interface GroundedPolicyTestRun {
  schema_version: '0.1';
  snapshot_id: string;
  suite_hash: string;
  status: 'PASS' | 'FAIL';
  publication_gate_passed: boolean;
  summary: { total: number; passed: number; failed: number };
  results: Array<{
    case_id: string;
    expected_diagnostic_verdict: string;
    observed_diagnostic_verdict: string;
    status: 'PASS' | 'FAIL';
    reviewer_ids: string[];
    adjudicated: boolean;
    adjudicator_id: string | null;
  }>;
  reviewer_identities_authenticated: false;
  coverage_verified: false;
  registry_review_verified: false;
  natural_language_coverage: false;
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
  ): Promise<Record<string, unknown>> {
    if (!suiteYaml.trim() || suiteYaml.length > 2_000_000) {
      throw new GroundedContractError('suiteYaml must be a non-empty string of at most 2,000,000 characters');
    }
    if (gatesYaml !== undefined && (!gatesYaml.trim() || gatesYaml.length > 100_000)) {
      throw new GroundedContractError('gatesYaml must be a non-empty string of at most 100,000 characters');
    }
    return asRecord(await this.send('/v1/eval', {
      suite: suiteYaml, ...(gatesYaml === undefined ? {} : { gates: gatesYaml }),
    }, options), 'Evaluation response');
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
    options: RequestOptions = {},
  ): Promise<GroundedPreparedApproval> {
    if (asOf !== undefined && !asOf.trim()) throw new GroundedContractError('asOf must be a non-empty date string');
    const body = asRecord(await this.send('/v1/approval-message', {
      snapshot, rules, ...(asOf ? { as_of: asOf } : {}),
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
    const body = asRecord(await this.send('/v1/policy-tests/run', {
      snapshot, rules, registry, candidate_suite: candidateSuite,
      ...(customerContext === undefined ? {} : { customer_context: customerContext }),
      ...(asOf === undefined ? {} : { as_of: asOf }),
    }, options), 'Policy test run response');
    const summary = body.summary;
    const results = body.results;
    if (body.schema_version !== '0.1' || body.snapshot_id !== snapshot.snapshot_id || !isSha256(body.suite_hash)
      || (body.status !== 'PASS' && body.status !== 'FAIL')
      || body.publication_gate_passed !== (body.status === 'PASS')
      || body.reviewer_identities_authenticated !== false || body.coverage_verified !== false
      || body.registry_review_verified !== false || body.natural_language_coverage !== false
      || summary === null || typeof summary !== 'object' || Array.isArray(summary)
      || !Number.isSafeInteger((summary as Record<string, unknown>).total)
      || !Number.isSafeInteger((summary as Record<string, unknown>).passed)
      || !Number.isSafeInteger((summary as Record<string, unknown>).failed)
      || !Array.isArray(results)) {
      throw new GroundedProtocolError('Policy test run response does not match its reviewed-suite contract');
    }
    const counts = summary as Record<string, number>;
    if (counts.total < 0 || counts.passed < 0 || counts.failed < 0
      || counts.total !== results.length || counts.passed + counts.failed !== counts.total
      || body.status !== (counts.failed === 0 ? 'PASS' : 'FAIL')
      || counts.failed !== results.filter(item => item !== null && typeof item === 'object'
        && (item as Record<string, unknown>).status === 'FAIL').length) {
      throw new GroundedProtocolError('Policy test run status and summary do not agree');
    }
    if (results.some(item => item === null || typeof item !== 'object' || Array.isArray(item)
      || typeof (item as Record<string, unknown>).case_id !== 'string'
      || typeof (item as Record<string, unknown>).expected_diagnostic_verdict !== 'string'
      || typeof (item as Record<string, unknown>).observed_diagnostic_verdict !== 'string'
      || ((item as Record<string, unknown>).status !== 'PASS' && (item as Record<string, unknown>).status !== 'FAIL')
      || !Array.isArray((item as Record<string, unknown>).reviewer_ids)
      || ((item as Record<string, unknown>).reviewer_ids as unknown[]).some(reviewer => typeof reviewer !== 'string' || !reviewer)
      || ((item as Record<string, unknown>).reviewer_ids as unknown[]).length !== 2
      || new Set((item as Record<string, unknown>).reviewer_ids as string[]).size !== 2
      || (item as Record<string, unknown>).status !== ((item as Record<string, unknown>).expected_diagnostic_verdict
        === (item as Record<string, unknown>).observed_diagnostic_verdict ? 'PASS' : 'FAIL')
      || typeof (item as Record<string, unknown>).adjudicated !== 'boolean'
      || ((item as Record<string, unknown>).adjudicated === true
        ? typeof (item as Record<string, unknown>).adjudicator_id !== 'string'
          || ((item as Record<string, unknown>).reviewer_ids as string[]).includes((item as Record<string, unknown>).adjudicator_id as string)
        : (item as Record<string, unknown>).adjudicator_id !== null))) {
      throw new GroundedProtocolError('Policy test run contains an invalid case result');
    }
    return body as unknown as GroundedPolicyTestRun;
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
    options: RequestOptions & { reviewedPolicyTests?: GroundedReviewedPolicyTests } = {},
  ): Promise<GroundedPolicyPublication> {
    if (asOf !== undefined && !asOf.trim()) throw new GroundedContractError('asOf must be a non-empty date string');
    const reviewedPolicyTests = options.reviewedPolicyTests;
    const body = asRecord(await this.send('/v1/policy-publication', {
      snapshot, rules, approvals, keyring, ...(asOf ? { as_of: asOf } : {}),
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

  async healthReady(options: RequestOptions = {}): Promise<Record<string, unknown>> {
    const body = await this.send('/health/ready', undefined, options);
    if (body === null || typeof body !== 'object' || Array.isArray(body)) {
      throw new GroundedProtocolError('Readiness response must be a JSON object');
    }
    return body as Record<string, unknown>;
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

  private async send(path: string, body: unknown, options: RequestOptions): Promise<unknown> {
    if (options.idempotencyKey !== undefined && !/^[A-Za-z0-9._~-]{1,128}$/.test(options.idempotencyKey)) {
      throw new GroundedContractError('idempotencyKey must contain 1–128 URL-safe characters');
    }
    let response: Response;
    try {
      const timeoutSignal = AbortSignal.timeout(this.timeoutMs);
      const signal = options.signal ? AbortSignal.any([timeoutSignal, options.signal]) : timeoutSignal;
      const headers = new Headers(this.headers);
      if (body !== undefined) headers.set('content-type', 'application/json');
      if (options.idempotencyKey !== undefined) {
        headers.set('idempotency-key', options.idempotencyKey);
      }
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method: body === undefined ? 'GET' : 'POST',
        headers,
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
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

function isSha256(value: unknown): value is string {
  return typeof value === 'string' && /^sha256:[0-9a-f]{64}$/.test(value);
}

function isBase64(value: string): boolean {
  if (!value || !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) return false;
  try {
    return atob(value).length > 0;
  } catch {
    return false;
  }
}

import type { ValidateFunction } from 'ajv';
import { Ajv2020 } from 'ajv/dist/2020.js';
import formatsModule from 'ajv-formats';
import requestSchema from './contracts/request.schema.json' with { type: 'json' };
import reportSchema from './contracts/report.schema.json' with { type: 'json' };
import type { GroundedVerificationRequest } from './contracts/request.generated.js';
import type { GroundedVerificationReport } from './contracts/report.generated.js';

export type { GroundedVerificationRequest } from './contracts/request.generated.js';
export type { GroundedVerificationReport } from './contracts/report.generated.js';

export class GroundedAPIError extends Error {
  readonly statusCode: number;
  readonly detail: unknown;
  readonly requestId?: string;

  constructor(statusCode: number, detail: unknown, requestId: string | null) {
    const description = typeof detail === 'string' ? detail : detail === undefined ? '' : JSON.stringify(detail);
    super(`Grounded API returned HTTP ${statusCode}${description ? `: ${description}` : ''}${requestId ? ` (request ID: ${requestId})` : ''}`);
    this.name = 'GroundedAPIError';
    this.statusCode = statusCode;
    this.detail = detail;
    if (requestId) this.requestId = requestId;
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

export interface GroundedActionAnalysisRequest {
  snapshot: Record<string, unknown>;
  rules: Record<string, unknown>;
  subject: string;
  action: string;
  object: string;
  customer_context?: Record<string, unknown> | null;
  as_of?: string | null;
  assumptions?: Array<Record<string, unknown>>;
  favorable_open_exceptions?: boolean;
  required_exception_ids?: string[] | null;
  assume_exceptions_absent?: string[] | null;
  assumption_alternatives?: Array<Array<Record<string, unknown>>> | null;
}

export interface GroundedActionAnalysisResponse {
  schema_version: '0.1';
  analysis_scope: 'supplied_rules';
  coverage_verified: false;
  status: string;
  governing_rules: string[];
  sources: Array<Record<string, unknown>>;
  favorable_open_exceptions: boolean;
  [key: string]: unknown;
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

const ajv = new Ajv2020({ allErrors: true, strict: false });
const addFormats = (formatsModule as unknown as { default: (instance: Ajv2020) => Ajv2020 }).default;
addFormats(ajv);
const validateRequest: ValidateFunction = ajv.compile(requestSchema);
const validateReport: ValidateFunction = ajv.compile(reportSchema);

function contractError(label: string, validate: ValidateFunction): GroundedContractError {
  const first = validate.errors?.[0];
  const location = first?.instancePath || '/';
  return new GroundedContractError(`${label} does not match the shared contract at ${location}: ${first?.message ?? 'invalid value'}`);
}

function validateActionAnalysisRequest(request: GroundedActionAnalysisRequest): void {
  if (request === null || typeof request !== 'object' || Array.isArray(request)) {
    throw new GroundedContractError('Action analysis request must be a JSON object');
  }
  const allowed = new Set([
    'snapshot', 'rules', 'subject', 'action', 'object', 'customer_context', 'as_of', 'assumptions',
    'favorable_open_exceptions', 'required_exception_ids', 'assume_exceptions_absent', 'assumption_alternatives',
  ]);
  if (Object.keys(request).some(key => !allowed.has(key))) {
    throw new GroundedContractError('Action analysis request contains unsupported fields');
  }
  const plainObject = (value: unknown): value is Record<string, unknown> =>
    value !== null && typeof value === 'object' && !Array.isArray(value);
  if (!plainObject(request.snapshot) || !plainObject(request.rules)
    || ![request.subject, request.action, request.object].every(value => typeof value === 'string' && value.trim())) {
    throw new GroundedContractError('Action analysis needs snapshot and rules objects and nonempty subject, action, and object strings');
  }
  if (request.customer_context !== undefined && request.customer_context !== null && !plainObject(request.customer_context)) {
    throw new GroundedContractError('Action analysis customer_context must be an object or null');
  }
  if (request.as_of !== undefined && request.as_of !== null && typeof request.as_of !== 'string') {
    throw new GroundedContractError('Action analysis as_of must be a string or null');
  }
  if (request.assumptions !== undefined
    && (!Array.isArray(request.assumptions) || request.assumptions.some(item => !plainObject(item)))) {
    throw new GroundedContractError('Action analysis assumptions must be an array of objects');
  }
  if (request.favorable_open_exceptions !== undefined && typeof request.favorable_open_exceptions !== 'boolean') {
    throw new GroundedContractError('Action analysis favorable_open_exceptions must be a boolean');
  }
  for (const field of ['required_exception_ids', 'assume_exceptions_absent'] as const) {
    const identifiers = request[field];
    if (identifiers !== undefined && identifiers !== null
      && (!Array.isArray(identifiers) || identifiers.some(item => typeof item !== 'string'))) {
      throw new GroundedContractError(`Action analysis ${field} must be an array of strings or null`);
    }
  }
  const alternatives = request.assumption_alternatives;
  if (alternatives !== undefined && alternatives !== null
    && (!Array.isArray(alternatives) || alternatives.length === 0
      || alternatives.some(group => !Array.isArray(group) || group.length === 0 || group.some(item => !plainObject(item))))) {
    throw new GroundedContractError('Action analysis assumption_alternatives must be a nonempty array of nonempty object arrays or null');
  }
}

function isActionAnalysisResponse(body: unknown): body is GroundedActionAnalysisResponse {
  if (body === null || typeof body !== 'object' || Array.isArray(body)) return false;
  const result = body as Record<string, unknown>;
  return result.schema_version === '0.1' && result.analysis_scope === 'supplied_rules'
    && result.coverage_verified === false && typeof result.status === 'string'
    && Array.isArray(result.governing_rules) && result.governing_rules.every(item => typeof item === 'string')
    && Array.isArray(result.sources) && typeof result.favorable_open_exceptions === 'boolean';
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
    validateActionAnalysisRequest(request);
    const body = await this.send('/v1/action-analysis', request, options);
    if (!isActionAnalysisResponse(body)) {
      throw new GroundedProtocolError('Action analysis response does not match the draft diagnostic contract');
    }
    return body;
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
    let response: Response;
    try {
      const timeoutSignal = AbortSignal.timeout(this.timeoutMs);
      const signal = options.signal ? AbortSignal.any([timeoutSignal, options.signal]) : timeoutSignal;
      const headers = new Headers(this.headers);
      if (body !== undefined) headers.set('content-type', 'application/json');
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
        if (!response.ok) throw new GroundedAPIError(response.status, raw, response.headers.get('x-request-id'));
        throw new GroundedProtocolError(`Grounded API HTTP ${response.status} response was not valid JSON: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    if (!response.ok) {
      const detail = payload !== null && typeof payload === 'object' && 'detail' in payload
        ? (payload as { detail: unknown }).detail
        : payload;
      throw new GroundedAPIError(response.status, detail, response.headers.get('x-request-id'));
    }
    if (payload === undefined) throw new GroundedProtocolError('Grounded API returned an empty response');
    return payload;
  }
}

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

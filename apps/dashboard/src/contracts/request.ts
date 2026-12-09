import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/request.schema.json';
import type { GroundedVerificationRequest } from './request.generated';

const validateRequest = new Ajv2020({ allErrors: true, strict: false })
  .compile<GroundedVerificationRequest>(schema);

export function parseRequest(value: unknown): GroundedVerificationRequest {
  if (!validateRequest(value)) {
    const issue = validateRequest.errors?.[0];
    const location = issue?.instancePath || 'request';
    const reason = issue?.message ? `: ${issue.message}` : '';
    throw new Error(`The verification request is invalid at ${location}${reason}.`);
  }
  return value;
}

import { createContractAjv } from './ajv';
import schema from '../../../../schemas/request.schema.json';
import type { GroundedVerificationRequest } from './request.generated';

const validateRequest = createContractAjv()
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

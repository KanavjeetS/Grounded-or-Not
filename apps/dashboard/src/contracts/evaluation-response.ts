import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/evaluation-response.schema.json';
import type { GroundedOrNotEvaluationResponse } from './evaluation-response.generated';

const validate = new Ajv2020({ allErrors: true, strict: false }).compile<GroundedOrNotEvaluationResponse>(schema);

export function parseEvaluationResponse(value: unknown): GroundedOrNotEvaluationResponse {
  if (!validate(value)) {
    const issue = validate.errors?.[0];
    const location = issue?.instancePath || 'response';
    const reason = issue?.message ? `: ${issue.message}` : '';
    throw new Error(`The evaluation response is invalid at ${location}${reason}.`);
  }
  return value;
}

import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/report.schema.json';
import type { GroundedVerificationReport } from './report.generated';

const validateReport = new Ajv2020({ allErrors: true, strict: false })
  .compile<GroundedVerificationReport>(schema);

export function parseReport(value: unknown): GroundedVerificationReport {
  if (!validateReport(value)) {
    const issue = validateReport.errors?.[0];
    const location = issue?.instancePath || 'report';
    throw new Error(`The verification service returned an invalid report at ${location}.`);
  }
  return value;
}

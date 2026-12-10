import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/report.schema.json';
import type { GroundedVerificationReport } from './report.generated';

const validateReport = new Ajv2020({ allErrors: true, strict: false })
  .compile<GroundedVerificationReport>(schema);

function hasOrderedDurationRanges(value: unknown): boolean {
  if (!value || typeof value !== 'object' || !('claims' in value) || !Array.isArray(value.claims)) return true;
  for (const claim of value.claims) {
    if (!claim || typeof claim !== 'object' || !('slots' in claim) || !claim.slots || typeof claim.slots !== 'object') continue;
    if (!('durations' in claim.slots) || !Array.isArray(claim.slots.durations)) continue;
    for (const duration of claim.slots.durations) {
      if (!duration || typeof duration !== 'object' || !('range' in duration)) continue;
      const range = duration.range;
      if (!Array.isArray(range) || range.length !== 2 ||
          !Number.isInteger(range[0]) || !Number.isInteger(range[1]) || range[0] > range[1]) return false;
    }
  }
  return true;
}

export function parseReport(value: unknown): GroundedVerificationReport {
  if (!validateReport(value)) {
    const issue = validateReport.errors?.[0];
    const location = issue?.instancePath || 'report';
    throw new Error(`The verification service returned an invalid report at ${location}.`);
  }
  if (!hasOrderedDurationRanges(value)) {
    throw new Error('The verification service returned an invalid report at claims.slots.durations.range.');
  }
  return value;
}

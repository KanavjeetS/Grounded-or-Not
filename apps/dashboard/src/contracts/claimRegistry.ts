import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/claim-diagnostic.schema.json';
import type { StructuredClaimDiagnosticRegistry } from './claim-diagnostic.generated';

const validateRegistry = new Ajv2020({ allErrors: true, strict: false })
  .compile<StructuredClaimDiagnosticRegistry>(schema);

export function parseClaimRegistry(value: unknown): StructuredClaimDiagnosticRegistry {
  if (!validateRegistry(value)) {
    const issue = validateRegistry.errors?.[0];
    const location = issue?.instancePath || 'registry';
    const reason = issue?.message ? `: ${issue.message}` : '';
    throw new Error(`The claim diagnostic registry is invalid at ${location}${reason}.`);
  }
  return value;
}

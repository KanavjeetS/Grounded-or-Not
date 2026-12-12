import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/policy-test-run.schema.json';
import type { ReviewedStructuredPolicyTestRun } from './policy-test-run.generated';

const validatePolicyTestRun = new Ajv2020({ allErrors: true, strict: false })
  .compile<ReviewedStructuredPolicyTestRun>(schema);

export function parsePolicyTestRun(value: unknown): ReviewedStructuredPolicyTestRun {
  if (!validatePolicyTestRun(value)) {
    const issue = validatePolicyTestRun.errors?.[0];
    const location = issue?.instancePath || 'policy test run';
    throw new Error(`The policy test service returned an invalid response at ${location}.`);
  }
  const result = value as ReviewedStructuredPolicyTestRun;
  const { total, passed, failed } = result.summary;
  if (total !== result.results.length || passed + failed !== total
    || failed !== result.results.filter(item => item.status === 'FAIL').length
    || result.status !== (failed === 0 ? 'PASS' : 'FAIL')
    || result.results.some(item => item.status !== (item.expected_diagnostic_verdict === item.observed_diagnostic_verdict ? 'PASS' : 'FAIL'))) {
    throw new Error('The policy test service returned result counts or case statuses that disagree.');
  }
  return result;
}

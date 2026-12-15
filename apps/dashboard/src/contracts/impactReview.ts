import { createContractAjv } from './ajv';
import schema from '../../../../schemas/impact-review.schema.json';
import type { CandidatePolicyImpactDependencies } from './impact-review.generated';

const validateImpactReview = createContractAjv().compile<CandidatePolicyImpactDependencies>(schema);

export function parseImpactReviews(value: unknown): CandidatePolicyImpactDependencies[] {
  if (!Array.isArray(value) || value.length > 1000) {
    throw new Error('Impact reviews must be an array of at most 1000 snapshot review objects.');
  }
  return value.map((review, reviewIndex) => {
    if (!validateImpactReview(review)) {
      const issue = validateImpactReview.errors?.[0];
      const location = issue?.instancePath || 'root';
      const reason = issue?.message ? `: ${issue.message}` : '';
      throw new Error(`Impact review ${reviewIndex + 1} is invalid at ${location}${reason}.`);
    }
    const typedReview = review as CandidatePolicyImpactDependencies;
    const claims = typedReview.dependencies.claims as { claim_id: string }[];
    const claimIds = claims.map(claim => claim.claim_id);
    if (new Set(claimIds).size !== claimIds.length) {
      throw new Error(`Impact review ${reviewIndex + 1} contains duplicate claim IDs.`);
    }
    return typedReview;
  });
}

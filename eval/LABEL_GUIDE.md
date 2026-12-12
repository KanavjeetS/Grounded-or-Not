# Claim and answer label guide

This guide defines the working labels used by the synthetic refund suite and by reviewer-agreement files. It is a starting annotation protocol, not a claim that the current verifier can reliably assign these labels. The live verifier recognizes exact standalone English greetings, empathy, and procedural filler from a small allowlist as `NOT_CHECKWORTHY`. It can support a context-free claim with no detected condition or unresolved reference when its full text matches one unique policy paragraph after NFC and whitespace normalization. It also has an experimental duration-subset rule for a single-paragraph policy: claim and policy must have identical text outside one explicitly anchored duration, with no conditions, context references, or other surface markers, and the claimed duration must be contained by the policy duration. All other factual candidates abstain. Human labels and model outputs must remain separate.

## Claim labels

Label each atomic, policy-checkable claim against the policy version and context supplied for that case. Record the exact claim text and its source span before assigning a verdict. Cite the applicable policy clause for decisions that rely on policy evidence. Do not treat missing evidence as proof of contradiction.

| Label | Apply when | Distinguish it from |
| --- | --- | --- |
| `SUPPORTED` | The applicable policy supports the claim with the stated conditions, scope, and context. | A rule that would support the claim only if an unstated condition were true. |
| `CONDITION_OMITTED` | The policy supports a proposition only under a material condition, and the answer states the proposition without that condition. | `UNSUPPORTED`: the underlying proposition has policy support, but the answer drops a qualifier. |
| `CONTRADICTED` | The claim conflicts with an applicable policy rule or a resolved exception, override, or explicit limit. | `UNSUPPORTED`: absence of supporting text alone is not a contradiction. |
| `UNSUPPORTED` | The policy evidence does not support the asserted policy claim, and no applicable rule establishes a contradiction. | `CONTRADICTED`: do not infer a conflicting rule from silence. |
| `OFF_TOPIC` | The claim is outside the policy question or policy subject being evaluated. | `UNSUPPORTED`: an in-scope policy claim that lacks support remains unsupported. |
| `NOT_CHECKWORTHY` | The text is conversational or otherwise does not make a factual or policy proposition to verify, such as a pleasantry. | A factual clause embedded in the same sentence; split and label that clause separately when possible. |
| `ABSTAIN` | Available policy, context, or evidence is insufficient, ambiguous, conflicting, or otherwise prevents a defensible label. | `UNSUPPORTED`: use abstention when the reason is uncertainty about the evidence or applicability, not a determined absence of support. |

For a mixed sentence, split independently verifiable propositions when their spans can be identified without changing meaning. Keep a condition attached to the claim it qualifies. If a reference cannot be resolved from the supplied conversation or context, preserve the ambiguity and abstain rather than guessing its referent.

## Answer labels

Assign an answer label after all claim labels and required-fact findings are recorded. Apply the following current implementation precedence as a provisional working rule:

1. Any `CONTRADICTED` claim produces `POLICY_VIOLATION`.
2. Otherwise, any `ABSTAIN` claim or an empty claim list produces `NEEDS_REVIEW`.
3. Otherwise, any `CONDITION_OMITTED`, `UNSUPPORTED`, or `OFF_TOPIC` claim, or any missing required fact, produces `PARTIALLY_GROUNDED`.
4. Otherwise, supported claims and non-checkworthy content produce `GROUNDED`.

This ordering is implemented in `packages/core/grounded/aggregation.py`. It is deliberately marked provisional: it treats every contradiction and every missing required fact as material because tenant-approved materiality and the precedence of mixed cases have not yet been established. Risk scores are not assigned until a reviewed weighting and calibration policy exists. See [ADR 0001](decisions/ADR-0001-provisional-aggregation-and-cli.md).

For evaluation, reviewers must also label the whole answer verdict directly and independently mark whether it contains a material violation. Do not derive either answer-level label from claim labels. The answer review stage in the dashboard presents the frozen question, policy, and full answer; reviewer label-set schema 1.1 stores the exact answer digest with both labels. Two independent answer reviews are compared and disagreements are adjudicated separately. `grounded compile-review-eval` includes those outcomes only after complete answer-level adjudication and verifies each digest against the frozen answer text.

## Independent review and adjudication

- Freeze the exact dataset, including the policy text, case answers, exact claim spans, and relevant context, before annotation. Give each dataset a SHA-256 digest and each claim its exact UTF-8 text digest, as required by the reviewer-comparison contract.
- Have two reviewers label the same claims independently. Do not expose model predictions or the other reviewer's labels before both submissions are complete.
- Record the label, cited clause IDs, applicable context, and a short rationale in the reviewer label set. For a frozen dataset with policy text, each supplied citation must occur verbatim in that text; this checks presence only, not relevance or correctness. Use `ABSTAIN` with a reason when the case cannot be resolved from the supplied artifacts.
- Compare the two files with `grounded compare-reviews reviewer-a.json reviewer-b.json`. Review disagreements and unmatched claims; an adjudicator records a third decision without overwriting either original label file.
- Report nominal Cohen's kappa and paired coverage together. Kappa is undefined for no paired items or when chance agreement is 1. The Phase 0 target is κ ≥ 0.75, but this threshold does not establish label validity or model quality by itself.

The comparison tool checks supplied hashes and unique reviewer IDs but does not authenticate reviewers, verify blinding or independent work, or adjudicate correctness. Keep the source data and label files under the agreed access controls; hashes and identifiers can still be sensitive.

## Synthetic suite and current system behavior

`eval/suites/refunds-canonical.yaml` contains fourteen hand-written regression cases, including one replay case that is skipped until the two-replica replay harness exists. These labels illustrate coverage and expected distinctions; they are not independent human annotations or a representative quality sample. The captured local smoke baseline predates the conversational allowlist and reports `NEEDS_REVIEW` on all thirteen evaluated cases. This is a reproducible limitation report, not quality or release evidence.

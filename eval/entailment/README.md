# Synthetic claim-entailment set

Labelled (claim, policy excerpt) pairs for measuring the entailment stage in
[`grounded.entailment`](../../packages/core/grounded/entailment.py). **Every case is synthetic.** The
policies are invented support policies for refunds, shipping, warranty, cancellation, and data privacy;
they describe no real company, customer, or contract.

| File | Split | Cases | supported | contradicted | not_mentioned | Use |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `dev.jsonl` | dev | 115 | 36 | 54 | 25 | Building the checker and fitting thresholds |
| `test.jsonl` | held-out | 87 | 30 | 37 | 20 | Scored once, after the code was committed |
| `calibration-lexical.json` | - | - | - | - | - | Output of the dev-only threshold search |

## Fields

Each JSONL row has `id`, `split`, `synthetic` (always `true`), `domain`, `excerpt_id`,
`policy_excerpt`, `claim`, `label`, and `subtype`.

- `supported`: the excerpt states the claim, including any condition the claim depends on.
- `contradicted`: the claim conflicts with the excerpt. Subtypes record the error: `wrong_number`,
  `wrong_amount`, `wrong_deadline`, `wrong_unit`, `wrong_anchor`, `negation_flip`, `dropped_condition`
  (an explicit "any/all/at any time"), `dropped_condition_silent` (the condition simply disappears),
  `invented_benefit`, `wrong_channel`, `wrong_remedy`, `wrong_scope`, and a few one-off kinds.
- `not_mentioned`: the excerpt neither supports nor contradicts the claim.

## How the splits were made

- Splits are grouped by policy excerpt: no excerpt appears in both files, so the test set measures
  transfer to unseen policy text, not memorized wording.
- Both files were written in one pass and committed (`0e7ef3c`) **before** the checker existed. The test
  file has not changed since; its SHA-256 is
  `ac8c50606297f5d092e6f1443cfcc28243501df1047969754b303ccada71ff75`.
- Nine dev cases (`dropped_condition_silent` plus one `detail_dropped` guard) were added afterwards, when
  the existing [refunds-canonical suite](../suites/refunds-canonical.yaml) showed that a claim could drop a
  subject restriction without using "any" or "all". That suite is therefore development data too.
- Thresholds are fitted on dev only (`python -m grounded.entailment_eval calibrate`). The test split
  was scored once with the committed code; the result is in
  [`eval/results/entailment-heldout-lexical.json`](../results/entailment-heldout-lexical.json).

## Limits

- The cases were written by the same AI coding agent that wrote the lexical checker, with no second
  annotator and no adjudication. Phrasing is cleaner and more uniform than real support answers, so
  expect real-world accuracy to be lower than the numbers measured here.
- One claim per row, one short excerpt per policy. Multi-clause answers, multi-document policies,
  customer context, and conversation history are not covered.
- 87 held-out cases give wide intervals; the JSON results include one-sided 95% upper bounds.

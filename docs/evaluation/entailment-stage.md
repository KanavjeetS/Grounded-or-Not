# Entailment stage: design and measured results

## Why it exists

Before this stage, `grounded.verifier.verify` could decide only two kinds of claim: an exact copy of
one policy paragraph, and one narrow duration-subset rule. Every other factual claim was `ABSTAIN`,
so every realistic answer went to human review. The repository's only results table
([refunds-canonical baseline](../../eval/baselines/refunds-canonical-2026-12-08.md)) shows 0/13 answer
accuracy with 100% abstention.

The entailment stage revisits those abstentions without weakening the fail-closed design.

```mermaid
flowchart LR
    A[answer + policy] --> V[verify: segmentation, slots,<br/>exact echo, duration rule]
    V -->|claims already decided| R[report]
    V -->|ABSTAIN factual claims| G{guards}
    G -->|non-factual, unresolved it/they/this,<br/>incomplete clause retrieval| R
    G --> S[EntailmentStage]
    S -->|score every policy paragraph| B[(backend:<br/>lexical default, NLI optional)]
    B --> S
    S -->|contradiction ≥ t_c| C[CONTRADICTED + evidence]
    S -->|every paragraph neutral ≥ t_n| U[UNSUPPORTED]
    S -->|decide mode only: entailment ≥ t_s<br/>and no paragraph ≥ veto| P[SUPPORTED + evidence]
    S -->|otherwise, or backend error| X[ABSTAIN]
    C --> AG[aggregate_answer]
    U --> AG
    P --> AG
    X --> AG
    AG --> R
```

## Safety contract

These hold for every backend and are covered by `tests/test_entailment.py`:

- Only `ABSTAIN` claims are revisited. Rule decisions (`exact_policy_echo_v1`, the duration rules)
  are never changed.
- A backend exception, a score that is not a valid probability triple, an empty claim, or a policy
  over the exhaustive clause limit keeps the claim at `ABSTAIN`.
- Questions, hedges, instructions, and claims with unresolved references (`it`, `they`, `this`,
  `there`, ...) cannot become `SUPPORTED`. `you/your/we/our/us` are treated as the two conversation
  participants.
- `SUPPORTED` needs the support threshold on one paragraph **and** no paragraph at or above the veto
  threshold, so a conflicting clause anywhere in the policy blocks it.
- `UNSUPPORTED` needs every paragraph to score neutral. `UNSUPPORTED` and `CONTRADICTED` aggregate to
  `PARTIALLY_GROUNDED` or `POLICY_VIOLATION`, never `GROUNDED`.
- Reports stay `degraded: true`; `provenance.models.entailment_stage` records the stage version, mode,
  backend, and a digest of the thresholds, and the report hash is recomputed.

### Screen mode (default) and decide mode (opt-in)

`EntailmentStage(backend, thresholds)` runs in **screen** mode: it can add `CONTRADICTED` and
`UNSUPPORTED`, but never `SUPPORTED`, so it cannot widen what the guardrail delivers. Passing
`emit_support=True` enables **decide** mode. Decide mode allowed 2 of 37 contradicted held-out claims
(below), so it must stay behind a human review gate until it is re-measured on independent,
human-labelled data. Screen mode was made the default **after** the held-out run; its numbers are a
deterministic function of the same run (every decide-mode `SUPPORTED` becomes `ABSTAIN`), and no
threshold or rule was changed.

## Backends

**`LexicalConsistencyBackend` (default).** Deterministic, CPU-only, no weights. It splits the policy
into clauses, aligns the claim to the best-matching clause, and checks:

- numbers, money, percentages, clock times, counts, and durations (calendar vs business days; weeks,
  months, and years converted to days, with 5% tolerance for month/year conversions);
- comparators (`within`/`under`/`before` vs `after`/`over`) and date anchors
  (`of delivery` vs `of purchase`);
- negation parity (`not`, `never`, `no`, `without`, `unless`, `except`, ...), universal quantifiers
  that overreach a restricted clause, dropped `if/unless/over $X/within N days` conditions, and
  dropped subject restrictions;
- a small antonym list (`free`/`fee`, ...) and contrast sets (`email`/`text`/`phone`, `month`/`year`,
  `standard`/`express`, ...) that block support;
- content-word coverage of the claim by the policy (light stemming plus a support-domain synonym table).

**`NliEntailmentBackend` (optional).** Wraps the pinned `tasksource/ModernBERT-large-nli` scorer in
`grounded.modernbert` (or any object with `score(evidence, claim)` returning the three probabilities).
Invalid outputs raise, which the stage turns into `ABSTAIN`. It is tested with fakes only: the model
was **not** run for this change, so there are no NLI numbers here, and its packaged thresholds
(`UNCALIBRATED_NLI_THRESHOLDS`, 0.98) are placeholders. To measure it, download the pinned artifacts
(see [models/README.md](../../models/README.md)), install `--extra benchmark-nli`, and run the same
commands with `--backend nli --model-dir DIR`, calibrating on dev first.

## Calibration (dev split only)

`python -m grounded.entailment_eval calibrate` searches 4,235 threshold combinations on the dev split.
It keeps combinations with **zero** dev allows of contradicted or not-mentioned claims and precision
at least 0.9 for every emitted label, then maximizes correct decisions, preferring higher decision
thresholds and a lower veto on ties. It refuses to write a result if the fast search and the full report
pipeline disagree. Result ([calibration-lexical.json](../../eval/entailment/calibration-lexical.json)):
support 0.80, contradiction 0.45, unsupported 0.60, veto 0.20.

Dev split, decide mode (115 cases; optimistic because the checker was built on these cases):
accuracy 77.4%, abstention 19.1%, 0/54 contradicted claims allowed, 0/25 not-mentioned claims allowed.

## Held-out results

87 synthetic cases on 20 policy excerpts never seen during development, scored once
([full JSON](../../eval/results/entailment-heldout-lexical.json)).

| System | Accuracy | Abstained | Contradicted claims allowed | Not-mentioned claims allowed |
| --- | ---: | ---: | ---: | ---: |
| Current verifier (baseline) | 0.0% | 100% | 0/37 | 0/20 |
| + entailment stage, screen mode (default) | 42.5% | 43.7% | 0/37 (95% upper bound 7.8%) | 0/20 |
| + entailment stage, decide mode (opt-in) | 64.4% | 19.5% | **2/37 = 5.4%** (95% upper bound 16.1%) | 0/20 |

| Label | Screen precision / recall | Decide precision / recall |
| --- | --- | --- |
| supported (30) | - / 0% | 90.5% / 63.3% |
| contradicted (37) | 73.0% / 73.0% | 73.0% / 73.0% |
| not mentioned (20) | 83.3% / 50.0% | 83.3% / 50.0% |

Calibration of decided cases (decide mode): expected calibration error 0.023 over 70 decisions;
the 0.8-1.0 confidence bin held 42 decisions at 90.5% accuracy with mean confidence 0.917. The raw
lexical scores are poorly calibrated as probabilities (multi-class Brier score 0.396, argmax accuracy
71.3%); the thresholds, not the raw scores, carry the decision.

Contradictions caught, by kind (37 held-out): negation flip 8/8, wrong scope 2/2, wrong anchor 1/1,
dropped condition 5/6, wrong deadline 3/4, invented benefit 2/3, wrong number 6/10, and 0 of 3
one-off cases (added condition, invented use, wrong channel).

On the pre-existing [refunds-canonical](../../eval/suites/refunds-canonical.yaml) answer-level suite
(13 cases, used during development, so not held-out), answer matches went from 0/13 to 2/13 in screen
mode and 3/13 in decide mode, with no `GROUNDED` verdict on a case labelled otherwise.

### What went wrong on the held-out set

- **Allowed contradictions (decide mode).** "Everyone gets free two-day shipping." against a Plus-only
  policy that also says "orders of any size": the universal-quantifier check stands down when the
  policy clause itself contains "any". "Refurbished products have the standard 1-year warranty."
  against "a 90-day warranty instead of the standard 1-year warranty": the checker does not read
  "instead of", so the 1-year value matched.
- **False blocks.** 7 of 30 supported claims were marked contradicted. Five came from the
  dropped-condition check firing on a paraphrased condition ("unless it is defective" vs "unless the
  product is defective"; "unless it arrived damaged" vs "except when the item arrived damaged"), one
  from the universal-quantifier check ("any customs duties"), and one from negation parity after a `;`
  split ("Card numbers are handled by our payment processor" aligned with the negated half). These fail
  safe but would add review noise.
- **Abstentions.** Numbers in a clause that also carries an unrelated quantity ("within one hour of
  purchase" vs "until they enter processing") and paraphrases outside the synonym table.

## Reproduce

```bash
uv sync --locked
uv run --locked python -m grounded.entailment_eval calibrate --dev eval/entailment/dev.jsonl \
  --out eval/entailment/calibration-lexical.json
uv run --locked python -m grounded.entailment_eval evaluate --cases eval/entailment/test.jsonl \
  --thresholds eval/entailment/calibration-lexical.json --suite eval/suites/refunds-canonical.yaml \
  --format table --out eval/results/entailment-heldout-lexical.json
```

`tests/test_entailment_eval.py` recomputes both committed files, so a change to the checker fails CI
until the results are regenerated and the numbers above are updated.

## Use from Python

```python
from grounded.entailment import (LEXICAL_THRESHOLDS, EntailmentStage, LexicalConsistencyBackend,
                                 verify_with_entailment)

report = verify_with_entailment(answer, policy)  # screen mode
decide = EntailmentStage(LexicalConsistencyBackend(), LEXICAL_THRESHOLDS, emit_support=True)
report = verify_with_entailment(answer, policy, stage=decide)  # review-gated use only
```

### Runtime integration (portfolio branch)

Use `grounded check --policy policy.txt --answer answer.txt --entailment-screen` or set the strict JSON
boolean `"entailment_screen": true` on `POST /v1/verify`, `POST /v1/guardrail` (with `"mode": "inline"`),
or an ordinary batch request item. Omitting it, or passing false, preserves the legacy report and hash.
The only runtime backend is the bundled, CPU-only English lexical screen with pinned thresholds:
it can flag or abstain, never grant new support. Reports still declare degraded operation. A screen with
more than 256 claim/paragraph pairs or more than 250,000 pairwise input characters is refused rather
than returning an unscreened result. Normal claim/paragraph limits still apply.

Replay infers the deterministic screen from the recorded backend/version/threshold identity; callers
provide the same answer, policy and context, not a new threshold or a model. An unknown identity
(including experimental decide/NLI reports) fails explicitly. Signed active-policy paths and model
review remain separate; this option does not change their trust or delivery decisions. Disabling the
option rolls new requests back to the existing deterministic verifier and does not alter stored reports.


## Limits

- All data is synthetic and was written by the same agent that wrote the checker; there is no second
  annotator. Treat these numbers as an engineering regression baseline, not production accuracy.
- The lexical backend has no world knowledge: "store credit" vs "original payment method",
  "immediately" vs "at the end of the billing period", and "instead of" are invisible to it.
- 87 held-out cases give wide intervals. Before enabling decide mode for delivery, re-measure on
  independent, adjudicated, real (de-identified) answers and require a zero unsafe-pass point estimate
  with an acceptable upper bound.

**English tokenizer guard.** The production-entrypoint lexical screen is explicitly a *provisional* English
heuristic: its versioned backend `lexical-consistency-v1-ascii-coverage-v2` abstains when it cannot
represent all input letters or finds no alphabetic text. If any candidate source is unreadable, abstention
takes precedence for that undecided claim; original deterministic decisions remain unchanged. This guard
does not identify languages or make the heuristic reliable for English. The earlier `lexical-consistency-v1`
screen remains available only through recorded-provenance replay and the original research helper.
See the [initial and follow-up development results](../../eval/external_xnli/README.md).

### Opt-in local CPU model screen (experimental; Linux only)

The default verifier and lexical request flag do not load model dependencies. To enable a separate
local model **review** profile, operators must install the pinned `benchmark-nli` dependencies in a
dedicated interpreter, provision the five pinned files from [model instructions](../../models/README.md),
and set:

```sh
export GROUNDED_NLI_SCREEN_PYTHON=/absolute/path/to/model-env/bin/python
export GROUNDED_NLI_SCREEN_MODELS=/absolute/path/to/hash-pinned-model
export GROUNDED_NLI_SCREEN_LOCK=/absolute/path/to/private-runtime-directory/admission.lock
grounded check --policy policy.txt --answer answer.txt --entailment-model-screen
```

All three paths are operator configuration, never request data. Use the same private admission-lock file
across all processes on a host. Keep model assets read-only during use and restrict the optional
model interpreter to local egress-disabled deployment. The worker uses isolated interpreter mode,
offline-library flags, local-only hash-verified weights, safetensors and no remote model code.
It receives only request pairs over standard input and scores through the exact pinned scorer.
The installed default package does not bundle the model, Torch, Transformers or an inference provider.

For HTTP `/v1/verify`, `/v1/guardrail` (mode inline), and normal batch requests, opt in with
`"entailment_model_screen": true` **instead of** `entailment_screen`. Signed active-policy decisions
remain unchanged. Every model run is a separate subprocess, one active inference per configured
host lock; a busy lock abstains immediately rather than creating an inference queue. The profile
limits work to four eligible claim/paragraph pairs, 12,000 input characters and 2,048 tokenizer
tokens per pair (no truncation); the child has 8 GiB virtual-address and 40 CPU-second limits,
with a 60-second parent wall-clock timeout and single-thread CPU execution. Missing artifacts,
unsupported script coverage, invalid output, timeouts or saturation leave undecided claims
at abstention, with no lexical fallback. The worker does not itself enforce OS egress or fleet-wide
limits; operators must supply those separately. The per-request cold load is slow (local measured
~13.6 seconds), so do not advertise this as an inline low-latency SLO or production-qualified service.

Model confidence thresholds are unchanged, explicitly **uncalibrated** placeholders; the profile
never emits new support, remains degraded and hands off. A successful screened report records
the pinned model/revision, backend profile, runtime digest (software/runtime/artifact manifest), and
threshold digest. Replay requires that exact runtime identity, inputs and reproducible scores; missing
runtime, differently configured artifacts, or previous unavailable-runtime outcome returns an explicit
replay error instead of silently substituting lexical scores. Both original lexical profiles retain their
own replay behavior. The setup has been exercised on a simple synthetic Monday-opening contradiction:
the actual CPU checkpoint produced contradiction probability 0.999023, and a second inference replay
matched the canonical report hash. This is an integration smoke test, not an accuracy claim.

An independent evaluator's [frozen first policy triage study](frozen-first-policy-triage.md) documents
measured shortcomings of the preceding candidate on public policy facts. Its original aggregate is
retained verbatim; it is negative evidence, not training data or evidence of model qualification.

The [second disjoint evaluator-authored technical-policy holdout](second-frozen-holdout/README.md)
compared the fixed default, lexical and pinned model screens on 36 English cases. Results were
0/36, 9/36 and 5/36 exact claim labels, respectively; lexical detected 9/24 risk labels and the
model 5/24. Both caught only 4/12 contradictions. The model's five emitted risk labels were all
correct in this small sample versus 9 of 15 lexical labels, but two model rows were unavailable,
and none of the 108 requests demonstrated automatic delivery. The model remains strictly optional.
The evaluator's report records all failure denominators and explicitly adverse coverage results.

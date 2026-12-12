# ADR 0001: Provisional answer aggregation and CLI exit policy

- **Status:** Provisional; requires product and subject-matter-expert review before production decisions
- **Date:** 2026-12-09
- **Scope:** Local verifier answer aggregation, command-line exit behavior, and CI output

## Context

The report contract distinguishes seven claim labels and four answer labels. The current verifier does not generally prove factual claim verdicts and reports remain marked degraded. A small exact-surface allowlist identifies standalone English greetings, empathy, and procedural filler as `NOT_CHECKWORTHY`. A narrow identity rule can label a context-free, unqualified claim `SUPPORTED` when its complete text matches one unique policy paragraph after NFC and whitespace normalization. An experimental duration-subset rule also supports a claim only when it matches the sole policy paragraph outside one explicitly anchored duration, with no detected conditions, context references, or other surface markers, and the claim duration is contained by the policy duration. These restricted rules do not establish general semantic verification. The project still needs deterministic behavior for fixtures, report consumers, and CI gates while the decision semantics and materiality policy are being validated.

## Current decision

Use the deterministic precedence implemented by `grounded.aggregation.aggregate_answer`:

1. No claims: `NEEDS_REVIEW`.
2. Any `CONTRADICTED`: `POLICY_VIOLATION`.
3. Otherwise, any `ABSTAIN`: `NEEDS_REVIEW`.
4. Otherwise, any missing required fact or claim labeled `CONDITION_OMITTED`, `UNSUPPORTED`, or `OFF_TOPIC`: `PARTIALLY_GROUNDED`.
5. Otherwise: `GROUNDED`.

Until a reviewed materiality policy exists, this implementation treats every contradiction and every missing required fact as material. It does not calculate a risk score. The CLI returns verdict codes `0` for `GROUNDED`, `10` for `PARTIALLY_GROUNDED`, `20` for `POLICY_VIOLATION`, and `30` for `NEEDS_REVIEW`. `--fail-on` may narrow the CI failure set without altering the report verdict. Invalid input exits `2`; runtime or dependency failures handled by the CLI exit `3`.

## Rationale

The behavior is deterministic, conservative in the absence of evidence, and explicit in machine-readable reports and exit codes. A separate fail policy lets scripts gate on a chosen verdict without changing the underlying report. The checked-in CLI interface and exit-code contract lives in `schemas/cli-interface.json`.

## Consequences and limits

- A contradiction wins over an abstention; this precedence still needs review for mixed and low-materiality cases.
- Unknown or informational materiality does not currently reduce contradiction severity.
- Factual candidates abstain and result in review except for the restricted `exact_policy_echo_v1` identity case and experimental `exact_duration_subset_v1` case. Only standalone phrases on the explicit conversational allowlist or a qualifying exact policy echo or duration subset can currently yield an automatic `GROUNDED` result; reports remain degraded.
- CLI exit status is an integration signal, not a substitute for reading the structured report.
- The generated interface contract freezes current command metadata and declared exit codes; it does not prove correctness of the verification decision.

## Revisit before production

Product and policy SMEs must approve materiality, missing-fact handling, and precedence for material contradiction plus abstention, off-topic-only answers, pleasantries-only answers, and mixed claim labels. Update the label guide, aggregation tests, CLI contract, and release evidence together when those decisions change.

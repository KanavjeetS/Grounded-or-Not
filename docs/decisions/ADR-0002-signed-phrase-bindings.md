# ADR 0002: Signed exact-phrase bindings

- **Status:** Accepted; first signed active-policy verdict path implemented
- **Date:** 2026-12-12

## Context

The current snapshot review accepts caller-supplied structured claim bindings. It checks that each binding names the exact current answer span, but it cannot verify that the supplied structure faithfully represents the natural-language claim. The diagnostic therefore remains provisional and the live answer verdict remains `NEEDS_REVIEW`.

Automatic verdicts require a trusted connection between answer language and policy semantics. A model score, caller-provided structure, or unsigned fixture is not that connection. The existing publication envelope already authenticates the snapshot and rule set, so the first bounded implementation can extend that signed content with human-reviewed language bindings.

## Decision

Add an optional, versioned set of **exact phrase bindings** to the policy rule-set artifact. Each binding must include:

- one complete claim phrase, matched against the complete segmented claim after NFC normalization and whitespace folding;
- a structured claim and required-facts registry, validated by the same schemas and rule-reference checks used by structured diagnostics;
- a two-person review record whose reviewers are among the signers of the enclosing policy publication.

Because the rule set is part of the canonical publication bundle, publication signatures authenticate the phrase, structure, registry, and review record together. A phrase cannot be changed, added, or removed without creating a different bundle requiring new signatures. The Merkle tree contains a separate leaf for each claim binding, so callers can prove an individual binding against the signed publication root.

Initial bindings are literal and whole-claim only. Do not add regexes, wildcards, fuzzy matching, model-selected templates, implicit context, or parameter extraction in the first version. Multiple matches, no match, invalid references, incomplete context, or an unreviewed binding result in abstention.

The first live demo may return `POLICY_VIOLATION` only when all of these are true:

1. the active publication and its approval signatures verify against the configured trust keyring;
2. one reviewed exact phrase binding matches the complete answer claim;
3. the mapped rule set passes publication readiness and the diagnostic has complete governing-rule coverage;
4. a deterministic policy counterexample proves the mapped claim false under the supplied, validated context;
5. evidence cites the source clauses and the response retains the publication hash, snapshot identity, binding identity, and counterexample.

All other cases remain `NEEDS_REVIEW` or claim-level `ABSTAIN`. Binding provenance must be visible in the CLI and dashboard.

## Consequences

- The feature is intentionally narrow and will not establish broad natural-language verification quality.
- Phrase bindings become part of policy authoring, review, publication, diff, export, and replay workflows.
- The optional `claim_bindings` extension is represented in Policy IR schema 0.1, so legacy rule sets and publications remain verifiable and have no phrase bindings. A schema-version bump may be needed before parameterized or richer binding forms are introduced.
- The active-policy core now applies deterministic claim verdicts only when every source clause has a complete approved review whose reviewer IDs exactly match the publication signers; every answer claim has one exact approved signed phrase binding; every structured diagnosis is decisive and cites source evidence; and contradictions carry a solver witness. It aggregates the resulting claims into the report and recomputes the replay hash. Incomplete coverage, ambiguous/unbound phrases, abstentions, missing evidence, or a missing contradiction witness keep the report unchanged. The CLI, tenant API, dashboard, and MCP active-policy tool use this shared path. The 30-day clearance integration check covers a generated signed publication and replay. `scripts/create_synthetic_active_policy_demo.py` now prepares an ephemeral-key 14-day refund demo, and the dashboard browser suite exercises tenant sign-in, customer context, signed verdict/evidence rendering, and historical replay against a separately configured live API. This proves the synthetic integration path; it does not replace representative human-labelled evaluation or production readiness gates.
- Policy diffs identify added, removed, and changed phrase bindings. Signed active-policy diagnostics now return a snapshot-bound `impact_review` with candidate source-clause, rule, and exact phrase-binding dependencies; the diff reports changed binding IDs when that artifact is supplied. Dependency coverage remains unverified, so this candidate match does not establish semantic relevance or prove an unmatched answer is unaffected.
- Held-out human-labelled evaluation is still required before release-quality claims about coverage, false-pass rate, or production readiness.

## Alternatives considered

- **Trust caller-provided structured bindings:** rejected because an untrusted caller can choose the semantic structure independently of the words being checked.
- **Use an NLI or LLM score as the mapping:** rejected for automatic verdicts because model similarity does not establish a policy-semantic mapping or complete rule coverage.
- **Use fuzzy matching or an open-ended template language:** deferred until constrained slots, ambiguity handling, and held-out quality are specified and measured.

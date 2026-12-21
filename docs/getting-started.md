# Getting started and project tour

This page holds the walkthrough that used to open the [README](../README.md). For the measured entailment stage, see [evaluation/entailment-stage.md](evaluation/entailment-stage.md).

## Overview

Grounded or Not is a policy verification project for customer support AI. This repository contains an early CLI, local API, dashboard, draft-policy tools, and experimental model diagnostics. The live verifier routes factual claims to review; only exact standalone greetings, empathy, and procedural phrases from a small allowlist are currently marked non-checkworthy. Repository and CLI code is licensed under Apache-2.0; optional model artifacts retain their documented upstream licenses. The production roadmap and release gates are in [BUILD_PLAN.md](../BUILD_PLAN.md).

## Review the project in five minutes

1. Open the [synthetic sample report](../packages/core/grounded/sample_report.json) to see the structured output.
2. Read the [labeled refund cases](../eval/suites/refunds-canonical.yaml). They cover an invented shipping benefit, a dropped condition, and an incorrect deadline.
3. Compare the labeled expectations to the verifier's actual verdicts. The current pipeline abstains on most candidate claims and routes them to human review; factual support is limited to exact policy echoes and a narrowly scoped duration-subset rule. A failing synthetic gate is a visible limitation, not a production accuracy result.

**Try the local CLI** with Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv sync --locked
uv run --locked grounded sample
uv run --locked grounded validate packages/core/grounded/sample_report.json
uv run --locked grounded eval eval/suites/refunds-canonical.yaml --format table
uv run --locked grounded check --policy POLICY.txt --answer ANSWER.txt --delivery-decision
uv run --locked grounded check --answer ANSWER.txt --active-policy-store ./policy-store --keyring ./tenant-keyring.json
```

`grounded check --delivery-decision` emits a JSON envelope containing the report and the same provisional, fail-closed delivery action as the API. It requires JSON output and exits `0` for allow, `20` for block, and `30` for handoff. This is a local integration preview, not a tenant-configured production gateway.

To run the synthetic signed-policy walkthrough, generate an isolated publication with throwaway Ed25519 signers, then verify the bundled 30-day clearance answer:

```bash
uv run --locked python scripts/create_synthetic_active_policy_demo.py --out ./.grounded-demo
uv run --locked grounded check --answer ./.grounded-demo/answer.txt --context ./.grounded-demo/context.json --active-policy-store ./.grounded-demo/policy-store/synthetic-tenant --keyring ./.grounded-demo/keyring.json
```

The generator refuses to overwrite an existing output directory and discards private signing keys after publishing. The artifacts are synthetic and do not measure verifier quality. The report is `POLICY_VIOLATION`; the command exits `30` because delivery remains provisional and hands off while provenance is degraded. The generated directory also has the tenant-scoped store and keyring layout for the API; point `GROUNDED_POLICY_STORE_DIR` to `./.grounded-demo/policy-store` and `GROUNDED_POLICY_KEYRINGS_DIR` to `./.grounded-demo/tenant-keyrings`, then use a tenant-scoped identity for `synthetic-tenant` with `policy:read` and `verification:run`. The API integration test exercises this route. Do not treat the synthetic reviewer IDs as real people.

`grounded check --active-policy-store STORE --keyring KEYRING` resolves the currently active signed publication, verifies its signatures, and uses its clauses as verifier input. Add `--resolved-at 2026-12-10T12:00:00Z` to resolve the signed publication active at a historical UTC instant. It emits the report, decision, activation timestamp, snapshot ID, publication hash, and a candidate `impact_review`. Add `--impact-review-out reviews.json` to save that review as a one-item array for `grounded diff BEFORE AFTER --impact-reviews reviews.json`; provide both before and after rule sets to compare changed phrase bindings too. Dependency coverage remains unverified, so a candidate match is not a safety proof and no match does not establish that an answer is unaffected. When every source clause has a complete signed governing/non-governing review, every answer claim matches one exact approved phrase binding, and each structured diagnosis is decisive with policy evidence (plus a counterexample for contradictions), the core applies those mapped claim verdicts and hashes the final report for replay. Incomplete coverage stays `NEEDS_REVIEW`; delivery remains provisional and fails closed while report provenance is degraded. Tenant intent defaults and broader evaluation gates remain open.

The evaluation command can exit nonzero when a labeled case fails. Read the output to inspect the gap instead of treating the suite as a passing benchmark. Use synthetic policy and customer data when testing the local dashboard.

# CI integration examples

These starter configurations show how to run `grounded check` as a fail-closed CI gate and retain its JUnit output:

- [GitHub Actions](github-actions.yml) is a manual workflow example.
- [GitLab CI](gitlab-ci.yml) is a job example to merge into a project's `.gitlab-ci.yml`.

Both use the repository's synthetic 30-day refund answer against the fictional 14-day refund policy. The current verifier returns `NEEDS_REVIEW` for factual claims, so this fail-closed example is expected to fail and publish a JUnit report. Replace the fixture paths with the policy and answer produced by your own workflow, and retain `--fail-on review` when review or partial results must block. `--fail-on violation` and `--fail-on partial` have different semantics; both allow `NEEDS_REVIEW`.

JUnit output contains the verdict and no policy or answer text. These examples do not upload the JSON verification report, which contains the answer. Treat all policy and answer inputs as sensitive and do not add customer data to repository fixtures.

The CLI gate is an integration example, not production quality evidence. Before allowing it to automatically approve customer answers, meet the evaluator, security, replay, operations, and deployment gates in the [build plan](../../BUILD_PLAN.md).

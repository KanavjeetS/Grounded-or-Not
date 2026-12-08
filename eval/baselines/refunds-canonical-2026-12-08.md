# Refund canonical synthetic smoke baseline

- Captured: 2026-12-08
- Source commit: `0b9550c`
- Runtime: Python 3.12.16 on Windows
- Suite: `eval/suites/refunds-canonical.yaml` (14 cases)
- Command: `uv run --locked --extra dev --extra server grounded eval eval/suites/refunds-canonical.yaml --format table`

| Measure | Result |
| --- | ---: |
| Evaluated cases | 13 |
| Skipped cases | 1 (two-replica replay is not implemented) |
| Answer accuracy | 0 / 13 (0%) |
| Abstention rate | 13 / 13 (100%) |
| Automatic coverage | 0 / 13 (0%) |
| Explicit material-violation labels | 0 / 13 |
| Unsafe passes | 0 / 5 material-violation cases |
| One-sided 95% upper bound on unsafe-pass rate | 45.1% |

The local verifier returned `NEEDS_REVIEW` for all 13 evaluated cases, so none matched the synthetic expected verdict. The result establishes the current fail-safe behavior and a reproducible regression point; it does not measure real-world quality, calibration, or production safety. The five-case unsafe-pass denominator is small and the suite is synthetic, so the confidence bound is not release evidence.

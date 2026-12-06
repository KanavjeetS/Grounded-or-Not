# FactCG synthetic smoke run — 2026-12-06

This is a local engineering smoke run, not a quality, calibration, or release evaluation. Eight hand-written support/unsupported pairs were scored independently against their supplied evidence. The threshold was the upstream-style fixed 0.5 benchmark cutoff, not a calibrated operating threshold.

- Model: `yaxili96/FactCG-DeBERTa-v3-Large`, revision `0430e3509dbd28d2dff7a117c0eae25359ff3e80`, weights SHA-256 `379a343d1ca25c9dfe24ae149f76cc958ea4f09c00dae88bd49bbbf58c749d5e`.
- Input: [factcg-synthetic.yaml](../suites/factcg-synthetic.yaml), 8 synthetic examples.
- Execution: Windows, Intel Core i7-8750H, one CPU thread, Python 3.11.9, PyTorch 2.2.1+cpu, Transformers 4.46.3, NumPy 1.26.4; batch size one, FP32, 512-token limit.
- Result: 6/8 correct at 0.5; the two errors were supported examples scored below the cutoff. Warm pair inference in this one run ranged from approximately 1.26 to 1.43 seconds; the first inference took 10.10 seconds. These timings are descriptive, not a performance claim.

| Case | Expected supported | Raw support score | Predicted supported at 0.5 |
| --- | --- | ---: | --- |
| exact-support | yes | 0.4938 | no |
| changed-deadline | no | 0.0886 | no |
| changed-anchor | no | 0.1631 | no |
| clearance-exception | no | 0.0263 | no |
| fabricated-benefit | no | 0.0332 | no |
| premium-support | yes | 0.4622 | no |
| procedure-support | yes | 0.7479 | yes |
| payment-support | yes | 0.5239 | yes |

The small, manually constructed sample cannot establish accuracy, coverage, calibration, unsafe-pass rate, or production readiness. These scores do not assign claim verdicts in the application. The PRD requires independent labelled data, calibration and a separate held-out evaluation before model scores can influence decisions.

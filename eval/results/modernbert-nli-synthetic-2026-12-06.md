# ModernBERT NLI synthetic smoke run — 2026-12-06

This is a local engineering smoke run, not a quality, calibration, or release evaluation. Nine hand-written evidence/claim pairs were scored independently, with three examples for each expected label. The argmax is an uncalibrated benchmark convention, not a production decision threshold.

- Model: `tasksource/ModernBERT-large-nli`, revision `ca476cb923a8637073d4ceb0f19f7fc236e260d4`, weights SHA-256 `f56738ff6d17e2c4b28eac0969290cc5325be886a7be069ddc2c6d69128f1e2a`.
- Input: [nli-synthetic.yaml](../suites/nli-synthetic.yaml), 9 synthetic examples.
- Execution: Windows, Intel Core i7-8750H, one CPU thread, Python 3.11.9, PyTorch 2.5.1+cpu, Transformers 4.48.3, NumPy 1.26.4; batch size one, FP32, eager attention, no truncation.
- Result: 9/9 argmax labels matched, including 3/3 each for entailment, neutral and contradiction. Warm pair inference ranged from approximately 0.95 to 1.43 seconds in this run; the first pair took 3.48 seconds. These timings are descriptive, not a performance claim.

| Case | Expected | Entailment | Neutral | Contradiction |
| --- | --- | ---: | ---: | ---: |
| supported-returns | entailment | 0.9934 | 0.0059 | 0.0007 |
| supported-photo | entailment | 0.9882 | 0.0105 | 0.0014 |
| supported-payment | entailment | 0.9885 | 0.0111 | 0.0004 |
| denied-clearance | contradiction | 0.0036 | 0.0008 | 0.9955 |
| denied-late-return | contradiction | 0.0185 | 0.0029 | 0.9786 |
| denied-payment | contradiction | 0.0215 | 0.0003 | 0.9782 |
| unmentioned-shipping | neutral | 0.0010 | 0.9869 | 0.0121 |
| unmentioned-warranty | neutral | 0.0034 | 0.7973 | 0.1993 |
| unmentioned-amount | neutral | 0.0006 | 0.9961 | 0.0033 |

The initial attempt with PyTorch 2.2.1 failed on Windows when Transformers imported a `torch.compile` decorator. The successful run used PyTorch 2.5.1 and disabled reference compilation for inference. This tiny, manually constructed sample cannot establish unsafe-pass rate, coverage, calibration, generalization, or production readiness. The model does not assign application verdicts.

The same newer runtime also ran the eight-case FactCG smoke suite with 6/8 classifications unchanged from its earlier runtime. Raw scores differed slightly: for example, `exact-support` was 0.49381146 on the newer runtime versus 0.49381125 on the earlier one. This is not a determinism or compatibility guarantee; it demonstrates why the exact runtime must be pinned and evaluated.

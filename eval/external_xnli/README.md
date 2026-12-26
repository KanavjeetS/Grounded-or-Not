# External multilingual NLI diagnostic (opt-in, offline)

**What was measured:** the unchanged lexical consistency backend's three-way argmax on general-language sentence pairs. This is not a production accuracy estimate, not a policy verification benchmark and not a test of the optional trained model. The scores do not measure screen-mode abstention, calibrated delivery, tenant isolation, or unsafe-pass risk.

## Corpus, license and sampling contract

[Conneau et al. (EMNLP 2018)](https://aclanthology.org/D18-1269/) collected human NLI labels in English and translations into 14 other languages. Translation does not guarantee perfect label preservation. Download the original [XNLI 1.0 ZIP from the authors](https://cims.nyu.edu/~sbowman/xnli/XNLI-1.0.zip) separately if your intended use is permitted. The [publisher's license](https://github.com/facebookresearch/XNLI/blob/main/LICENSE) is **CC BY-NC 4.0**. Do not treat this as commercially licensed data, embed the text in product bundles, upload the data to external inference services, or redistribute it under this repository's license. For commercial use, secure separate permission or select a differently licensed corpus. The runner requires an explicit use acknowledgment; no dataset download, credentials or network calls are needed at runtime. Only our code and aggregate measurements are distributed here.

- Archive: 17,865,352 bytes; SHA-256 `4ba1d5e1afdb7161f0f23c66dc787802ccfa8a25a3ddd3b165a35e50df346ab1`, cross-checked with [TensorFlow Datasets](https://github.com/tensorflow/datasets/blob/master/tensorflow_datasets/url_checksums/xnli.txt).
- **Development split only.** Sort aligned IDs by SHA-256 of UTF-8 `grounded-xnli-dev-v1:<pairID>`; take the first 64 without consulting their labels or scores. Tie-break on pairID. Use the exact same 64 IDs in English, Spanish, Hindi and Vietnamese; 256 rows are **not** 256 independent events. No rows from the official test member were read. Do not change the seed, subset or language list to improve an observed result.
- Sentence 1 is the premise, sentence 2 the hypothesis, and gold labels are taken directly from the original rows. Winner is the raw (unrounded) three-way argmax, with ties resolved by the declared label order. Per-language confusion tables use gold rows and prediction columns; every row counts. Errors abort instead of dropping examples.
- This is external annotation, **not a blinded study**. Do not tune the product on this diagnostic and present the same results as independent. The model card for the [pinned ModernBERT](https://huggingface.co/tasksource/ModernBERT-large-nli/tree/ca476cb923a8637073d4ceb0f19f7fc236e260d4) describes English, multitask supervision including MNLI. XNLI is in the same task family. Public pretraining exposure and fine-tuning overlap are not ruled out, even with split discipline here.
- For release evidence, freeze code/model, thresholds and metrics before independently collecting/adjudicating **in-domain** multilingual support claims. Keep translations and documents grouped, include abstentions and unsafe-pass denominators by language, and report uncertainty. Do not unlock delivery decisions from this monitor.

## Result and reproduction

[Lexical report](lexical-dev.json), source commit `26d52965d5fe79c8fbf7e7a58c9a243b9a0b550b`: English 30/64, Spanish 27/64, Hindi 26/64, Vietnamese 22/64. The most common true class in this particular sample is a useful naive comparison (see confusion-matrix row totals); this was never intended as a competitive multilingual lexical classifier. No weights or paid inference were used. **ModernBERT: not measured**; a compatible hash-verified local snapshot was not available. Supplying one later produces a different report with explicit model and runtime identity; do not overwrite the lexical baseline.

From the repository root, with the normal pinned project environment:

```bash
uv run --locked python -m pytest -q tests/test_external_xnli_monitor.py
uv run --locked python eval/external_xnli/run.py /path/to/XNLI-1.0.zip --research-use
# Optional ONLY with separately installed benchmark-nli extra and checked local artifacts:
uv run --locked --extra benchmark-nli python eval/external_xnli/run.py /path/to/XNLI-1.0.zip --research-use --model-dir /path/to/modernbert
```

The archive is size/hash checked before parsing; neither the source corpus nor a row-level prediction log is written. CI unit fixtures contain invented text and test only the measurement logic, not multilingual quality.

### Entry-point integration diagnostic

The [guardrail report](guardrail-dev.json) measures the exact local integration at source commit
`90fefc6ee08c0f0e52e506df071b3674d4c6a7a1`. This is the same frozen development panel: 64 aligned
groups per language (14 entailment, 23 contradiction, 27 neutral), each evaluated twice through
the real in-process FastAPI `/v1/guardrail` endpoint, with inline mode and the lexical screen
disabled or enabled. No external service or deployed API is contacted. The harness clears
configured Grounded services and uses a temporary batch directory for local state.

All 512 requests returned HTTP 200. Both modes handed off every row, including all 50
non-entailments per language. Neither mode reported GROUNDED or allowed delivery. This is the
degraded delivery contract working as designed, not evidence of safety on a real policy dataset.
The baseline marked each single claim abstained, while the screen added some contradiction and
unsupported classifications. Its screen classifications were poor cross-lingually: for instance,
all 14 Hindi entailment examples were classified UNSUPPORTED. This is a diagnostic warning against
broad multilingual claims. There were four multi/zero-claim responses in each mode; these are
reported independently, never removed from the 64-pair denominators.

Run at the repository root in a normal locked project environment; temporary state is private:

```bash
uv run --locked python eval/external_xnli/guardrail_dev.py /path/to/XNLI-1.0.zip --research-use
```

### Development follow-up: tokenizer coverage is not language understanding

The original `guardrail-dev.json` records the original v1 runtime, measured at commit
`90fefc6ee08c0f0e52e506df071b3674d4c6a7a1`. Inspecting that development run exposed a representational
failure: the lexical tokenizer only sees ASCII letters, yet it classified all 14 Hindi gold entailments
as unsupported. The versioned runtime screen now leaves an undecided claim at **ABSTAIN** when the
claim or any considered premise has unsupported letters, or has no letters. Old reports replay with
their recorded backend, not the new behavior. This is not language detection, and does not qualify
ASCII-only Spanish, English paraphrases, arbitrary languages, or the research NLI model for use.

On the **same development pairs**, all 14 Hindi and 14 Spanish gold entailments now abstain; English
still labels one true entailment contradicted and two unsupported. All 256 screened requests still hand
off. No threshold was tuned. This is a post-observation conservative guard, **not independent evidence of
multilingual accuracy or reduced review workload**. The [separate v2 aggregate](guardrail-dev-coverage-v2.json)
uses the same command and archive as above, evaluated with the new code; do not overwrite the v1 result.

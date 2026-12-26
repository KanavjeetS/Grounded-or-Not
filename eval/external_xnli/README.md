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

[Lexical report](lexical-dev.json), source commit `26d52965d5fe79c8fbf7e7a58c9a243b9a0b550b`: English 30/64, Spanish 27/64, Hindi 26/64, Vietnamese 22/64. The most common true class in this particular sample is a useful naive comparison (see confusion-matrix row totals); this was never intended as a competitive multilingual lexical classifier. No weights or paid inference were used. No ModernBERT weights were used for that baseline. A later, separate English-only model diagnostic is recorded below; do not overwrite the lexical baseline.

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

### Genuine pinned model diagnostic (English only)

[ModernBERT English report](model-english-dev.json), measured locally against the exact frozen
64 English development pairs. The actual `ModernBertScorer` and `NliEntailmentBackend` ran on
verified `tasksource/ModernBERT-large-nli@ca476cb923a8637073d4ceb0f19f7fc236e260d4` artifacts.
The five pinned file hashes passed before inference; the model tensor file was 1,583,355,740 bytes.
No training, prompt/threshold tuning, external inference endpoints, or test split records were used.
Checkpoint provenance is public and model/test overlap is not known. The model card describes
English-oriented pretraining and multitask NLI fine-tuning including MNLI; this run is not proof of
multilingual suitability, unbiased accuracy, policy-domain performance, or production approval.

- Correct argmax predictions 56/64 (87.5%), versus lexical 30/64 (46.875%) on exactly the same
  English pair IDs. A neutral or contradiction pair predicted entailment is a pair-score error,
  not a claim of unsafe delivery: three such errors occurred out of 50 non-entailment pairs.
- Repeating the same 64 cases in the same process produced exactly identical score tuples;
  the report stores a score digest but no raw text or row-level labels/predictions.
- Linux CPU run, Xeon 8573C, Python 3.12.16, torch 2.15.0+cpu, transformers 5.27.1,
  numpy 1.26.4, one CPU thread, local-only deterministic eager inference with no truncation.
  Load including hash checks 11.14 seconds, first pair 0.82 seconds, median subsequent pair
  0.395 seconds, max 0.795 seconds, peak process RSS 1,821,440 KiB. This is descriptive single-run
  timing, not an SLA.
- Model implementation is unchanged from source commit 90fefc6e:
  `packages/core/grounded/modernbert.py` SHA-256
  `26e563346fc6c1df2e6424c98ca4f073e94e2361c99cd52d42c0c59b79fb2731`.
- The standard Linux PyPI torch pin pulls unnecessary CUDA packages. A **separate** CPU-only
  environment was used, not a change to the repository lock: offline-export the locked
  benchmark-nli requirements, preserving hashes, remove only torch, triton, cuda-* and nvidia-*
  requirement blocks (including attached hash continuation lines), and append
  the [official CPU wheel](https://download-r2.pytorch.org/whl/cpu/torch-2.15.0%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl)
  with SHA-256 `0955c7e3446326293f48af18fad67872fa31dee5a36a87690eb9e5be8b465be3`.
  Install only explicit entries with hash checks and no implicit dependency resolution;
  `uv pip check` verified all 54 packages compatible. No CUDA packages installed.
  The tested build is CPU-only; it is not identical to the original PyPI GPU wheel.

For example, create a separate path outside the repository for the cache, requirements and venv
(on Linux x86-64/CPython 3.12):

```bash
# From repo root; use a new empty path on a disk with sufficient capacity.
BASE=/path/to/isolated-nli
mkdir -p "$BASE"
export UV_CACHE_DIR="$BASE/cache"
uv export --locked --extra benchmark-nli --no-dev --no-emit-project --format requirements-txt > "$BASE/export.txt"
python - "$BASE" <<'PY'
import re, sys
from pathlib import Path
base = Path(sys.argv[1])
blocks = re.split(r'\n(?=[a-z][a-z0-9-]*==)', (base/'export.txt').read_text())
requirements = [b for b in blocks if not b.startswith(('torch==','triton==','cuda-','nvidia-'))]
requirements.append('torch @ https://download-r2.pytorch.org/whl/cpu/torch-2.15.0%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl#sha256=0955c7e3446326293f48af18fad67872fa31dee5a36a87690eb9e5be8b465be3')
(base/'cpu-requirements.txt').write_text('\n'.join(requirements)+'\n')
PY
uv venv --python 3.12 "$BASE/venv"
uv pip install --python "$BASE/venv/bin/python" --no-deps --require-hashes -r "$BASE/cpu-requirements.txt"
uv pip check --python "$BASE/venv/bin/python"
# Obtain the five immutable model files separately, from the official revision and verify every SHA.
# The scorer validates all hashes again before loading; this command never downloads weights.
env PYTHONPATH=packages/core HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false \
  timeout 160s "$BASE/venv/bin/python" eval/external_xnli/model_english_dev.py /path/to/XNLI-1.0.zip /path/to/modernbert --research-use
```

The recorded run used a supervising process that additionally stopped inference if process RSS
exceeded 4 GiB or host available memory dropped below 1 GiB. Release gate still requires genuinely
independent blind, human-adjudicated in-domain multilingual evaluation and a safe deployment
decision. This English argmax diagnostic does not change the lexical screen routing or any
production thresholds.

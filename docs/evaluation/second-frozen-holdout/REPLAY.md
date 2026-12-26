# Second independent English API-support policy triage packet

Frozen 2026-12-26 19:32:23 UTC as SHA-256 `020eb6a710220f11e6ce6203d264c4458e901a0e1af6e4924a6a821ebbcbae00` and sent to the coordinator before any measurements. Neither case text nor gold labels were disclosed to the implementation agent before execution. No tuning, retraining or policy changes were performed using these cases. Claims and policy summaries were independently evaluator-authored, with URLs and subsection locators/label rationales in packet.json. The four agency sources (NASA Open APIs access/rate limits, NOAA CDO v2, USGS FDSN earthquake catalog, NWS API) are entirely different content from the first packet's public visitor/access policies; English only, technical-support genre. Dates are snapshot context only; this is not current operational guidance. No proprietary or actual support/hiring data, external human labeling or statistical population claims. The 36 examples (12 support paraphrases, 12 contradictions, 12 facts absent in supplied evidence) share 12 fact families, so independence assumptions are inappropriate.

The fixed integrated candidate commit `955c782456f446e10134056c1349b37576e70eee`, tree `b28f4de139a1a1484f81a918d22c26630065ccc2`, was provided by implementation *after* packet freeze. Three modes invoke the exact same installed CLI via Typer CliRunner: default, explicit lexical screen, explicit local model screen. No live service or external model-provider request; all offline flags enabled. Local model worker uses the already verified pinned tasksource/ModernBERT-large-nli revision `ca476cb923a8637073d4ceb0f19f7fc236e260d4`, stage version and thresholds attested in raw reports. The optional route is screen-only: no authority to allow a factual claim. Model startup/inference overhead was not controlled or benchmarked; no latency/throughput claims. The evaluation does not constitute proof of security or autonomous safety; delivery handoff data are reported independently of semantic claim hits.

Replay: verify SHA256SUMS then copy immutable files to a clean directory, without existing .jsonl outputs. Check out exact commit and install into a separate target using locked dependencies. Use offline pinned model artifacts already verified for the documented route; do not download model from this script. Set environment:
```sh
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_DATASETS_OFFLINE=1
export PYTHONDONTWRITEBYTECODE=1 TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
export PYTHONPATH=/absolute/path/final-installed
export GROUNDED_NLI_SCREEN_PYTHON=/absolute/path/isolated/venv/bin/python
export GROUNDED_NLI_SCREEN_MODELS=/absolute/path/verified-model
export GROUNDED_NLI_SCREEN_LOCK=/absolute/path/isolated-evaluator.lock
REV=955c782456f446e10134056c1349b37576e70eee
python run.py default "$PYTHONPATH" "$REV"
python run.py lexical "$PYTHONPATH" "$REV" --entailment-screen
timeout 780 python run.py model "$PYTHONPATH" "$REV" --entailment-model-screen
python score.py
```
No exclusion for failures; missing/incomplete/errors counted unresolved. Compare semantic verdicts and stage attestations rather than timestamps or raw hashes on reruns. All rows are retained, including false positives. Repeated tests on this packet after exposure or model/rule changes are regression/development evidence and must never be represented as a fresh holdout.

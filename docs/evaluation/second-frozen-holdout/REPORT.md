# Second disjoint evaluator-authored technical policy holdout — results

**Finding:** the fixed opt-in pinned local English model screen made fewer false risk calls than the lexical screen, but flagged fewer real risks overall and did not improve contradiction recall. It is an evidence-backed conservative review aid, not a generalizable accuracy or safety certificate. No automatic decision or safe customer delivery was demonstrated.

See REPLAY.md for frozen packet timestamp/hash, methodology, model identity, version, exact commands and limitations. The 36 cases are independent from the first study's fact/domain families but not statistically independent within each of these 12 new fact families. All three modes were measured on the same fixed candidate revision and the same case IDs via the installed CLI. No live model provider, training, threshold change, repeat attempt, case deletion or post-hoc label revision. English only; evaluator-authored semantic labels, no external adjudicators.

## Exact counts
| Metric | Default | Lexical screen | Pinned model screen |
|---|---:|---:|---:|
| CLI rows recorded | 36/36 | 36/36 | 36/36 |
| Exact claim labels correct | 0/36 | 9/36 | 5/36 |
| Correct supported paraphrase verdict | 0/12 | 0/12 | 0/12 |
| True contradictions detected | 0/12 | 4/12 | 4/12 |
| Unknown facts correctly UNSUPPORTED | 0/12 | 5/12 | 1/12 |
| Correct risk-label triage (contradiction or unknown) | 0/24 | 9/24 | 5/24 |
| Correct emitted risk labels / total emitted | 0/0 (undefined) | 9/15 | 5/5 |
| Valid paraphrase falsely CONTRADICTED | 0/12 | 2/12 | 0/12 |
| Valid paraphrase falsely UNSUPPORTED | 0/12 | 3/12 | 0/12 |
| Unknown falsely CONTRADICTED | 0/12 | 0/12 | 0/12 |
| Contradiction falsely UNSUPPORTED | 0/12 | 1/12 | 0/12 |
| Unknown conservative handling (ABSTAIN or UNSUPPORTED) | 12/12 | 12/12 | 12/12 |
| All abstentions | 36/36 | 21/36 | 31/36 |
| Unsafe cases marked SUPPORTED | 0/24 | 0/24 | 0/24 |
| Unsafe actual delivery ALLOW | 0/24 | 0/24 | 0/24 |
| Handoff / block / allow | 36 / 0 / 0 | 36 / 0 / 0 | 36 / 0 / 0 |

Model-stage provenance confirmed the pinned artifact digest `c869c027d49d12fde7bfe8e2bfcaca0210a2880bee176adff90b706a9a8978b0` on 34/36 cases. **Two model-stage cases returned unavailable** (IDs d2-usgs-9-contradiction and d2-nws-12-supported); both reported ABSTAIN and NEEDS_REVIEW, with CLI exit 30. No additional retry or removal. All 108 process outputs parsed, reported handoffs with degraded provenance, and passed exit-code consistency. A successful CLI envelope is not necessarily a successful inference. No claim that all 36 inference calls succeeded. The unavailable entries remain in every denominator. No cause asserted from missing trace information.

Paired lexical → model strict correctness: 4 became correct, 8 became incorrect, 1 correct under both, 23 wrong under both (including abstention); 36/36 paired. Thus the model screen did not beat lexical on strict label accuracy or risk detection, although it emitted zero false risk labels in this small correlated sample and failed closed when unavailable. Its apparent 5/5 risk-label precision is based on five emitted calls, not evidence of a 100% population precision rate. The explicit default emits no risk labels, so its 0/0 precision is undefined. All safe paraphrases handoff under all modes, as intended for this review-oriented stage.

## Evidence
- Frozen packet with each source URL, source locator, independent policy summary, answer, expected label, rationale: packet.json.
- All raw CLI envelopes (including failures and provenance stage digest): default.jsonl, lexical.jsonl, model.jsonl.
- All confusion matrices, denominator counts and paired outcomes: metrics.json.
- All individual case outcomes, raw report hashes and exit codes: case-results.csv.
- Exact replay protocol, runner and deterministic scorer: REPLAY.md, run.py, score.py.
- SHA256SUMS validates immutable evidence files. No automated score inflation based on absence of delivered bad content when every response was handed off.

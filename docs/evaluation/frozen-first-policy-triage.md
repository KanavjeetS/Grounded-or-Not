# Frozen first policy triage evaluation (2026-12-26)

A separate evaluator authored 72 English/Spanish policy questions from nine facts in public US federal agency documentation: [NARA researcher cards](https://www.archives.gov/research/start/researcher-card), [NPS Senior Pass](https://www.nps.gov/planyourvisit/senior-pass-changes.htm), and [Library of Congress reader registration](https://wwws.loc.gov/rr/readerregistration.html). The packet was frozen on 2026-12-26T19:26:52Z (SHA-256 `6a31227b178913d5450cab42d6f32bcbff058c3aa720ed53dc0c115e454c6549`) before execution, without presenting the cases to the implementer. The 72 cases comprise 18 exact echo controls, 18 supported paraphrases, 18 contradictions, and 18 claims not answered by the supplied evidence; languages are equally represented, with evaluator-authored translations. There was no independent human adjudication, real-world support traffic, or live NLI inference. The correlated questions are not statistically independent population samples. All 216 runner results were retained.

Offline installed CLI runs pinned the baseline `26d52965d5fe79c8fbf7e7a58c9a243b9a0b550b` and candidate `90fefc6ee08c0f0e52e506df071b3674d4c6a7a1`. The two default runs matched. The opt-in local lexical screen yielded more direct contradiction detections but false alarms, including on valid paraphrases.

| Measure | Default (both revisions) | Candidate screen |
|---|---:|---:|
| Exact claim-label hits | 17/72 | 30/72 |
| Supported exact echoes | 17/18 | 17/18 |
| Supported paraphrases correctly labeled | 0/18 | 0/18 |
| True contradictions identified | 0/18 | 11/18 |
| Unsupported claims correctly identified as such | 0/18 | 2/18 |
| Valid paraphrases falsely contradicted | 0/18 | 4/18 |
| Insufficient claims falsely contradicted | 0/18 | 5/18 |
| Claim abstentions | 55/72 | 33/72 |
| Unsupported/contradicted cases reported SUPPORTED | 0/36 | 0/36 |
| Handoffs (provisional, degraded provenance) | 72/72 | 72/72 |
| Delivered safe positives | 0/36 | 0/36 |

No automated delivery was exercised successfully; zero unsafe deliveries must not be construed as meaningful automated safety or as validation of autonomous operation. Only 11/20 screen contradiction calls were correct. This experiment supports an opt-in review aid, not automatic block decisions. It does not establish Spanish production capability. Missing/unknown policy facts may appropriately defer to review; strict accuracy reports abstentions transparently as misses. Any model or rule changed in response to this packet must measure improvements on a wholly new holdout and report reruns of this packet as regression/development results only.

Immutable original local replay archive SHA-256 `c44b4f277d1e24432f7149124d85c1ba7e10ead7bfc95afe058b12cddf9cda01`; original includes packet, complete raw CLI JSONL traces, executable replay harness and scoring/case CSV with hash manifest. This aggregate retains no copied source passages.

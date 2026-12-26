"""Local pinned ModernBERT diagnostic on the frozen English XNLI dev pairs only."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import resource
import statistics
import time

from run import ARCHIVE_SHA256, LABELS, MEMBER, SEED, load_panel


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("model_dir", type=Path)
    p.add_argument("--research-use", action="store_true", required=True)
    args = p.parse_args()
    from grounded.entailment import NliEntailmentBackend
    from grounded.modernbert import ARTIFACT_HASHES, MODEL_ID, REVISION, ModernBertScorer

    panel = load_panel(args.archive)
    start = time.monotonic()
    scorer = ModernBertScorer(args.model_dir)
    load_s = time.monotonic() - start
    backend = NliEntailmentBackend(scorer, f"{MODEL_ID}@{REVISION}")
    matrix = {label: dict.fromkeys(LABELS, 0) for label in LABELS}
    times = []
    scores_first = []

    def evaluate():
        all_scores = []
        for _, group in panel:
            premise, hypothesis, gold = group["en"]
            start = time.monotonic()
            s = backend.score(premise, hypothesis)
            elapsed = time.monotonic() - start
            scores = tuple(getattr(s, label) for label in LABELS)
            if not scores_first:
                # The first pass measures latency and confusion, the second only repeatability.
                times.append(elapsed)
                pred = max(LABELS, key=lambda label: getattr(s, label))
                matrix[gold][pred] += 1
            all_scores.append(scores)
        return all_scores

    scores_first.extend(evaluate())
    repeated = evaluate()
    print(json.dumps({
        "protocol": SEED + "-english-nli-v1", "archive_sha256": ARCHIVE_SHA256,
        "member": MEMBER, "model": MODEL_ID, "revision": REVISION, "artifact_sha256": ARTIFACT_HASHES,
        "panel_id_sha256": sha256("\n".join(i for i, _ in panel).encode()).hexdigest(),
        "pairs": len(panel), "language": "en", "scope": "uncalibrated pair argmax, overlap unknown, not production verdict",
        "runtime": scorer.runtime,
        "load_seconds_including_hash_check": load_s,
        "first_pair_seconds": times[0],
        "warm_pair_seconds_median": statistics.median(times[1:]),
        "warm_pair_seconds_max": max(times[1:]),
        "score_repeat_exact_match": repeated == scores_first,
        "score_digest": sha256(json.dumps(scores_first, separators=(",", ":")).encode()).hexdigest(),
        "peak_process_rss_kib_linux": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "confusion_gold_by_predicted": matrix,
        "accuracy": sum(matrix[label][label] for label in LABELS) / len(panel),
    }, indent=2))


if __name__ == "__main__":
    main()

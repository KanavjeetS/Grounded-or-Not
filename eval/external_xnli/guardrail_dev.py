"""Run the real in-process API on the already-frozen XNLI development panel."""

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import json
import os
import platform
from tempfile import TemporaryDirectory

from run import ARCHIVE_SHA256, LANGUAGES, MEMBER, LABELS, SEED, load_panel


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("--research-use", action="store_true", required=True)
    args = p.parse_args()
    # Isolate services and disable external/configured tenant stores before importing.
    for key in list(os.environ):
        if key.startswith("GROUNDED_"):
            del os.environ[key]
    from fastapi.testclient import TestClient
    from grounded.api import app
    panel = load_panel(args.archive)
    result = {
        "protocol": SEED + "-guardrail-dev-v1", "archive_sha256": ARCHIVE_SHA256,
        "member": MEMBER, "panel_id_sha256": sha256("\n".join(i for i, _ in panel).encode()).hexdigest(),
        "aligned_pair_groups": len(panel), "python": platform.python_version(),
        "scope": "out-of-domain translated pair diagnostic of in-process lexical screen; not model or production validation",
    }
    with TemporaryDirectory() as tmp:
        os.environ["GROUNDED_BATCH_STORE_DIR"] = str(Path(tmp) / "batch")
        os.environ["GROUNDED_BATCH_WORKER_MODE"] = "external"
        with TestClient(app) as client:
            for mode in (False, True):
                by_language = {}
                for lang in LANGUAGES:
                    gold_to_claim = {gold: Counter() for gold in LABELS}
                    gold_to_answer = {gold: Counter() for gold in LABELS}
                    gold_to_actions = {gold: Counter() for gold in LABELS}
                    errors = Counter()
                    multi_or_zero = 0
                    for _, group in panel:
                        evidence, claim, gold = group[lang]
                        r = client.post("/v1/guardrail", json={
                            "policy_set": evidence, "answer": claim, "mode": "inline",
                            "entailment_screen": mode,
                        })
                        if r.status_code != 200:
                            errors[str(r.status_code)] += 1
                            gold_to_claim[gold]["HTTP_ERROR"] += 1
                            gold_to_answer[gold]["HTTP_ERROR"] += 1
                            gold_to_actions[gold]["HTTP_ERROR"] += 1
                            continue
                        data = r.json()
                        claims = data["report"]["claims"]
                        if len(claims) != 1:
                            multi_or_zero += 1
                            prediction = "MULTI_OR_ZERO_CLAIMS"
                        else:
                            prediction = claims[0]["verdict"]
                        gold_to_claim[gold][prediction] += 1
                        gold_to_answer[gold][data["report"]["answer_verdict"]] += 1
                        gold_to_actions[gold][data["delivery"]["action"]] += 1
                    by_language[lang] = {
                        "pairs": len(panel), "claim_level_by_gold": gold_to_claim,
                        "answer_verdict_by_gold": gold_to_answer, "delivery_by_gold": gold_to_actions,
                        "non_entailment_pairs": sum(sum(gold_to_actions[g].values()) for g in ("neutral", "contradiction")),
                        "non_entailment_pairs_allowed": sum(gold_to_actions[g]["allow"] for g in ("neutral", "contradiction")),
                        "non_entailment_pairs_grounded": sum(gold_to_answer[g]["GROUNDED"] for g in ("neutral", "contradiction")),
                        "multi_or_zero_claims": multi_or_zero, "http_errors": errors,
                    }
                result["screen" if mode else "baseline"] = by_language
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

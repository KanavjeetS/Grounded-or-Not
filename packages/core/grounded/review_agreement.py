"""Compare two independent sets of categorical claim labels for adjudication."""

from collections import Counter
import re
from typing import Any

from grounded.evaluation import CLAIM_VERDICTS


def _read_labels(data: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    if not isinstance(data, dict) or set(data) != {"schema_version", "dataset_id", "reviewer_id", "labels"}:
        raise ValueError("A label set must contain schema_version, dataset_id, reviewer_id and labels.")
    if data["schema_version"] != "1.0":
        raise ValueError("Unsupported label-set schema version.")
    if not isinstance(data["dataset_id"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", data["dataset_id"]):
        raise ValueError("Dataset ID must be a lowercase sha256 digest with the sha256: prefix.")
    if not isinstance(data["reviewer_id"], str) or not data["reviewer_id"].strip() or len(data["reviewer_id"]) > 100:
        raise ValueError("Reviewer ID must be a nonempty string of at most 100 characters.")
    if not isinstance(data["labels"], list) or not 1 <= len(data["labels"]) <= 100000:
        raise ValueError("Labels must be a nonempty array of at most 100000 entries.")
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    for item in data["labels"]:
        if not isinstance(item, dict) or set(item) != {"case_id", "claim_id", "claim_sha256", "label"}:
            raise ValueError("Each label must contain case_id, claim_id, claim_sha256 and label.")
        for field in ("case_id", "claim_id"):
            if not isinstance(item[field], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", item[field]):
                raise ValueError(f"Invalid {field} in label set.")
        if not isinstance(item["claim_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["claim_sha256"]):
            raise ValueError("Claim SHA-256 must be a lowercase hexadecimal digest.")
        if not isinstance(item["label"], str) or item["label"] not in CLAIM_VERDICTS:
            raise ValueError("A claim label is not recognized.")
        identity = (item["case_id"], item["claim_id"])
        if identity in indexed:
            raise ValueError("A claim can occur only once per reviewer.")
        indexed[identity] = item
    return indexed


def compare_reviews(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Return nominal Cohen's kappa, disagreement, and coverage for two label sets.

    The dataset and claim hashes bind labels to the same proposed items, but do
    not prove identity, blinding, independent review, or label correctness.
    """
    a, b = _read_labels(left), _read_labels(right)
    if left["dataset_id"] != right["dataset_id"]:
        raise ValueError("Reviewers must label the same dataset digest.")
    if left["reviewer_id"].strip() == right["reviewer_id"].strip():
        raise ValueError("Reviewer IDs must be distinct.")
    keys_a, keys_b = set(a), set(b)
    shared = sorted(keys_a & keys_b)
    for key in shared:
        if a[key]["claim_sha256"] != b[key]["claim_sha256"]:
            raise ValueError(f"Claim digest differs for {key[0]}/{key[1]}.")
    confusion: dict[str, dict[str, int]] = {
        label: {other: 0 for other in CLAIM_VERDICTS} for label in CLAIM_VERDICTS
    }
    for key in shared:
        confusion[a[key]["label"]][b[key]["label"]] += 1
    count = len(shared)
    observed = sum(confusion[label][label] for label in CLAIM_VERDICTS) / count if count else None
    counts_a = Counter(a[key]["label"] for key in shared)
    counts_b = Counter(b[key]["label"] for key in shared)
    expected = sum(counts_a[label] * counts_b[label] for label in CLAIM_VERDICTS) / count**2 if count else None
    if not count or expected is None or expected == 1:
        kappa = None
    else:
        assert observed is not None
        kappa = (observed - expected) / (1 - expected)

    def item_id(key: tuple[str, str]) -> dict[str, str]:
        return {"case_id": key[0], "claim_id": key[1]}
    return {"schema_version": "1.0", "dataset_id": left["dataset_id"],
            "reviewers": [left["reviewer_id"], right["reviewer_id"]], "paired_claims": count,
            "coverage_complete": keys_a == keys_b, "observed_agreement": observed, "chance_agreement": expected,
            "cohen_kappa": kappa, "confusion": confusion,
            "disagreements": [{**item_id(key), "left": a[key]["label"], "right": b[key]["label"]}
                              for key in shared if a[key]["label"] != b[key]["label"]],
            "only_left": [item_id(key) for key in sorted(keys_a - keys_b)],
            "only_right": [item_id(key) for key in sorted(keys_b - keys_a)],
            "limitations": ["Reviewer identity, blinding, independence, and correctness are not verified.",
                            "Kappa is descriptive and excludes unmatched claims."]}

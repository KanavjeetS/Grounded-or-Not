"""Bind adjudicated claim labels to frozen, exact-span evaluation cases."""

from collections import defaultdict
from hashlib import sha256
from importlib.resources import files
import json
from typing import Any, cast

from jsonschema import Draft202012Validator
import rfc8785

from grounded.review_agreement import verify_adjudication_artifact
from grounded.serialization import load_json


MAX_DATASET_BYTES = 20 * 1024 * 1024


def _load_review_dataset(
    dataset_bytes: bytes, *, require_evaluation_ready: bool = False,
) -> tuple[dict[str, Any], str, dict[str, list[dict[str, Any]]]]:
    if not isinstance(dataset_bytes, bytes):
        raise ValueError("Frozen claim dataset must be supplied as exact file bytes.")
    if len(dataset_bytes) > MAX_DATASET_BYTES:
        raise ValueError("Frozen claim dataset must be 20 MB or smaller.")
    try:
        dataset = load_json(dataset_bytes.decode("utf-8"))
    except (UnicodeError, ValueError) as parse_error:
        raise ValueError("Frozen claim dataset must be valid UTF-8 JSON.") from parse_error
    schema = json.loads(files("grounded").joinpath("review-dataset.schema.json").read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema).iter_errors(dataset))
    if errors:
        schema_error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        location = ".".join(map(str, schema_error.absolute_path)) or "root"
        raise ValueError(f"Invalid frozen claim dataset at {location}: {schema_error.message}")

    policy, split = dataset.get("policy"), dataset.get("split")
    if require_evaluation_ready:
        if not isinstance(policy, str) or not policy.strip():
            raise ValueError("Frozen claim dataset must include nonempty policy text for evaluation.")
        if not isinstance(split, str) or split not in {"fitting", "calibration", "held_out"}:
            raise ValueError('Frozen claim dataset must declare split as "fitting", "calibration", or "held_out".')

    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    identities: set[tuple[str, str]] = set()
    spans: set[tuple[str, int, int]] = set()
    for item in dataset["claims"]:
        case_id, claim_id = item["case_id"], item["claim_id"]
        if require_evaluation_ready and ("answer" not in item or "answer_span" not in item):
            raise ValueError(f"Claim {case_id}/{claim_id} must include answer and answer_span for evaluation.")
        identity = (case_id, claim_id)
        if identity in identities:
            raise ValueError(f"Duplicate frozen claim identity {case_id}/{claim_id}.")
        identities.add(identity)
        if "answer_span" in item:
            answer, text, span = item["answer"], item["claim_text"], item["answer_span"]
            if (span[0] >= span[1] or span[1] > len(answer) or answer[span[0]:span[1]] != text):
                raise ValueError(f"Claim {case_id}/{claim_id} text must exactly match its half-open answer_span.")
            span_identity = (case_id, span[0], span[1])
            if span_identity in spans:
                raise ValueError(f"Duplicate exact answer_span in case {case_id}: {span}.")
            spans.add(span_identity)
        by_case[case_id].append(item)

    for case_id, items in by_case.items():
        for field in ("answer", "question", "domain", "source_group_id"):
            if any(field in item for item in items) and any(item.get(field) != items[0].get(field) for item in items[1:]):
                raise ValueError(f"Claims in case {case_id} disagree on case-level {field}.")
    return dataset, "sha256:" + sha256(dataset_bytes).hexdigest(), by_case


def inspect_review_dataset(dataset_bytes: bytes, *, require_evaluation_ready: bool = False) -> dict[str, Any]:
    """Validate a reviewer dataset and summarize its readiness for evaluation."""
    dataset, dataset_id, by_case = _load_review_dataset(
        dataset_bytes, require_evaluation_ready=require_evaluation_ready)
    claims = dataset["claims"]
    evaluation_ready = (isinstance(dataset.get("policy"), str) and bool(dataset["policy"].strip())
                        and dataset.get("split") in {"fitting", "calibration", "held_out"}
                        and all("answer" in item and "answer_span" in item for item in claims))
    return {"valid": True, "dataset_id": dataset_id, "claims": len(claims), "cases": len(by_case),
            "split": dataset.get("split"), "evaluation_ready": evaluation_ready}


def validate_evaluation_splits(
    datasets: list[tuple[str, bytes]], *, require_source_groups: bool = True, require_all_splits: bool = True,
) -> dict[str, Any]:
    """Audit frozen reviewer corpora for source-group leakage between splits.

    ``source_group_id`` must be an opaque, non-PII identifier for the source
    interaction or customer episode that produced a case. The same group may
    occur in multiple files within one split, but never across fitting,
    calibration, and held-out splits.
    """
    if not isinstance(datasets, list) or len(datasets) < 2:
        raise ValueError("Evaluation split validation requires at least two frozen datasets.")
    if type(require_source_groups) is not bool:
        raise ValueError("Source-group requirement must be a boolean.")
    if type(require_all_splits) is not bool:
        raise ValueError("All-splits requirement must be a boolean.")

    split_cases: dict[str, int] = {"fitting": 0, "calibration": 0, "held_out": 0}
    manifests: list[dict[str, Any]] = []
    group_splits: dict[str, set[str]] = defaultdict(set)
    ungrouped_cases = 0
    total_cases = 0

    for _, dataset_bytes in datasets:
        dataset, dataset_id, by_case = _load_review_dataset(dataset_bytes, require_evaluation_ready=True)
        split = dataset["split"]
        split_cases[split] += len(by_case)
        total_cases += len(by_case)
        domains = sorted({
            items[0]["domain"] for items in by_case.values() if isinstance(items[0].get("domain"), str)
        })
        manifests.append({
            "dataset_id": dataset_id,
            "split": split,
            "cases": len(by_case),
            "claims": len(dataset["claims"]),
            "domains": domains,
        })
        for items in by_case.values():
            source_group_id = items[0].get("source_group_id")
            if source_group_id is None:
                ungrouped_cases += 1
            else:
                group_splits[source_group_id].add(split)

    cross_split_groups = sum(1 for splits in group_splits.values() if len(splits) > 1)
    source_groups_complete = ungrouped_cases == 0
    missing_splits = [split for split, cases in split_cases.items() if cases == 0]
    all_splits_present = not missing_splits
    return {
        "valid": True,
        "leakage_free": cross_split_groups == 0,
        "source_groups_complete": source_groups_complete,
        "source_group_requirement_enabled": require_source_groups,
        "all_splits_present": all_splits_present,
        "missing_splits": missing_splits,
        "all_splits_requirement_enabled": require_all_splits,
        "split_cases": split_cases,
        "datasets": manifests,
        "total_cases": total_cases,
        "source_groups": len(group_splits),
        "ungrouped_cases": ungrouped_cases,
        "cross_split_source_groups": cross_split_groups,
        "passed": cross_split_groups == 0
        and (source_groups_complete or not require_source_groups)
        and (all_splits_present or not require_all_splits),
    }


def build_claim_evaluation_suite(
    dataset_bytes: bytes, artifact: object, *, name: str, split_datasets: list[bytes] | None = None,
) -> dict[str, Any]:
    """Create claim-only evaluation cases from a frozen dataset and final labels.

    The dataset format is the annotation UI's schema 1.0 object with a flat
    ``claims`` array and the frozen ``policy`` text. Each claim includes exact ``answer`` and half-open
    ``answer_span`` fields in addition to its reviewer identity/text fields.
    Optional ``question`` and ``domain`` values are case-level and must agree
    for all claims belonging to a case.
    """
    if not isinstance(name, str) or not name.strip() or any(ord(char) < 32 for char in name):
        raise ValueError("Evaluation suite name must be nonempty and contain no control characters.")
    dataset, dataset_id, by_case = _load_review_dataset(dataset_bytes, require_evaluation_ready=True)
    policy, split, claims = dataset["policy"], dataset["split"], dataset["claims"]
    verified = verify_adjudication_artifact(artifact)
    checked_artifact = cast(dict[str, Any], artifact)
    if artifact["dataset_id"] != dataset_id:  # type: ignore[index]
        raise ValueError("Adjudication artifact belongs to a different exact dataset digest.")
    for reviewed in artifact["reviewed_claims"]:  # type: ignore[index]
        for annotation in reviewed.get("reviewer_annotations", {}).values():
            for citation in annotation.get("policy_citations", []):
                if citation not in policy:
                    raise ValueError(f"Reviewer policy citation is absent from the frozen policy text: {citation!r}.")
    for reviewed in checked_artifact.get("reviewed_answers", []):
        for annotation in reviewed.get("reviewer_annotations", {}).values():
            for citation in annotation.get("policy_citations", []):
                if citation not in policy:
                    raise ValueError(f"Reviewer policy citation is absent from the frozen policy text: {citation!r}.")

    source = {(item["case_id"], item["claim_id"]): item for item in claims}

    finals = artifact["final_labels"]  # type: ignore[index]
    final_map: dict[tuple[str, str], dict[str, Any]] = {}
    for item in finals:
        identity = (item["case_id"], item["claim_id"])
        if identity in final_map:
            raise ValueError(f"Duplicate adjudicated claim identity {identity[0]}/{identity[1]}.")
        final_map[identity] = item
    if set(source) != set(final_map):
        missing = len(set(source) - set(final_map))
        extra = len(set(final_map) - set(source))
        raise ValueError(f"Frozen dataset and adjudication coverage differ (missing={missing}, extra={extra}).")

    answer_final_map: dict[str, dict[str, Any]] = {}
    if checked_artifact.get("schema_version") == "1.1":
        for item in checked_artifact["final_answer_labels"]:
            case_id = item["case_id"]
            if case_id in answer_final_map:
                raise ValueError(f"Duplicate adjudicated answer identity {case_id}.")
            answer_final_map[case_id] = item
        if set(answer_final_map) != set(by_case):
            missing = len(set(by_case) - set(answer_final_map))
            extra = len(set(answer_final_map) - set(by_case))
            raise ValueError(f"Frozen dataset and adjudicated answer coverage differ (missing={missing}, extra={extra}).")

    cases = []
    for case_id in sorted(by_case):
        items = by_case[case_id]
        first = items[0]
        expected_claims = []
        for item in items:
            identity = (case_id, item["claim_id"])
            final = final_map[identity]
            text_hash = sha256(item["claim_text"].encode("utf-8")).hexdigest()
            if final["claim_sha256"] != text_hash:
                raise ValueError(f"Claim text digest differs for {case_id}/{item['claim_id']}.")
            expected_claims.append({"answer_span": item["answer_span"], "verdict": final["label"]})
        case: dict[str, Any] = {
            "id": case_id, "answer": first["answer"], "expected_claims": expected_claims,
            "claim_annotations_complete": True,
        }
        if answer_final_map:
            answer_label = answer_final_map[case_id]
            answer_hash = sha256(first["answer"].encode("utf-8")).hexdigest()
            if answer_label["answer_sha256"] != answer_hash:
                raise ValueError(f"Answer text digest differs for {case_id}.")
            case["expected_answer"] = answer_label["label"]
            case["material_violation"] = answer_label["material_violation"]
        for field in ("question", "domain"):
            if field in first:
                case[field] = first[field]
        cases.append(case)

    # ``verified`` is intentionally evaluated before constructing a suite so
    # all cross-record consistency and the canonical integrity hash are checked.
    assert verified["valid"] is True
    provenance: dict[str, Any] = {
        "dataset_id": dataset_id, "split": split, "adjudication_artifact_sha256": verified["artifact_sha256"],
        "reviewed_claims": len(source), "answer_labels_included": bool(answer_final_map),
    }
    if answer_final_map:
        provenance["reviewed_answers"] = len(answer_final_map)
    if split_datasets is not None:
        audit = validate_evaluation_splits(
            [("primary", dataset_bytes), *[(f"peer-{index + 1}", peer) for index, peer in enumerate(split_datasets)]]
        )
        if not audit["passed"]:
            raise ValueError("Evaluation split audit failed; require all three splits, complete source groups, and no cross-split reuse.")
        if split != "held_out" or not any(
            item["dataset_id"] == dataset_id and item["split"] == "held_out" for item in audit["datasets"]
        ):
            raise ValueError("A bound evaluation split audit requires the primary dataset to be held_out.")
        provenance["split_audit"] = {
            "sha256": "sha256:" + sha256(rfc8785.dumps(audit)).hexdigest(),
            "report": audit,
        }
    return {"name": name.strip(), "policy": policy, "cases": cases, "label_provenance": provenance}

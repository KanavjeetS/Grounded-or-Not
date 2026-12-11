"""Bind adjudicated claim labels to frozen, exact-span evaluation cases."""

from collections import defaultdict
from hashlib import sha256
from importlib.resources import files
import json
import re
from typing import Any

from jsonschema import Draft202012Validator

from grounded.review_agreement import verify_adjudication_artifact
from grounded.serialization import load_json


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
MAX_DATASET_BYTES = 20 * 1024 * 1024


def build_claim_evaluation_suite(
    dataset_bytes: bytes, artifact: object, *, name: str,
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
    policy = dataset.get("policy")
    if not isinstance(policy, str) or not policy.strip():
        raise ValueError("Frozen claim dataset must include nonempty policy text for evaluation.")
    split = dataset.get("split")
    if not isinstance(split, str) or split not in {"fitting", "calibration", "held_out"}:
        raise ValueError('Frozen claim dataset must declare split as "fitting", "calibration", or "held_out".')
    claims = dataset.get("claims")
    if not isinstance(claims, list) or not 1 <= len(claims) <= 100000:
        raise ValueError("Frozen claim dataset must contain between 1 and 100000 claims.")

    dataset_id = "sha256:" + sha256(dataset_bytes).hexdigest()
    verified = verify_adjudication_artifact(artifact)
    if artifact["dataset_id"] != dataset_id:  # type: ignore[index]
        raise ValueError("Adjudication artifact belongs to a different exact dataset digest.")
    for reviewed in artifact["reviewed_claims"]:  # type: ignore[index]
        for annotation in reviewed.get("reviewer_annotations", {}).values():
            for citation in annotation.get("policy_citations", []):
                if citation not in policy:
                    raise ValueError(f"Reviewer policy citation is absent from the frozen policy text: {citation!r}.")

    source: dict[tuple[str, str], dict[str, Any]] = {}
    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    answer_spans: set[tuple[str, int, int]] = set()
    for index, item in enumerate(claims):
        required = {"case_id", "claim_id", "claim_text", "answer", "answer_span"}
        allowed = required | {"question", "domain"}
        if not isinstance(item, dict) or not required <= set(item) or set(item) - allowed:
            raise ValueError(f"Claim {index + 1} must contain identity, text, answer, and answer_span fields.")
        case_id, claim_id = item["case_id"], item["claim_id"]
        if not isinstance(case_id, str) or not _ID.fullmatch(case_id) or not isinstance(claim_id, str) or not _ID.fullmatch(claim_id):
            raise ValueError(f"Claim {index + 1} has an invalid case_id or claim_id.")
        text, answer, span = item["claim_text"], item["answer"], item["answer_span"]
        if not isinstance(text, str) or not text.strip() or len(text) > 10000:
            raise ValueError(f"Claim {case_id}/{claim_id} must have nonempty claim_text.")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError(f"Claim {case_id}/{claim_id} must have nonempty answer text.")
        if (not isinstance(span, list) or len(span) != 2 or type(span[0]) is not int or type(span[1]) is not int
                or span[0] < 0 or span[0] >= span[1] or span[1] > len(answer) or answer[span[0]:span[1]] != text):
            raise ValueError(f"Claim {case_id}/{claim_id} text must exactly match its half-open answer_span.")
        span_identity = (case_id, span[0], span[1])
        if span_identity in answer_spans:
            raise ValueError(f"Duplicate exact answer_span in case {case_id}: {span}.")
        answer_spans.add(span_identity)
        for field in ("question", "domain"):
            if field in item and (not isinstance(item[field], str) or not item[field].strip()):
                raise ValueError(f"Claim {case_id}/{claim_id} has an invalid {field}.")
        identity = (case_id, claim_id)
        if identity in source:
            raise ValueError(f"Duplicate frozen claim identity {case_id}/{claim_id}.")
        row = dict(item)
        source[identity] = row
        by_case[case_id].append(row)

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

    cases = []
    for case_id in sorted(by_case):
        items = by_case[case_id]
        first = items[0]
        for item in items[1:]:
            for field in ("answer", "question", "domain"):
                if item.get(field) != first.get(field):
                    raise ValueError(f"Claims in case {case_id} disagree on case-level {field}.")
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
        for field in ("question", "domain"):
            if field in first:
                case[field] = first[field]
        cases.append(case)

    # ``verified`` is intentionally evaluated before constructing a suite so
    # all cross-record consistency and the canonical integrity hash are checked.
    assert verified["valid"] is True
    return {"name": name.strip(), "policy": policy, "cases": cases,
            "label_provenance": {"dataset_id": dataset_id, "split": split, "adjudication_artifact_sha256": verified["artifact_sha256"],
                                 "reviewed_claims": len(source), "answer_labels_included": False}}

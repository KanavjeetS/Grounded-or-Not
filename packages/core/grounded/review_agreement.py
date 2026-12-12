"""Compare two independent sets of categorical claim labels for adjudication."""

from collections import Counter
from hashlib import sha256
from importlib.resources import files
import json
import re
from typing import Any, cast

import rfc8785
from jsonschema import Draft202012Validator

from grounded.evaluation import ANSWER_VERDICTS, CLAIM_VERDICTS


def _read_labels(data: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    required_top = {"schema_version", "dataset_id", "reviewer_id", "labels"}
    if (not isinstance(data, dict) or not required_top <= set(data)
            or set(data) - required_top - {"answer_labels"}):
        raise ValueError("A label set must contain schema_version, dataset_id, reviewer_id and labels, with optional answer_labels.")
    if data["schema_version"] not in {"1.0", "1.1"}:
        raise ValueError("Unsupported label-set schema version.")
    if (data["schema_version"] == "1.0" and "answer_labels" in data
            or data["schema_version"] == "1.1" and "answer_labels" not in data):
        raise ValueError("Answer label sets must use schema version 1.1; claim-only sets use version 1.0.")
    if not isinstance(data["dataset_id"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", data["dataset_id"]):
        raise ValueError("Dataset ID must be a lowercase sha256 digest with the sha256: prefix.")
    if not isinstance(data["reviewer_id"], str) or not data["reviewer_id"].strip() or len(data["reviewer_id"]) > 100:
        raise ValueError("Reviewer ID must be a nonempty string of at most 100 characters.")
    if not isinstance(data["labels"], list) or not 1 <= len(data["labels"]) <= 100000:
        raise ValueError("Labels must be a nonempty array of at most 100000 entries.")
    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    for item in data["labels"]:
        required_fields = {"case_id", "claim_id", "claim_sha256", "label"}
        optional_fields = {"rationale", "policy_citations"}
        if (not isinstance(item, dict) or not required_fields <= set(item)
                or set(item) - required_fields - optional_fields):
            raise ValueError("Each label must contain case_id, claim_id, claim_sha256 and label, with optional reviewer notes.")
        for field in ("case_id", "claim_id"):
            if not isinstance(item[field], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", item[field]):
                raise ValueError(f"Invalid {field} in label set.")
        if not isinstance(item["claim_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["claim_sha256"]):
            raise ValueError("Claim SHA-256 must be a lowercase hexadecimal digest.")
        if not isinstance(item["label"], str) or item["label"] not in CLAIM_VERDICTS:
            raise ValueError("A claim label is not recognized.")
        if "rationale" in item and (not isinstance(item["rationale"], str) or not item["rationale"].strip()
                                     or len(item["rationale"]) > 2000):
            raise ValueError("Reviewer rationale must be nonempty and at most 2000 characters when supplied.")
        if "policy_citations" in item:
            citations = item["policy_citations"]
            if (not isinstance(citations, list) or len(citations) > 20 or any(
                    not isinstance(citation, str) or not citation.strip() or len(citation) > 500
                    for citation in citations) or len(citations) != len(set(citations))):
                raise ValueError("Policy citations must be unique, nonempty strings of at most 500 characters.")
        identity = (item["case_id"], item["claim_id"])
        if identity in indexed:
            raise ValueError("A claim can occur only once per reviewer.")
        indexed[identity] = item
    return indexed


def _read_answer_labels(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Validate direct answer labels carried by a version 1.1 reviewer file."""
    if "answer_labels" not in data:
        return {}
    rows = data["answer_labels"]
    if not isinstance(rows, list) or len(rows) > 100000:
        raise ValueError("Answer labels must be an array of at most 100000 entries.")
    indexed: dict[str, dict[str, Any]] = {}
    for item in rows:
        required = {"case_id", "answer_sha256", "label", "material_violation"}
        optional = {"rationale", "policy_citations"}
        if not isinstance(item, dict) or not required <= set(item) or set(item) - required - optional:
            raise ValueError("Each answer label must contain case_id, answer_sha256, label, and material_violation.")
        if not isinstance(item["case_id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", item["case_id"]):
            raise ValueError("Invalid case_id in answer label.")
        if not isinstance(item["answer_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["answer_sha256"]):
            raise ValueError("Answer SHA-256 must be a lowercase hexadecimal digest.")
        if not isinstance(item["label"], str) or item["label"] not in ANSWER_VERDICTS:
            raise ValueError("An answer label is not recognized.")
        if type(item["material_violation"]) is not bool:
            raise ValueError("Answer material_violation must be a boolean label.")
        if "rationale" in item and (not isinstance(item["rationale"], str) or not item["rationale"].strip()
                                      or len(item["rationale"]) > 2000):
            raise ValueError("Answer rationale must be nonempty and at most 2000 characters when supplied.")
        if "policy_citations" in item:
            citations = item["policy_citations"]
            if (not isinstance(citations, list) or len(citations) > 20 or any(
                    not isinstance(citation, str) or not citation.strip() or len(citation) > 500
                    for citation in citations) or len(citations) != len(set(citations))):
                raise ValueError("Answer policy citations must be unique nonempty strings of at most 500 characters.")
        if item["case_id"] in indexed:
            raise ValueError("An answer can occur only once per reviewer.")
        indexed[item["case_id"]] = item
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
    disagreements = []
    for key in shared:
        if a[key]["label"] == b[key]["label"]:
            continue
        disagreement: dict[str, Any] = {**item_id(key), "claim_sha256": a[key]["claim_sha256"],
                                        "left": a[key]["label"], "right": b[key]["label"]}
        for side, claim_label in (("left", a[key]), ("right", b[key])):
            if "rationale" in claim_label:
                disagreement[f"{side}_rationale"] = claim_label["rationale"]
            if "policy_citations" in claim_label:
                disagreement[f"{side}_policy_citations"] = claim_label["policy_citations"]
        disagreements.append(disagreement)
    result = {"schema_version": "1.0", "dataset_id": left["dataset_id"],
            "reviewers": [left["reviewer_id"], right["reviewer_id"]], "paired_claims": count,
            "coverage_complete": keys_a == keys_b, "observed_agreement": observed, "chance_agreement": expected,
            "cohen_kappa": kappa, "confusion": confusion,
            "disagreements": disagreements,
            "only_left": [item_id(key) for key in sorted(keys_a - keys_b)],
            "only_right": [item_id(key) for key in sorted(keys_b - keys_a)],
            "limitations": ["Reviewer identity, blinding, independence, and correctness are not verified.",
                            "Kappa is descriptive and excludes unmatched claims."]}
    answer_a, answer_b = _read_answer_labels(left), _read_answer_labels(right)
    answer_review_expected = left["schema_version"] == "1.1" or right["schema_version"] == "1.1"
    if answer_review_expected:
        answer_keys_a, answer_keys_b = set(answer_a), set(answer_b)
        paired_answers = sorted(answer_keys_a & answer_keys_b)
        answer_confusion = {label: {other: 0 for other in ANSWER_VERDICTS} for label in ANSWER_VERDICTS}
        material_agreements = 0
        for case_id in paired_answers:
            if answer_a[case_id]["answer_sha256"] != answer_b[case_id]["answer_sha256"]:
                raise ValueError(f"Answer digest differs for case {case_id}.")
            answer_confusion[answer_a[case_id]["label"]][answer_b[case_id]["label"]] += 1
            material_agreements += int(answer_a[case_id]["material_violation"] == answer_b[case_id]["material_violation"])
        answer_count = len(paired_answers)
        answer_observed = (sum(answer_confusion[label][label] for label in ANSWER_VERDICTS) / answer_count
                           if answer_count else None)
        answer_counts_a = Counter(answer_a[case_id]["label"] for case_id in paired_answers)
        answer_counts_b = Counter(answer_b[case_id]["label"] for case_id in paired_answers)
        answer_expected = (sum(answer_counts_a[label] * answer_counts_b[label] for label in ANSWER_VERDICTS) / answer_count**2
                           if answer_count else None)
        answer_kappa = None if not answer_count or answer_expected == 1 else (answer_observed - answer_expected) / (1 - answer_expected)  # type: ignore[operator]
        answer_disagreements = []
        for case_id in paired_answers:
            first, second = answer_a[case_id], answer_b[case_id]
            if first["label"] == second["label"] and first["material_violation"] == second["material_violation"]:
                continue
            answer_disagreement: dict[str, Any] = {"case_id": case_id, "answer_sha256": first["answer_sha256"],
                                                   "left": first["label"], "right": second["label"],
                                                   "left_material_violation": first["material_violation"],
                                                   "right_material_violation": second["material_violation"]}
            for side, source in (("left", first), ("right", second)):
                if "rationale" in source:
                    answer_disagreement[f"{side}_rationale"] = source["rationale"]
                if "policy_citations" in source:
                    answer_disagreement[f"{side}_policy_citations"] = source["policy_citations"]
            answer_disagreements.append(answer_disagreement)
        case_ids_a = {key[0] for key in a}
        case_ids_b = {key[0] for key in b}
        result.update({"paired_answers": answer_count,
                       "answer_coverage_complete": answer_keys_a == answer_keys_b == case_ids_a == case_ids_b,
                       "answer_observed_agreement": answer_observed,
                       "answer_chance_agreement": answer_expected,
                       "answer_cohen_kappa": answer_kappa,
                       "material_violation_observed_agreement": material_agreements / answer_count if answer_count else None,
                       "answer_confusion": answer_confusion,
                       "answer_disagreements": answer_disagreements,
                       "answer_only_left": sorted(answer_keys_a - answer_keys_b),
                       "answer_only_right": sorted(answer_keys_b - answer_keys_a)})
    return result


def adjudicate_reviews(
    left: dict[str, Any], right: dict[str, Any], adjudicator_id: str,
    decisions: list[dict[str, Any]], answer_decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a content-addressed final label set from two complete reviews.

    Agreements become consensus labels. Every disagreement requires a distinct
    adjudicator's explicit label and rationale. This records supplied identities;
    it does not authenticate people or prove blinding.
    """
    a, b = _read_labels(left), _read_labels(right)
    answer_a, answer_b = _read_answer_labels(left), _read_answer_labels(right)
    if left["dataset_id"] != right["dataset_id"]:
        raise ValueError("Reviewers must label the same dataset digest.")
    reviewer_ids = [left["reviewer_id"].strip(), right["reviewer_id"].strip()]
    if reviewer_ids[0] == reviewer_ids[1]:
        raise ValueError("Reviewer IDs must be distinct.")
    if set(a) != set(b):
        raise ValueError("Adjudication requires complete paired reviewer coverage.")
    for key in a:
        if a[key]["claim_sha256"] != b[key]["claim_sha256"]:
            raise ValueError(f"Claim digest differs for {key[0]}/{key[1]}.")
    has_answer_review = left["schema_version"] == "1.1" or right["schema_version"] == "1.1"
    if has_answer_review and (left["schema_version"] != "1.1" or right["schema_version"] != "1.1"):
        raise ValueError("Both reviewers must supply answer labels when either label set includes them.")
    if has_answer_review:
        expected_cases = {key[0] for key in a}
        if set(answer_a) != expected_cases or set(answer_b) != expected_cases:
            raise ValueError("Answer-level labels must cover every reviewed case exactly once.")
        for case_id in sorted(expected_cases):
            if answer_a[case_id]["answer_sha256"] != answer_b[case_id]["answer_sha256"]:
                raise ValueError(f"Answer digest differs for case {case_id}.")
    if (not isinstance(adjudicator_id, str) or not adjudicator_id.strip() or len(adjudicator_id.strip()) > 100):
        raise ValueError("Adjudicator ID must be a nonempty string of at most 100 characters.")
    adjudicator_id = adjudicator_id.strip()
    if adjudicator_id in reviewer_ids:
        raise ValueError("Adjudicator ID must be distinct from both reviewers.")
    if not isinstance(decisions, list) or len(decisions) > len(a):
        raise ValueError("Adjudication decisions must be an array no larger than the reviewed dataset.")
    disagreements = {key for key in a if a[key]["label"] != b[key]["label"]}
    indexed_decisions: dict[tuple[str, str], dict[str, Any]] = {}
    for decision in decisions:
        expected_fields = {"case_id", "claim_id", "claim_sha256", "label", "rationale"}
        if not isinstance(decision, dict) or set(decision) != expected_fields:
            raise ValueError("Each adjudication decision must contain case_id, claim_id, claim_sha256, label and rationale.")
        for field in ("case_id", "claim_id"):
            if not isinstance(decision[field], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", decision[field]):
                raise ValueError(f"Invalid {field} in adjudication decision.")
        if not isinstance(decision["claim_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", decision["claim_sha256"]):
            raise ValueError("Claim SHA-256 must be a lowercase hexadecimal digest.")
        if not isinstance(decision["label"], str) or decision["label"] not in CLAIM_VERDICTS:
            raise ValueError("An adjudicated claim label is not recognized.")
        if not isinstance(decision["rationale"], str) or not decision["rationale"].strip() or len(decision["rationale"]) > 2000:
            raise ValueError("Adjudication rationale must be nonempty and at most 2000 characters.")
        key = (decision["case_id"], decision["claim_id"])
        if key in indexed_decisions:
            raise ValueError("Each disagreement can have only one adjudication decision.")
        indexed_decisions[key] = decision
    if set(indexed_decisions) != disagreements:
        missing = len(disagreements - set(indexed_decisions))
        extra = len(set(indexed_decisions) - disagreements)
        raise ValueError(f"Adjudication decisions must cover every disagreement exactly once (missing={missing}, extra={extra}).")
    for key, decision in indexed_decisions.items():
        if decision["claim_sha256"] != a[key]["claim_sha256"]:
            raise ValueError(f"Claim digest differs for adjudication {key[0]}/{key[1]}.")

    answer_disagreements: set[str] = set()
    indexed_answer_decisions: dict[str, dict[str, Any]] = {}
    if answer_a:
        answer_disagreements = {case_id for case_id in answer_a
                                if answer_a[case_id]["label"] != answer_b[case_id]["label"]
                                or answer_a[case_id]["material_violation"] != answer_b[case_id]["material_violation"]}
        if answer_decisions is None:
            answer_decisions = []
        if not isinstance(answer_decisions, list) or len(answer_decisions) > len(answer_a):
            raise ValueError("Answer adjudication decisions must be an array no larger than the reviewed answers.")
        for decision in answer_decisions:
            expected_fields = {"case_id", "answer_sha256", "label", "material_violation", "rationale"}
            if not isinstance(decision, dict) or set(decision) != expected_fields:
                raise ValueError("Each answer decision must contain case_id, answer_sha256, label, material_violation and rationale.")
            case_id = decision["case_id"]
            if not isinstance(case_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", case_id):
                raise ValueError("Invalid case_id in answer adjudication decision.")
            if not isinstance(decision["answer_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", decision["answer_sha256"]):
                raise ValueError("Answer SHA-256 must be a lowercase hexadecimal digest.")
            if not isinstance(decision["label"], str) or decision["label"] not in ANSWER_VERDICTS:
                raise ValueError("An adjudicated answer label is not recognized.")
            if type(decision["material_violation"]) is not bool:
                raise ValueError("Adjudicated material_violation must be a boolean.")
            if not isinstance(decision["rationale"], str) or not decision["rationale"].strip() or len(decision["rationale"]) > 2000:
                raise ValueError("Answer adjudication rationale must be nonempty and at most 2000 characters.")
            if case_id in indexed_answer_decisions:
                raise ValueError("Each answer disagreement can have only one adjudication decision.")
            indexed_answer_decisions[case_id] = decision
        if set(indexed_answer_decisions) != answer_disagreements:
            missing = len(answer_disagreements - set(indexed_answer_decisions))
            extra = len(set(indexed_answer_decisions) - answer_disagreements)
            raise ValueError(f"Answer adjudication decisions must cover every disagreement exactly once (missing={missing}, extra={extra}).")
        for case_id, decision in indexed_answer_decisions.items():
            if decision["answer_sha256"] != answer_a[case_id]["answer_sha256"]:
                raise ValueError(f"Answer digest differs for adjudication {case_id}.")
    elif answer_decisions:
        raise ValueError("Answer adjudication decisions require answer labels from both reviewers.")

    adjudications = []
    final_labels = []
    for key in sorted(a):
        first, second = a[key], b[key]
        adjudication_decision = indexed_decisions.get(key)
        label = adjudication_decision["label"] if adjudication_decision else first["label"]
        final_labels.append({"case_id": key[0], "claim_id": key[1], "claim_sha256": first["claim_sha256"], "label": label})
        if adjudication_decision:
            adjudications.append({"case_id": key[0], "claim_id": key[1], "claim_sha256": first["claim_sha256"],
                                  "reviewer_labels": [first["label"], second["label"]],
                                  "adjudicated_label": label, "rationale": adjudication_decision["rationale"]})
    has_reviewer_notes = any("rationale" in item or "policy_citations" in item for item in [*a.values(), *b.values()])
    reviewed_claims = []
    for key in sorted(a):
        reviewed: dict[str, Any] = {"case_id": key[0], "claim_id": key[1], "claim_sha256": a[key]["claim_sha256"],
                                    "reviewer_labels": {reviewer_ids[0]: a[key]["label"], reviewer_ids[1]: b[key]["label"]},
                                    "final_label": indexed_decisions[key]["label"] if key in indexed_decisions else a[key]["label"],
                                    "resolution": "adjudicated" if key in indexed_decisions else "reviewer_consensus"}
        if has_reviewer_notes:
            reviewed["reviewer_annotations"] = {
                reviewer_id: {field: item[field] for field in ("rationale", "policy_citations") if field in item}
                for reviewer_id, item in ((reviewer_ids[0], a[key]), (reviewer_ids[1], b[key]))
            }
        reviewed_claims.append(reviewed)

    artifact: dict[str, Any] = {
        "schema_version": "1.1" if has_answer_review else "1.0", "dataset_id": left["dataset_id"], "reviewer_ids": reviewer_ids,
        "adjudicator_id": adjudicator_id, "coverage_complete": True, "reviewed_claims": reviewed_claims,
        "final_labels": final_labels, "adjudications": adjudications,
        "limitations": ["Reviewer and adjudicator identities, blinding, independence, and rationale quality are not verified."],
    }
    if has_answer_review:
        reviewed_answers = []
        final_answer_labels = []
        answer_adjudications = []
        has_answer_notes = any("rationale" in item or "policy_citations" in item
                               for item in [*answer_a.values(), *answer_b.values()])
        for case_id in sorted(answer_a):
            first, second = answer_a[case_id], answer_b[case_id]
            answer_decision = indexed_answer_decisions.get(case_id)
            label = answer_decision["label"] if answer_decision else first["label"]
            material_violation = answer_decision["material_violation"] if answer_decision else first["material_violation"]
            reviewer_labels = {
                reviewer_ids[0]: {"label": first["label"], "material_violation": first["material_violation"]},
                reviewer_ids[1]: {"label": second["label"], "material_violation": second["material_violation"]},
            }
            reviewed_answer: dict[str, Any] = {
                "case_id": case_id, "answer_sha256": first["answer_sha256"],
                "reviewer_labels": reviewer_labels, "final_label": label,
                "final_material_violation": material_violation,
                "resolution": "adjudicated" if answer_decision else "reviewer_consensus",
            }
            if has_answer_notes:
                reviewed_answer["reviewer_annotations"] = {
                    reviewer_id: {field: source[field] for field in ("rationale", "policy_citations") if field in source}
                    for reviewer_id, source in ((reviewer_ids[0], first), (reviewer_ids[1], second))
                }
            reviewed_answers.append(reviewed_answer)
            final_answer_labels.append({"case_id": case_id, "answer_sha256": first["answer_sha256"],
                                        "label": label, "material_violation": material_violation})
            if answer_decision:
                answer_adjudications.append({
                    "case_id": case_id, "answer_sha256": first["answer_sha256"],
                    "reviewer_labels": [reviewer_labels[reviewer_ids[0]], reviewer_labels[reviewer_ids[1]]],
                    "adjudicated_label": label, "adjudicated_material_violation": material_violation,
                    "rationale": answer_decision["rationale"],
                })
        artifact.update({"reviewed_answers": reviewed_answers, "final_answer_labels": final_answer_labels,
                         "answer_adjudications": answer_adjudications})
    artifact["artifact_sha256"] = "sha256:" + sha256(rfc8785.dumps(artifact)).hexdigest()
    return artifact


def verify_adjudication_artifact(artifact: object) -> dict[str, Any]:
    """Check the content hash on an exported adjudication artifact.

    This is an unkeyed integrity check; it does not establish who created or
    endorsed the artifact.
    """
    schema = cast(dict[str, Any], json.loads(
        files("grounded").joinpath("review-adjudication.schema.json").read_text(encoding="utf-8")))
    errors = list(Draft202012Validator(schema).iter_errors(artifact))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid adjudication artifact at {location}: {error.message}")
    checked = cast(dict[str, Any], artifact)
    reviewers = checked["reviewer_ids"]
    if checked["adjudicator_id"] in reviewers:
        raise ValueError("Adjudication artifact identity fields are inconsistent: adjudicator is a reviewer.")
    reviewed: dict[tuple[str, str], dict[str, Any]] = {}
    for item in checked["reviewed_claims"]:
        key = (item["case_id"], item["claim_id"])
        if key in reviewed:
            raise ValueError(f"Adjudication artifact contains duplicate reviewed claim {key[0]}/{key[1]}.")
        if set(item["reviewer_labels"]) != set(reviewers):
            raise ValueError(f"Adjudication artifact reviewer labels do not match reviewer IDs for {key[0]}/{key[1]}.")
        if "reviewer_annotations" in item and set(item["reviewer_annotations"]) != set(reviewers):
            raise ValueError(f"Adjudication artifact reviewer annotations do not match reviewer IDs for {key[0]}/{key[1]}.")
        reviewed[key] = item
    finals: dict[tuple[str, str], dict[str, Any]] = {}
    for item in checked["final_labels"]:
        key = (item["case_id"], item["claim_id"])
        if key in finals:
            raise ValueError(f"Adjudication artifact contains duplicate final label {key[0]}/{key[1]}.")
        finals[key] = item
    decisions: dict[tuple[str, str], dict[str, Any]] = {}
    for item in checked["adjudications"]:
        key = (item["case_id"], item["claim_id"])
        if key in decisions:
            raise ValueError(f"Adjudication artifact contains duplicate decision {key[0]}/{key[1]}.")
        decisions[key] = item
    if set(reviewed) != set(finals):
        raise ValueError("Adjudication artifact reviewed claims and final labels have different coverage.")
    expected_decisions: set[tuple[str, str]] = set()
    for key, item in reviewed.items():
        final = finals[key]
        labels = [item["reviewer_labels"][reviewers[0]], item["reviewer_labels"][reviewers[1]]]
        conflict = labels[0] != labels[1]
        if item["claim_sha256"] != final["claim_sha256"] or item["final_label"] != final["label"]:
            raise ValueError(f"Adjudication artifact final label disagrees with review record for {key[0]}/{key[1]}.")
        if conflict != (item["resolution"] == "adjudicated"):
            raise ValueError(f"Adjudication artifact resolution disagrees with reviewer labels for {key[0]}/{key[1]}.")
        if not conflict and final["label"] != labels[0]:
            raise ValueError(f"Adjudication artifact consensus label disagrees with reviewer labels for {key[0]}/{key[1]}.")
        if conflict:
            expected_decisions.add(key)
            decision = decisions.get(key)
            if (decision is None or decision["claim_sha256"] != item["claim_sha256"]
                    or decision["reviewer_labels"] != labels or decision["adjudicated_label"] != final["label"]):
                raise ValueError(f"Adjudication artifact decision disagrees with review record for {key[0]}/{key[1]}.")
    if set(decisions) != expected_decisions:
        raise ValueError("Adjudication artifact decisions do not exactly cover the reviewer disagreements.")
    reviewed_answers: dict[str, dict[str, Any]] = {}
    final_answers: dict[str, dict[str, Any]] = {}
    answer_decisions: dict[str, dict[str, Any]] = {}
    if checked["schema_version"] == "1.1":
        for item in checked["reviewed_answers"]:
            case_id = item["case_id"]
            if case_id in reviewed_answers:
                raise ValueError(f"Adjudication artifact contains duplicate reviewed answer {case_id}.")
            if set(item["reviewer_labels"]) != set(reviewers):
                raise ValueError(f"Adjudication artifact reviewer labels do not match reviewer IDs for answer {case_id}.")
            if "reviewer_annotations" in item and set(item["reviewer_annotations"]) != set(reviewers):
                raise ValueError(f"Adjudication artifact reviewer annotations do not match reviewer IDs for answer {case_id}.")
            reviewed_answers[case_id] = item
        for item in checked["final_answer_labels"]:
            case_id = item["case_id"]
            if case_id in final_answers:
                raise ValueError(f"Adjudication artifact contains duplicate final answer label {case_id}.")
            final_answers[case_id] = item
        for item in checked["answer_adjudications"]:
            case_id = item["case_id"]
            if case_id in answer_decisions:
                raise ValueError(f"Adjudication artifact contains duplicate answer decision {case_id}.")
            answer_decisions[case_id] = item
        if set(reviewed_answers) != set(final_answers):
            raise ValueError("Adjudication artifact reviewed answers and final labels have different coverage.")
        expected_answer_decisions: set[str] = set()
        for case_id, item in reviewed_answers.items():
            final = final_answers[case_id]
            first = item["reviewer_labels"][reviewers[0]]
            second = item["reviewer_labels"][reviewers[1]]
            conflict = first != second
            if (item["answer_sha256"] != final["answer_sha256"] or item["final_label"] != final["label"]
                    or item["final_material_violation"] != final["material_violation"]):
                raise ValueError(f"Adjudication artifact final answer label disagrees with review record for {case_id}.")
            if conflict != (item["resolution"] == "adjudicated"):
                raise ValueError(f"Adjudication artifact answer resolution disagrees with reviewer labels for {case_id}.")
            if not conflict and (final["label"] != first["label"]
                                 or final["material_violation"] != first["material_violation"]):
                raise ValueError(f"Adjudication artifact answer consensus disagrees with reviewer labels for {case_id}.")
            if conflict:
                expected_answer_decisions.add(case_id)
                decision = answer_decisions.get(case_id)
                expected_reviewer_labels = [first, second]
                if (decision is None or decision["answer_sha256"] != item["answer_sha256"]
                        or decision["reviewer_labels"] != expected_reviewer_labels
                        or decision["adjudicated_label"] != final["label"]
                        or decision["adjudicated_material_violation"] != final["material_violation"]):
                    raise ValueError(f"Adjudication artifact answer decision disagrees with review record for {case_id}.")
        if set(answer_decisions) != expected_answer_decisions:
            raise ValueError("Answer adjudication decisions do not exactly cover reviewer disagreements.")
    claimed_hash = checked["artifact_sha256"]
    unhashed = {key: value for key, value in checked.items() if key != "artifact_sha256"}
    try:
        actual_hash = "sha256:" + sha256(rfc8785.dumps(unhashed)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Adjudication artifact cannot be represented as canonical JSON.") from error
    if actual_hash != claimed_hash:
        raise ValueError("Adjudication artifact integrity check failed.")
    result = {"schema_version": checked["schema_version"], "valid": True, "artifact_sha256": actual_hash,
              "reviewed_claims": len(checked["final_labels"]),
              "adjudicated_claims": len(checked["adjudications"]),
              "authenticity_verified": False}
    if checked["schema_version"] == "1.1":
        result["reviewed_answers"] = len(final_answers)
        result["adjudicated_answers"] = len(answer_decisions)
    return result

"""Compare source identity and document metadata in validated draft snapshots."""

from collections import defaultdict
from functools import lru_cache
from importlib.resources import files
import json
from typing import Any

from jsonschema import Draft202012Validator

from grounded.claim_binding import normalize_bound_phrase
from grounded.policy import validate_draft_snapshot, validate_rules


@lru_cache(maxsize=1)
def _impact_review_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("impact-review.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _validate_impact_review(review: dict[str, Any], index: int, before_snapshot_id: str) -> None:
    if review.get("snapshot_id") != before_snapshot_id:
        raise ValueError(f"Impact review {index} must contain candidate dependencies for the before snapshot.")
    errors = sorted(_impact_review_validator().iter_errors(review), key=lambda error: list(error.absolute_path))
    if errors:
        error = errors[0]
        location = ".".join(str(part) for part in error.absolute_path) or "root"
        raise ValueError(f"Impact review {index} is malformed at {location}: {error.message}")
    records = review["dependencies"]["claims"]
    claim_ids = [record["claim_id"] for record in records]
    if len(claim_ids) != len(set(claim_ids)):
        raise ValueError(f"Impact review {index} contains duplicate claim IDs.")


def compare_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    before_rules: dict[str, Any] | None = None,
    after_rules: dict[str, Any] | None = None,
    impact_reviews: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Match equal clause text within a document, preserving repeated occurrences.

    Changed text is represented as an addition and a removal. This does not infer
    semantic equivalence or document renames. Optional impact results only find
    intersections with captured candidate dependencies; they do not verify coverage.
    """
    validate_draft_snapshot(before)
    validate_draft_snapshot(after)
    if (before_rules is None) != (after_rules is None):
        raise ValueError("Both before and after rule sets are required for rule comparison.")
    if before_rules is not None:
        assert after_rules is not None
        for label, rules, snapshot in (("before", before_rules, before), ("after", after_rules, after)):
            errors = validate_rules(rules, snapshot)
            if errors:
                raise ValueError(f"Invalid {label} rule set: " + " ".join(errors))
    old_documents = {item["document_id"]: item for item in before["documents"]}
    new_documents = {item["document_id"]: item for item in after["documents"]}
    documents = []
    for identifier in sorted(old_documents.keys() | new_documents.keys()):
        old, new = old_documents.get(identifier), new_documents.get(identifier)
        status = ("added" if old is None else "removed" if new is None else
                  "unchanged" if old["sha256"] == new["sha256"] and
                  old.get("source_sha256") == new.get("source_sha256") and
                  old.get("metadata") == new.get("metadata") else "modified")
        document_diff = {"document": identifier, "status": status,
                          "before_sha256": old["sha256"] if old else None,
                          "after_sha256": new["sha256"] if new else None}
        if (old and "source_sha256" in old) or (new and "source_sha256" in new):
            document_diff["before_source_sha256"] = old.get("source_sha256") if old else None
            document_diff["after_source_sha256"] = new.get("source_sha256") if new else None
        if (old and "metadata" in old) or (new and "metadata" in new):
            document_diff["before_metadata"] = old.get("metadata") if old else None
            document_diff["after_metadata"] = new.get("metadata") if new else None
        documents.append(document_diff)

    def groups(snapshot: dict[str, Any]) -> dict[tuple[str, str], list[dict[str, Any]]]:
        grouped: defaultdict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for clause in snapshot["clauses"]:
            grouped[(clause["document_id"], clause["text"])].append(clause)
        for clauses in grouped.values():
            clauses.sort(key=lambda clause: (clause["chars"], clause["clause_id"]))
        return grouped

    def reference(clause: dict[str, Any]) -> dict[str, Any]:
        result = {"clause": clause["clause_id"], "document": clause["document_id"],
                  "chars": clause["chars"], "text": clause["text"]}
        if "page" in clause:
            result["page"] = clause["page"]
        if "source_path" in clause:
            result["source_path"] = clause["source_path"]
        if "source_regions" in clause:
            result["source_regions"] = clause["source_regions"]
        return result

    old_groups, new_groups = groups(before), groups(after)
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    retained: list[dict[str, Any]] = []
    for key in sorted(old_groups.keys() | new_groups.keys()):
        old, new = old_groups.get(key, []), new_groups.get(key, [])
        shared = min(len(old), len(new))
        retained.extend({"before": reference(old[index]), "after": reference(new[index])} for index in range(shared))
        removed.extend(reference(clause) for clause in old[shared:])
        added.extend(reference(clause) for clause in new[shared:])
    def sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
        return (item["document"], item["chars"], item["clause"])
    added.sort(key=sort_key)
    removed.sort(key=sort_key)
    retained.sort(key=lambda item: sort_key(item["before"]))
    result: dict[str, Any] = {"schema_version": "0.1", "before_snapshot": before["snapshot_id"], "after_snapshot": after["snapshot_id"],
            "snapshot_status": "draft", "matching": "exact_text_within_document_by_occurrence",
            "impact_computed": False, "documents": documents,
            "clauses": {"added": added, "removed": removed, "retained": retained}}
    if before_rules is not None:
        assert after_rules is not None

        def encoded(value: Any) -> str:
            return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

        def changes(
            old_items: dict[str, Any], new_items: dict[str, Any], name: str
        ) -> list[dict[str, Any]]:
            output: list[dict[str, Any]] = []
            for identifier in sorted(old_items.keys() | new_items.keys()):
                old, new = old_items.get(identifier), new_items.get(identifier)
                status = ("added" if old is None else "removed" if new is None else
                          "unchanged" if encoded(old) == encoded(new) else "modified")
                fields = [] if old is None or new is None else sorted(
                    field for field in old.keys() | new.keys()
                    if field not in old or field not in new or encoded(old[field]) != encoded(new[field]))
                output.append({name: identifier, "status": status, "changed_fields": fields, "before": old, "after": new})
            return output

        result["rules"] = changes({item["rule_id"]: item for item in before_rules["rules"]},
                                  {item["rule_id"]: item for item in after_rules["rules"]}, "rule_id")
        result["claim_bindings"] = changes(
            {item["binding_id"]: item for item in before_rules.get("claim_bindings", [])},
            {item["binding_id"]: item for item in after_rules.get("claim_bindings", [])}, "binding_id",
        )
        required_fact_changes: list[dict[str, Any]] = []
        for binding_change in result["claim_bindings"]:
            if binding_change["status"] == "unchanged":
                continue
            versions = (binding_change["before"], binding_change["after"])
            facts_by_version: list[dict[str, dict[str, Any]]] = []
            for binding in versions:
                registry = binding.get("registry", {}) if isinstance(binding, dict) else {}
                facts = registry.get("must_mention", []) if isinstance(registry, dict) else []
                facts_by_version.append({item["id"]: item for item in facts if isinstance(item, dict) and isinstance(item.get("id"), str)})
            old_facts, new_facts = facts_by_version
            for fact_id in sorted(old_facts.keys() | new_facts.keys()):
                old_fact, new_fact = old_facts.get(fact_id), new_facts.get(fact_id)
                status = ("added" if old_fact is None else "removed" if new_fact is None else
                          "unchanged" if encoded(old_fact) == encoded(new_fact) else "modified")
                if status != "unchanged":
                    required_fact_changes.append({
                        "binding_id": binding_change["binding_id"], "fact_id": fact_id, "status": status,
                        "before": old_fact, "after": new_fact,
                    })
        result["required_facts"] = required_fact_changes
        result["ontology"] = changes(before_rules["ontology"], after_rules["ontology"], "variable")
        result["rule_matching"] = "exact_rule_id_and_structural_fields"
        result["binding_matching"] = "exact_binding_id_and_structural_fields"
    if impact_reviews is not None:
        if not isinstance(impact_reviews, list) or len(impact_reviews) > 1000:
            raise ValueError("Impact reviews must be an array of at most 1000 snapshot review artifacts.")
        changed_clauses = {item["clause"] for item in removed}
        changed_rules = {item["rule_id"] for item in result.get("rules", []) if item["status"] != "unchanged"}
        changed_bindings = {
            item["binding_id"] for item in result.get("claim_bindings", []) if item["status"] != "unchanged"
        }
        changed_binding_phrases = {
            normalize_bound_phrase(version["phrase"])
            for item in result.get("claim_bindings", []) if item["status"] != "unchanged"
            for version in (item["before"], item["after"])
            if isinstance(version, dict) and isinstance(version.get("phrase"), str)
        }
        changed_facts_by_binding: defaultdict[str, set[str]] = defaultdict(set)
        for item in result.get("required_facts", []):
            changed_facts_by_binding[item["binding_id"]].add(item["fact_id"])
        action_changed_rules: defaultdict[str, set[str]] = defaultdict(set)
        for item in result.get("rules", []):
            if item["status"] == "unchanged":
                continue
            for version in (item["before"], item["after"]):
                if isinstance(version, dict) and isinstance(version.get("action"), str):
                    action_changed_rules[version["action"]].add(item["rule_id"])

        potential_impacts: list[dict[str, Any]] = []
        truncated_review_count = 0
        has_truncation_metadata = False
        for review_index, review in enumerate(impact_reviews):
            if not isinstance(review, dict):
                raise ValueError(f"Impact review {review_index} must contain candidate dependencies for the before snapshot.")
            _validate_impact_review(review, review_index, before["snapshot_id"])
            dependency_document = review["dependencies"]
            records = dependency_document.get("claims")
            dependency_method = dependency_document.get("method")
            assert isinstance(records, list)
            if dependency_method == "signed_phrase_diagnostic_dependencies":
                diagnostics_truncated = review.get("diagnostics_truncated")
                assert type(diagnostics_truncated) is bool
                has_truncation_metadata = True
                if diagnostics_truncated:
                    truncated_review_count += 1
            for record in records:
                claim_id, action = record.get("claim_id"), record.get("action")
                dependency_clauses, dependency_rules = record.get("clauses"), record.get("rules")
                dependency_bindings = record.get("binding_ids", [])
                dependency_binding_phrases = record.get("binding_phrases", [])
                dependency_fact_ids = record.get("required_fact_ids", [])
                direct_clauses = sorted(set(dependency_clauses) & changed_clauses)
                direct_rules = sorted(set(dependency_rules) & changed_rules)
                matching_binding_phrases = {
                    normalize_bound_phrase(value) for value in dependency_binding_phrases
                }
                matching_changed_phrases = matching_binding_phrases & changed_binding_phrases
                direct_bindings = sorted(
                    (set(dependency_bindings) & changed_bindings)
                    | {
                        item["binding_id"] for item in result.get("claim_bindings", [])
                        if item["status"] != "unchanged" and any(
                            isinstance(version, dict) and isinstance(version.get("phrase"), str)
                            and normalize_bound_phrase(version["phrase"]) in matching_changed_phrases
                            for version in (item["before"], item["after"])
                        )
                    }
                )
                direct_facts = sorted(
                    fact_id for binding_id in dependency_bindings
                    for fact_id in changed_facts_by_binding.get(binding_id, set())
                    if fact_id in set(dependency_fact_ids) or binding_id in changed_bindings
                )
                action_rules = sorted(action_changed_rules.get(action, set()) - set(dependency_rules)) if action else []
                if direct_clauses or direct_rules or direct_bindings or direct_facts or action_rules:
                    impact = {
                        "review_index": review_index,
                        "claim_id": claim_id,
                        "status": "candidate_dependency_match",
                        "changed_clauses": direct_clauses,
                        "changed_rules": direct_rules,
                        "changed_rules_for_action": action_rules,
                        "coverage_verified": False,
                    }
                    if direct_facts:
                        impact["changed_required_facts"] = direct_facts
                    if dependency_method == "signed_phrase_diagnostic_dependencies":
                        impact["changed_bindings"] = direct_bindings
                    potential_impacts.append(impact)
        result["impact_computed"] = True
        result["impact_analysis"] = {
            "method": "candidate_dependency_intersection",
            "review_count": len(impact_reviews),
            "potentially_impacted_claims": len(potential_impacts),
            "coverage_verified": False,
            "results": potential_impacts,
        }
        if has_truncation_metadata:
            result["impact_analysis"]["truncated_review_count"] = truncated_review_count
    return result

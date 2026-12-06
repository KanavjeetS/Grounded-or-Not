"""Compare exact content of two validated plain-text draft snapshots."""

from collections import defaultdict

from grounded.policy import validate_draft_snapshot


def compare_snapshots(before: dict, after: dict) -> dict:
    """Match equal clause text within a document, preserving repeated occurrences.

    Changed text is represented as an addition and a removal. This does not infer
    semantic equivalence, document renames, or downstream verification impact.
    """
    validate_draft_snapshot(before)
    validate_draft_snapshot(after)
    old_documents = {item["document_id"]: item for item in before["documents"]}
    new_documents = {item["document_id"]: item for item in after["documents"]}
    documents = []
    for identifier in sorted(old_documents.keys() | new_documents.keys()):
        old, new = old_documents.get(identifier), new_documents.get(identifier)
        status = ("added" if old is None else "removed" if new is None else
                  "unchanged" if old["sha256"] == new["sha256"] else "modified")
        documents.append({"document": identifier, "status": status,
                          "before_sha256": old["sha256"] if old else None,
                          "after_sha256": new["sha256"] if new else None})

    def groups(snapshot):
        grouped = defaultdict(list)
        for clause in snapshot["clauses"]:
            grouped[(clause["document_id"], clause["text"])].append(clause)
        for clauses in grouped.values():
            clauses.sort(key=lambda clause: (clause["chars"], clause["clause_id"]))
        return grouped

    def reference(clause):
        return {"clause": clause["clause_id"], "document": clause["document_id"],
                "chars": clause["chars"], "text": clause["text"]}

    old_groups, new_groups = groups(before), groups(after)
    added, removed, retained = [], [], []
    for key in sorted(old_groups.keys() | new_groups.keys()):
        old, new = old_groups.get(key, []), new_groups.get(key, [])
        shared = min(len(old), len(new))
        retained.extend({"before": reference(old[index]), "after": reference(new[index])} for index in range(shared))
        removed.extend(reference(clause) for clause in old[shared:])
        added.extend(reference(clause) for clause in new[shared:])
    sort_key = lambda item: (item["document"], item["chars"], item["clause"])
    added.sort(key=sort_key)
    removed.sort(key=sort_key)
    retained.sort(key=lambda item: sort_key(item["before"]))
    return {"schema_version": "0.1", "before_snapshot": before["snapshot_id"], "after_snapshot": after["snapshot_id"],
            "snapshot_status": "draft", "matching": "exact_text_within_document_by_occurrence",
            "impact_computed": False, "documents": documents,
            "clauses": {"added": added, "removed": removed, "retained": retained}}

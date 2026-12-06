"""Build draft snapshots from plain-text source documents.

The text parser is deliberately limited to paragraph boundaries. Rule extraction,
review and publication are separate stages that have not been implemented yet.
Offsets are zero-based Unicode code-point offsets in the original decoded text.
"""

from hashlib import sha256
from importlib.resources import files
import json
import math
from pathlib import Path
import re

from jsonschema import Draft202012Validator, FormatChecker


def _hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _value_errors(ontology: dict, variable: str, value: object, location: str) -> list[str]:
    definition = ontology.get(variable)
    if definition is None:
        return [f"{location}: unknown ontology variable {variable!r}."]
    kind = definition["type"]
    valid = {
        "integer": lambda: type(value) is int,
        "number": lambda: type(value) is int or (type(value) is float and math.isfinite(value)),
        "boolean": lambda: type(value) is bool,
        "string": lambda: isinstance(value, str),
        "enum": lambda: isinstance(value, str) and value in definition["values"],
    }[kind]()
    return [] if valid else [f"{location}: value {value!r} does not match {variable!r} ({kind})."]


def _condition_errors(conditions: list[dict], ontology: dict, location: str) -> list[str]:
    errors = []
    for condition in conditions:
        variable, op, value = condition["var"], condition["op"], condition["value"]
        definition = ontology.get(variable)
        if op == "in":
            if not isinstance(value, list) or not value:
                errors.append(f"{location}: 'in' requires a nonempty list.")
                continue
            values = value
        else:
            values = [value]
        for item in values:
            errors.extend(_value_errors(ontology, variable, item, location))
        if definition:
            if op in {"<", "<=", ">", ">="} and definition["type"] not in {"integer", "number"}:
                errors.append(f"{location}: {op} requires a numeric variable.")
            for attribute in ("unit", "anchor"):
                if condition.get(attribute) != definition.get(attribute):
                    errors.append(f"{location}: {attribute} does not match ontology for {variable!r}.")
    return errors


def validate_assumptions(conditions: list[dict], ontology: dict) -> list[str]:
    """Validate diagnostic constraints using the same schema and types as rule conditions."""
    schema = json.loads(files("grounded").joinpath("policy-ir.schema.json").read_text(encoding="utf-8"))
    array_schema = {"$schema": schema["$schema"], "$defs": schema["$defs"],
                    "type": "array", "items": {"$ref": "#/$defs/condition"}}
    errors = list(Draft202012Validator(array_schema).iter_errors(conditions))
    if errors:
        return [f"assumptions {'.'.join(map(str, error.absolute_path))}: {error.message}"
                for error in sorted(errors, key=lambda item: list(map(str, item.absolute_path)))]
    return _condition_errors(conditions, ontology, "assumptions")


def text_paragraphs(text: str) -> list[dict]:
    """Split plain text into exact, half-open Unicode source spans."""
    boundaries = list(re.finditer(r"(?:\r?\n[ \t]*){2,}", text))
    starts = [0] + [match.end() for match in boundaries]
    ends = [match.start() for match in boundaries] + [len(text)]
    paragraphs = []
    for start, end in zip(starts, ends):
        raw = text[start:end]
        left, right = len(raw) - len(raw.lstrip()), len(raw.rstrip())
        if left < right:
            begin, finish = start + left, start + right
            paragraphs.append({"text": text[begin:finish], "chars": [begin, finish]})
    return paragraphs


def compile_text_policies(directory: Path) -> dict:
    """Create a reproducible, unapproved snapshot from a directory of .txt files."""
    if not directory.is_dir():
        raise ValueError("Policy input must be a directory.")
    entries = sorted(directory.rglob("*"), key=lambda path: path.relative_to(directory).as_posix())
    if any(path.is_symlink() for path in entries):
        raise ValueError("Policy directories must not contain symbolic links.")
    files = [path for path in entries if path.is_file()]
    if not files:
        raise ValueError("The policy directory contains no documents.")
    if any(path.suffix.lower() != ".txt" for path in files):
        raise ValueError("Only UTF-8 .txt policy documents are supported by this compiler.")

    documents = []
    clauses = []
    for path in files:
        name = path.relative_to(directory).as_posix()
        # Decode the bytes directly to retain CRLF and every source character.
        text = path.read_bytes().decode("utf-8")
        if not text.strip():
            raise ValueError(f"Policy document is empty: {name}")
        documents.append({"document_id": name, "sha256": _hash(text), "text": text})
        for paragraph in text_paragraphs(text):
            clause_start, clause_end = paragraph["chars"]
            clause_text = paragraph["text"]
            content_hash = _hash(clause_text)
            clauses.append({
                "clause_id": f"{name}/{len(clauses) + 1}#{content_hash}",
                "document_id": name,
                "text": clause_text,
                "chars": [clause_start, clause_end],
                "content_hash": content_hash,
            })

    snapshot = {
        "schema_version": "0.1",
        "compiler": "plain-text-0.1",
        "status": "draft",
        "documents": documents,
        "clauses": clauses,
        "rules": [],
        "limitations": ["Paragraph parsing only", "Rule extraction and approval are not available"],
    }
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot["snapshot_id"] = f"sha256:{sha256(encoded).hexdigest()}"
    return snapshot


def validate_rules(rule_set: dict, snapshot: dict) -> list[str]:
    """Return schema and source-integrity errors for a proposed rule set.

    A valid result is still a proposal. This check does not review faithfulness,
    resolve policy conflicts or publish the snapshot.
    """
    schema = json.loads(files("grounded").joinpath("policy-ir.schema.json").read_text(encoding="utf-8"))
    validation_errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(rule_set))
    if validation_errors:
        return [f"{'.'.join(map(str, error.absolute_path)) or 'rule set'}: {error.message}"
                for error in sorted(validation_errors, key=lambda item: list(map(str, item.absolute_path)))]

    errors = []
    ontology = rule_set["ontology"]
    for name, definition in ontology.items():
        for bound in ("minimum", "maximum"):
            if bound in definition:
                value = definition[bound]
                numeric = type(value) is int or (type(value) is float and math.isfinite(value))
                if not numeric or (definition["type"] == "integer" and type(value) is not int):
                    errors.append(f"Ontology {name!r}: {bound} has an invalid numeric type.")
        if ("minimum" in definition and "maximum" in definition and
            definition["minimum"] > definition["maximum"]):
            errors.append(f"Ontology {name!r}: minimum exceeds maximum.")
    clauses = {clause["clause_id"]: clause for clause in snapshot["clauses"]}
    documents = {doc["document_id"]: doc for doc in snapshot["documents"]}
    rule_ids = [rule["rule_id"] for rule in rule_set["rules"]]
    if len(rule_ids) != len(set(rule_ids)):
        errors.append("Rule IDs must be unique.")

    for rule in rule_set["rules"]:
        rule_id = rule["rule_id"]
        for relation in ("exceptions", "overridden_by"):
            for target in rule[relation]:
                if target not in rule_ids or target == rule_id:
                    errors.append(f"{rule_id}: invalid {relation} reference {target!r}.")
        for variable, values in rule.get("applies_to", {}).items():
            for value in values:
                errors.extend(_value_errors(ontology, variable, value, f"{rule_id} applies_to"))
        errors.extend(_condition_errors(rule["conditions"], ontology, rule_id))
        for source in rule["source"]:
            clause = clauses.get(source["clause"])
            if clause is None:
                errors.append(f"{rule_id}: unknown source clause {source['clause']!r}.")
                continue
            start, end = source["chars"]
            document = documents[clause["document_id"]]["text"]
            clause_start, clause_end = clause["chars"]
            if not (clause_start <= start < end <= clause_end <= len(document)):
                errors.append(f"{rule_id}: source span lies outside clause {source['clause']!r}.")
        effective = rule.get("effective")
        if effective and effective["to"] is not None and effective["from"] >= effective["to"]:
            errors.append(f"{rule_id}: effective end must be later than start.")
    return errors


def validate_draft_snapshot(snapshot: dict) -> dict:
    """Check the content hash and source spans of a plain-text draft snapshot."""
    if not isinstance(snapshot, dict) or snapshot.get("status") != "draft" or snapshot.get("compiler") != "plain-text-0.1":
        raise ValueError("Expected a draft snapshot from the plain-text compiler.")
    claimed_id = snapshot.get("snapshot_id")
    content = {key: value for key, value in snapshot.items() if key != "snapshot_id"}
    canonical = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if claimed_id != f"sha256:{sha256(canonical).hexdigest()}":
        raise ValueError("Snapshot integrity check failed.")
    try:
        documents = {}
        for document in snapshot["documents"]:
            document_id, text = document["document_id"], document["text"]
            if not isinstance(document_id, str) or not isinstance(text, str) or document_id in documents:
                raise ValueError("Invalid or duplicate document ID.")
            if document["sha256"] != _hash(text):
                raise ValueError("Document content hash does not match.")
            documents[document_id] = text
        clause_ids = set()
        for clause in snapshot["clauses"]:
            clause_id = clause["clause_id"]
            start, end = clause["chars"]
            text = documents[clause["document_id"]]
            if not isinstance(clause_id, str) or clause_id in clause_ids:
                raise ValueError("Invalid or duplicate clause ID.")
            if type(start) is not int or type(end) is not int or not (0 <= start < end <= len(text)):
                raise ValueError("Invalid clause source span.")
            if text[start:end] != clause["text"] or clause["content_hash"] != _hash(clause["text"]):
                raise ValueError("Clause text does not match its source span and content hash.")
            clause_ids.add(clause_id)
        if not documents or not clause_ids or snapshot["rules"]:
            raise ValueError("Expected documents, clauses and no compiled rules.")
    except (KeyError, TypeError, IndexError) as error:
        raise ValueError("Invalid draft snapshot structure.") from error
    return snapshot


def read_draft_snapshot(path: Path) -> dict:
    """Read a local snapshot produced by the text compiler and check integrity."""
    return validate_draft_snapshot(json.loads(path.read_text(encoding="utf-8")))

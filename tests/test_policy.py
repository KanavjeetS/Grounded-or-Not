import json
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app
from grounded.policy import (
    adjust_draft_clause_span, compile_text_policies, policy_clauses, read_draft_snapshot,
    validate_draft_snapshot, validate_rules,
)
from grounded.evidence import close_evidence


def test_snapshot_preserves_source_spans_and_is_stable(tmp_path):
    source = tmp_path / "refunds.txt"
    text = "  Returns 🧾\r\nwithin 14 days.\r\n\r\n  Clearance is final sale.\r\n"
    source.write_bytes(text.encode("utf-8"))
    snapshot = compile_text_policies(tmp_path)
    assert snapshot == compile_text_policies(tmp_path)
    assert snapshot["status"] == "draft"
    assert snapshot["rules"] == []
    assert len(snapshot["clauses"]) == 2
    for clause in snapshot["clauses"]:
        assert text[slice(*clause["chars"])] == clause["text"]
    source.write_bytes(text.replace("14", "30").encode("utf-8"))
    changed = compile_text_policies(tmp_path)
    assert snapshot["snapshot_id"] != changed["snapshot_id"]
    assert snapshot["clauses"][1]["content_hash"] == changed["clauses"][1]["content_hash"]


def test_clause_span_edit_rebuilds_integrity_and_remaps_citations(tmp_path):
    (tmp_path / "refunds.txt").write_text("Refunds within 14 days of delivery.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    clause = snapshot["clauses"][0]
    start, end = clause["chars"]
    rules = {"rules": [{"source": [{"clause": clause["clause_id"], "chars": [start + 1, end - 1]}]}]}

    edited, updated_rules = adjust_draft_clause_span(snapshot, rules, clause["clause_id"], start + 1, end - 1)

    revised = edited["clauses"][0]
    assert revised["text"] == "Refunds within 14 days of delivery."[start + 1:end - 1]
    assert revised["content_hash"] == sha256(revised["text"].encode()).hexdigest()
    assert revised["clause_id"] != clause["clause_id"]
    assert updated_rules["rules"][0]["source"][0] == {
        "clause": revised["clause_id"], "chars": [start + 1, end - 1],
    }
    assert validate_draft_snapshot(edited) == edited


def test_clause_span_edit_rejects_overlap_and_dangling_rule_citations(tmp_path):
    (tmp_path / "refunds.txt").write_text("Refunds within 14 days.\n\nClearance is final sale.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    first, second = snapshot["clauses"]
    start, end = first["chars"]
    with pytest.raises(ValueError, match="overlaps another clause"):
        adjust_draft_clause_span(snapshot, {"rules": []}, first["clause_id"], start, second["chars"][1])

    rules = {"rules": [{"source": [{"clause": first["clause_id"], "chars": first["chars"]}]}]}
    with pytest.raises(ValueError, match="citation falls outside"):
        adjust_draft_clause_span(snapshot, rules, first["clause_id"], start + 1, end)


def test_policy_clause_span_api_rebuilds_snapshot_and_rule_citations(tmp_path):
    (tmp_path / "refunds.txt").write_text("Refunds within 14 days of delivery.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    clause = snapshot["clauses"][0]
    start, end = clause["chars"]
    rules = {"rules": [{"source": [{"clause": clause["clause_id"], "chars": [start + 1, end - 1]}]}]}
    response = TestClient(api).post("/v1/policy-clause-span", json={
        "snapshot": snapshot, "rules": rules, "clause_id": clause["clause_id"],
        "start": start + 1, "end": end - 1,
    })
    assert response.status_code == 200
    body = response.json()
    assert body["snapshot"]["clauses"][0]["chars"] == [start + 1, end - 1]
    assert body["rules"]["rules"][0]["source"][0]["clause"] == body["snapshot"]["clauses"][0]["clause_id"]
    assert TestClient(api).post("/v1/policy-clause-span", json={
        "snapshot": snapshot, "rules": rules, "clause_id": clause["clause_id"],
        "start": True, "end": end,
    }).status_code == 422

    snapshot_path, rules_path = tmp_path / "snapshot.json", tmp_path / "rules.json"
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    result = CliRunner().invoke(app, ["adjust-clause-span", str(snapshot_path), str(rules_path), clause["clause_id"],
                                      str(start + 1), str(end - 1)])
    assert result.exit_code == 0, result.output
    cli_body = json.loads(result.output)
    assert cli_body["snapshot"]["snapshot_id"] == body["snapshot"]["snapshot_id"]
    assert cli_body["rules"] == body["rules"]


def test_numbered_single_line_sections_retain_exact_spans_and_crossrefs(tmp_path):
    text = "Intro 🧾\r\n4.2 Refunds are subject to Section 4.3.\r\nContinuation condition.\r\n4.3 Clearance is final sale.\r\n"
    (tmp_path / "policy.txt").write_bytes(text.encode("utf-8"))
    snapshot = compile_text_policies(tmp_path)
    assert snapshot["compiler"] == "text-clauses-0.2"
    assert [clause["text"] for clause in snapshot["clauses"]] == [
        "Intro 🧾", "4.2 Refunds are subject to Section 4.3.\r\nContinuation condition.", "4.3 Clearance is final sale."]
    for clause in snapshot["clauses"]:
        assert text[slice(*clause["chars"])] == clause["text"]
    closure = close_evidence(snapshot, {"schema_version": "0.1", "ontology": {}, "rules": []}, [snapshot["clauses"][1]["clause_id"]])
    assert len(closure["evidence"]) == 2
    assert closure["reference_analysis"]["issues"] == []
    assert any("cross_reference" in item["roles"] and item["text"] == "4.3 Clearance is final sale." for item in closure["evidence"])


def test_heading_parser_does_not_split_regular_wrapped_text():
    text = "The limit is\n14 days after delivery.\n3. Ordinary numbered list item.\n4. Another item."
    assert [item["text"] for item in policy_clauses(text)] == [text]


def test_previous_draft_compiler_version_remains_readable(tmp_path):
    (tmp_path / "policy.txt").write_text("Policy.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    snapshot["compiler"] = "plain-text-0.1"
    snapshot["limitations"] = ["Paragraph parsing only", "Rule extraction and approval are not available"]
    content = {key: value for key, value in snapshot.items() if key != "snapshot_id"}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot["snapshot_id"] = f"sha256:{sha256(encoded).hexdigest()}"
    path = tmp_path / "old-snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    assert read_draft_snapshot(path) == snapshot


def test_compile_cli_creates_draft_without_overwriting(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "refunds.txt").write_text("Refunds are available within 14 days.", encoding="utf-8")
    out = tmp_path / "snapshot.json"
    runner = CliRunner()
    args = ["compile", str(policies), "--out", str(out)]
    assert runner.invoke(app, args).exit_code == 2
    assert not out.exists()
    result = runner.invoke(app, args + ["--no-rules"])
    assert result.exit_code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "draft"
    before = out.read_bytes()
    assert runner.invoke(app, args + ["--no-rules"]).exit_code == 2
    assert out.read_bytes() == before


def test_compile_rejects_unsupported_or_empty_documents(tmp_path):
    with pytest.raises(ValueError, match="no documents"):
        compile_text_policies(tmp_path)
    (tmp_path / "policy.pdf").write_bytes(b"not a PDF")
    with pytest.raises(ValueError, match="Only UTF-8"):
        compile_text_policies(tmp_path)


def test_rule_validation_checks_types_sources_and_relations(tmp_path):
    (tmp_path / "policy.txt").write_text("Refunds within 14 days of delivery.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    clause = snapshot["clauses"][0]
    rule_set = {
        "schema_version": "0.1",
        "ontology": {"days_since_delivery": {"type": "integer", "unit": "calendar_day", "anchor": "delivery"}},
        "rules": [{
            "rule_id": "R1", "kind": "PERMISSION", "subject": "customer", "action": "receive_refund", "object": "item",
            "conditions": [{"var": "days_since_delivery", "op": "<=", "value": 14, "unit": "calendar_day", "anchor": "delivery"}],
            "exceptions": [], "overridden_by": [], "materiality": "time_limit",
            "source": [{"clause": clause["clause_id"], "chars": clause["chars"]}],
            "review": {"status": "proposed", "by": []},
        }],
    }
    assert validate_rules(rule_set, snapshot) == []
    rule = rule_set["rules"][0]
    rule["conditions"][0]["value"] = True
    rule["conditions"][0]["anchor"] = "purchase"
    rule["exceptions"] = ["missing"]
    rule["source"][0]["chars"] = [0, 1000]
    errors = validate_rules(rule_set, snapshot)
    assert any("does not match" in error for error in errors)
    assert any("anchor" in error for error in errors)
    assert any("exceptions" in error for error in errors)
    assert any("outside clause" in error for error in errors)


def test_snapshot_integrity_is_checked(tmp_path):
    policies = tmp_path / "input"
    policies.mkdir()
    (policies / "policy.txt").write_text("Policy text.", encoding="utf-8")
    snapshot = compile_text_policies(policies)
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    assert read_draft_snapshot(path) == snapshot
    snapshot["documents"][0]["text"] = "Changed"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity"):
        read_draft_snapshot(path)


def test_snapshot_rejects_inconsistent_clause_even_with_recomputed_digest(tmp_path):
    policies = tmp_path / "input"
    policies.mkdir()
    (policies / "policy.txt").write_text("Policy text.", encoding="utf-8")
    snapshot = compile_text_policies(policies)
    snapshot["clauses"][0]["chars"] = [0, 2]
    content = {key: value for key, value in snapshot.items() if key != "snapshot_id"}
    canonical = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot["snapshot_id"] = f"sha256:{sha256(canonical).hexdigest()}"
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    with pytest.raises(ValueError, match="Clause text"):
        read_draft_snapshot(path)


def test_policy_ir_schema_copies_match():
    root = Path(__file__).resolve().parents[1]
    assert json.loads((root / "schemas/policy-ir.schema.json").read_text(encoding="utf-8")) == json.loads(
        (root / "packages/core/grounded/policy-ir.schema.json").read_text(encoding="utf-8")
    )


def test_invalid_ontology_bounds_are_rejected(tmp_path):
    (tmp_path / "policy.txt").write_text("Policy.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    rules = {"schema_version": "0.1", "ontology": {"days": {"type": "integer", "minimum": 10, "maximum": 2}}, "rules": []}
    assert any("minimum exceeds maximum" in error for error in validate_rules(rules, snapshot))
    rules["ontology"]["days"] = {"type": "integer", "minimum": 0.5}
    assert any("invalid numeric type" in error for error in validate_rules(rules, snapshot))
    rules["ontology"]["days"] = {"type": "string", "minimum": 0}
    assert validate_rules(rules, snapshot)


def test_validate_rules_cli_checks_snapshot_integrity(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "policy.txt").write_text("Policy text.", encoding="utf-8")
    snapshot_path = tmp_path / "snapshot.json"
    snapshot_path.write_text(json.dumps(compile_text_policies(policies)), encoding="utf-8")
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps({"schema_version": "0.1", "ontology": {}, "rules": []}), encoding="utf-8")
    args = ["validate-rules", str(rules_path), "--snapshot", str(snapshot_path)]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 0
    snapshot_path.write_text('{}', encoding="utf-8")
    assert runner.invoke(app, args).exit_code == 2

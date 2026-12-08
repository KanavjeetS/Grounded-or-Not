import json
from hashlib import sha256

import pytest
from typer.testing import CliRunner

from grounded.action_reasoning import analyze_action
from grounded.cli import app
from grounded.evidence import close_evidence
from grounded.policy import compile_text_policies, validate_draft_snapshot
from grounded.policy_diff import compare_snapshots
from grounded.retrieval import build_index, search_index


def test_html_semantic_blocks_preserve_order_paths_and_evidence(tmp_path):
    source = tmp_path / "policy.html"
    source.write_text("""<!doctype html><main>
      <h2>4.2 Refunds are subject to Section 4.3.</h2>
      <script>secret_script_text</script><p>Refunds are available within 14 days &amp; in original condition.</p>
      <table><tr><th>Item</th><th>Rule</th></tr><tr><td>Clearance</td><td>4.3 Clearance is final sale.</td></tr></table>
      <p hidden>Hidden rule denies refunds.</p><p style="display: none">Hidden style rule.</p>
    </main>""", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    assert snapshot == compile_text_policies(tmp_path, include_pdf=True)
    assert validate_draft_snapshot(snapshot) == snapshot
    assert snapshot["compiler"] == "html-clauses-0.1"
    document = snapshot["documents"][0]
    assert document["source_sha256"] == sha256(source.read_bytes()).hexdigest()
    assert document["format"] == "html"
    assert "secret_script_text" not in document["text"]
    assert "Hidden rule" not in document["text"]
    assert "&" in document["text"]
    assert [item["text"] for item in snapshot["clauses"]] == [
        "4.2 Refunds are subject to Section 4.3.",
        "Refunds are available within 14 days & in original condition.",
        "Item", "Rule", "Clearance", "4.3 Clearance is final sale.",
    ]
    assert all(document["text"][slice(*item["chars"])] == item["text"] for item in snapshot["clauses"])
    assert all(isinstance(part, int) for item in snapshot["clauses"] for part in item["source_path"])

    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    closure = close_evidence(snapshot, rules, [snapshot["clauses"][0]["clause_id"]])
    assert any(item["source_path"] == snapshot["clauses"][5]["source_path"] for item in closure["evidence"])
    index = tmp_path / "index"
    build_index(snapshot, index)
    result = search_index(snapshot, index, "clearance")
    assert result["candidates"][0]["source_path"] == snapshot["clauses"][4]["source_path"]
    assert compare_snapshots(snapshot, snapshot)["clauses"]["retained"][0]["after"]["source_path"]


def test_html_source_path_flows_into_rule_analysis(tmp_path):
    (tmp_path / "policy.htm").write_text("<p>Refunds are available.</p>", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    clause = snapshot["clauses"][0]
    rule = {"rule_id": "R1", "kind": "PERMISSION", "subject": "customer", "action": "refund", "object": "item",
            "conditions": [], "exceptions": [], "overridden_by": [], "materiality": "informational",
            "source": [{"clause": clause["clause_id"], "chars": clause["chars"]}],
            "review": {"status": "proposed", "by": []}}
    result = analyze_action(snapshot, {"schema_version": "0.1", "ontology": {}, "rules": [rule]},
                            "customer", "refund", "item")
    assert result["sources"][0]["source_path"] == clause["source_path"]


def test_html_binary_change_is_reported_even_when_text_is_unchanged(tmp_path):
    source = tmp_path / "policy.html"
    source.write_text("<p>Same policy text.</p>", encoding="utf-8")
    before = compile_text_policies(tmp_path, include_pdf=True)
    source.write_text("<p class='changed'>Same policy text.</p>", encoding="utf-8")
    after = compile_text_policies(tmp_path, include_pdf=True)
    assert before["documents"][0]["sha256"] == after["documents"][0]["sha256"]
    assert compare_snapshots(before, after)["documents"][0]["status"] == "modified"


def test_html_cli_and_integrity_check(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "policy.html").write_text("<h1>Refund Policy</h1><p>Refunds within 14 days.</p>", encoding="utf-8")
    output = tmp_path / "snapshot.json"
    result = CliRunner().invoke(app, ["compile", str(policies), "--no-rules", "--out", str(output)])
    assert result.exit_code == 0, result.output
    snapshot = json.loads(output.read_text(encoding="utf-8"))
    snapshot["clauses"][0]["source_path"] = [999]
    content = {key: value for key, value in snapshot.items() if key != "snapshot_id"}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot["snapshot_id"] = "sha256:" + sha256(encoded).hexdigest()
    with pytest.raises(ValueError, match="Clause path"):
        validate_draft_snapshot(snapshot)


@pytest.mark.parametrize("content, message", [
    (b"\xff", "UTF-8"),
    (b"<script>only hidden text</script>", "no extractable"),
])
def test_html_rejects_invalid_or_empty_extraction(tmp_path, content, message):
    (tmp_path / "policy.html").write_bytes(content)
    with pytest.raises(ValueError, match=message):
        compile_text_policies(tmp_path, include_pdf=True)

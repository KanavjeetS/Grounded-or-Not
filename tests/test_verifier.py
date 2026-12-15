import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app
from grounded.verifier import verify


def test_unverified_answer_is_retained_and_marked_for_review():
    answer = "Refunds are allowed. 🧾 Unless final-sale."
    report = verify(answer, "Final-sale items are not refundable.", "Can I return it?")
    assert report["answer_verdict"] == "NEEDS_REVIEW"
    assert report["risk_score"] is None
    assert report["provenance"]["degraded"] is True
    claim = report["claims"][0]
    assert claim["verdict"] == "ABSTAIN"
    assert answer[slice(*claim["answer_span"])] == answer
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)


def test_report_identity_is_stable_and_depends_on_all_inputs():
    report = verify("Answer", "Policy", "Question")
    assert report == verify("Answer", "Policy", "Question")
    assert report["report_id"] != verify("Answer", "Policy", "Another question")["report_id"]
    assert report["report_id"] != verify("Answer", "Another policy", "Question")["report_id"]


def test_exact_policy_echo_can_be_supported_with_question_context_and_other_claims():
    answer = "Refunds take 5–7 business days. Return shipping is always free."
    report = verify(
        answer,
        "Refunds take 5–7 business days.",
        "When will I receive a refund?",
        customer_context={"plan": "basic"},
        conversation=[{"role": "user", "content": "My refund was approved."}],
    )

    assert report["claims"][0]["verdict"] == "SUPPORTED"
    assert report["claims"][0]["decided_by"] == "exact_policy_echo_v1"
    assert report["claims"][0]["evidence"][0]["text"] == "Refunds take 5–7 business days."
    assert report["claims"][1]["verdict"] == "ABSTAIN"
    assert report["answer_verdict"] == "NEEDS_REVIEW"


def test_duration_subset_can_be_supported_with_question_context_and_conversation():
    report = verify(
        "Returns are allowed within two weeks of delivery.",
        "Returns are allowed within 14 days of delivery.",
        "How long do I have?",
        customer_context={"plan": "basic"},
        conversation=[{"role": "user", "content": "I have a regular item."}],
    )

    claim = report["claims"][0]
    assert claim["verdict"] == "SUPPORTED"
    assert claim["decided_by"] == "exact_duration_subset_v1"
    assert claim["rule_trace"]["duration_comparison"]["status"] == "CONTAINED"


def test_exact_duration_conflict_is_contradicted_with_policy_counterexample():
    report = verify(
        "Returns are allowed within 30 days of delivery.",
        "Returns are allowed within 14 days of delivery.",
    )

    claim, = report["claims"]
    assert claim["verdict"] == "CONTRADICTED"
    assert claim["decided_by"] == "exact_duration_conflict_v1"
    assert claim["rule_trace"]["rules"] == [
        "exact_remainder_match", "duration_predicate_counterexample",
    ]
    assert claim["rule_trace"]["duration_comparison"]["status"] == "COUNTEREXAMPLE"
    assert claim["rule_trace"]["duration_comparison"]["counterexample"] == {
        "value": 15, "unit": "calendar_day", "anchor": "delivery",
    }
    assert claim["evidence"][0]["text"] == "Returns are allowed within 14 days of delivery."
    assert report["answer_verdict"] == "POLICY_VIOLATION"


def test_exact_duration_conflict_report_matches_core_api_and_cli(tmp_path):
    answer = "Returns are allowed within 30 days of delivery."
    policy = "Returns are allowed within 14 days of delivery."
    expected = verify(answer, policy)

    response = TestClient(api).post("/v1/verify", json={"answer": answer, "policy_set": policy})
    assert response.status_code == 200
    assert response.json() == expected

    policy_path, answer_path = tmp_path / "policy.txt", tmp_path / "answer.txt"
    policy_path.write_text(policy, encoding="utf-8")
    answer_path.write_text(answer, encoding="utf-8")
    cli_result = CliRunner().invoke(
        app, ["check", "--policy", str(policy_path), "--answer", str(answer_path), "--format", "json"],
    )
    assert cli_result.exit_code == 20
    assert json.loads(cli_result.stdout) == expected


@pytest.mark.parametrize(("answer", "policy"), [
    (
        "Returns are allowed within 30 days of delivery.",
        "Returns are allowed within 14 days of delivery.\n\nClearance items are not refundable.",
    ),
    (
        "Returns are guaranteed within 30 days of delivery.",
        "Returns are allowed within 14 days of delivery.",
    ),
    (
        "Returns are allowed within 30 business days of delivery.",
        "Returns are allowed within 14 calendar days of delivery.",
    ),
    (
        "Returns are allowed within 30 days of purchase.",
        "Returns are allowed within 14 days of delivery.",
    ),
    (
        "Returns are allowed when items are unused within 30 days of delivery.",
        "Returns are allowed when items are unused within 14 days of delivery.",
    ),
])
def test_duration_conflict_requires_unique_unqualified_exact_remainder(answer, policy):
    claim, = verify(answer, policy)["claims"]

    assert claim["verdict"] == "ABSTAIN"
    assert claim.get("decided_by") != "exact_duration_conflict_v1"
    assert claim["evidence"] == []


def test_cli_explains_exact_duration_conflict(tmp_path):
    policy, answer = tmp_path / "policy.txt", tmp_path / "answer.txt"
    policy.write_text("Returns are allowed within 14 days of delivery.", encoding="utf-8")
    answer.write_text("Returns are allowed within 30 days of delivery.", encoding="utf-8")

    result = CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer), "--format", "table"])

    assert result.exit_code == 20
    assert "Duration rule trace (counterexample)" in result.stdout
    assert '"value": 15' in result.stdout


def test_tier_a_decomposes_shared_subject_predicates_without_losing_source_spans():
    answer = "The company offers free shipping and accepts returns."
    report = verify(
        answer,
        "The company offers free shipping. The company accepts returns.",
        use_tier_a=True,
    )

    first, second = report["claims"]
    assert report["segmentation"]["method"] == "dependency_parser_candidates"
    assert [first["text"], second["text"]] == [
        "The company offers free shipping", "The company accepts returns.",
    ]
    assert first["answer_span"] == [0, answer.index(" and")]
    assert second["answer_span"] == [answer.index("and"), len(answer)]
    assert second["source_text"] == "and accepts returns."
    assert [slot["role"] for slot in first["syntactic_slots"]] == ["subject", "predicate", "object"]
    assert [slot["role"] for slot in second["syntactic_slots"]] == ["predicate", "object"]
    assert all(claim["verdict"] == "ABSTAIN" for claim in report["claims"])
    assert report["answer_verdict"] == "NEEDS_REVIEW"


@pytest.mark.parametrize(("answer", "expected_second"), [
    ("The company can offer free shipping and accept returns.", "The company can accept returns."),
    ("The customer must submit the form and pay a fee.", "The customer must pay a fee."),
])
def test_tier_a_carries_one_affirmative_modal_over_coordinated_predicates(answer, expected_second):
    from grounded.tier_a_decomposer import load_tier_a_parser

    _, parser_identity = load_tier_a_parser()
    report = verify(answer, "The company offers free shipping and accepts returns.", use_tier_a=True)

    first, second = report["claims"]
    assert report["provenance"]["models"]["tier_a_decomposer"] == parser_identity
    assert report["segmentation"]["method"] == "dependency_parser_candidates"
    assert second["text"] == expected_second
    assert second["source_text"].startswith("and ")
    assert answer[slice(*second["answer_span"])] == second["source_text"]
    assert all(claim["verdict"] == "ABSTAIN" for claim in (first, second))


def test_tier_a_keeps_negated_inherited_modal_coordination_unsplit():
    from grounded.tier_a_decomposer import decompose_clear_coordination, load_tier_a_parser

    parser, _ = load_tier_a_parser()
    answer = "The company cannot offer free shipping and accept returns."

    assert decompose_clear_coordination(answer, parser) is None


def test_tier_a_shared_modal_candidate_is_available_through_cli(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    policy.write_text("The company can offer free shipping and accept returns.", encoding="utf-8")
    answer.write_text("The company can offer free shipping and accept returns.", encoding="utf-8")

    result = CliRunner().invoke(app, [
        "check", "--policy", str(policy), "--answer", str(answer), "--tier-a-decomposer",
    ])

    assert result.exit_code == 30
    report = json.loads(result.stdout)
    assert [claim["text"] for claim in report["claims"]] == [
        "The company can offer free shipping", "The company can accept returns.",
    ]
    assert all(claim["verdict"] == "ABSTAIN" for claim in report["claims"])


def test_check_cli_returns_review_exit_and_rejects_empty_input(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    policy.write_text("No refunds for clearance items.", encoding="utf-8")
    answer.write_text("You can return it.", encoding="utf-8")
    result = CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)])
    assert result.exit_code == 30
    assert json.loads(result.stdout)["answer_verdict"] == "NEEDS_REVIEW"
    answer.write_text("  ", encoding="utf-8")
    assert CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)]).exit_code == 2


def test_check_cli_context_changes_report_identity(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    context = tmp_path / "context.json"
    policy.write_text("A policy.", encoding="utf-8")
    answer.write_text("An answer.", encoding="utf-8")
    context.write_text('{"plan": "premium"}', encoding="utf-8")
    runner = CliRunner()
    args = ["check", "--policy", str(policy), "--answer", str(answer)]
    without = json.loads(runner.invoke(app, args).stdout)
    with_context = json.loads(runner.invoke(app, args + ["--context", str(context)]).stdout)
    assert without["report_id"] != with_context["report_id"]
    context.write_text("not json", encoding="utf-8")
    assert runner.invoke(app, args + ["--context", str(context)]).exit_code == 2


@pytest.mark.parametrize(
    "conversation",
    [
        [{"role": "tool", "content": "refund approved"}],
        [{"role": "assistant"}],
        [{"role": "user", "content": 42}],
        ["not a conversation turn"],
    ],
)
def test_check_cli_rejects_invalid_conversation_turns(tmp_path, conversation):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    conversation_path = tmp_path / "conversation.json"
    policy.write_text("A policy.", encoding="utf-8")
    answer.write_text("An answer.", encoding="utf-8")
    conversation_path.write_text(json.dumps(conversation), encoding="utf-8")

    result = CliRunner().invoke(
        app,
        ["check", "--policy", str(policy), "--answer", str(answer), "--conversation", str(conversation_path)],
    )

    assert result.exit_code == 2
    assert "Invalid verification request" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_preserves_original_line_endings_for_offsets(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    policy.write_bytes(b"A policy.\r\n")
    original = "First line.\r\n📦 Within two weeks of delivery."
    answer.write_bytes(original.encode("utf-8"))
    result = CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)])
    assert result.exit_code == 30
    report = json.loads(result.stdout)
    assert report["answer"] == original
    duration, = report["claims"][0]["slots"]["durations"]
    assert original[slice(*duration["span"])] == "Within two weeks"
    assert original[slice(*duration["anchor_span"])] == "delivery"


def test_review_candidates_preserve_policy_spans_and_do_not_claim_support():
    policy = "  Returns 🧾 within 14 days.\r\n\r\n Clearance is final sale.\r\n"
    report = verify("Can I return this?", policy)
    claim = report["claims"][0]
    retrieval = claim["candidate_retrieval"]
    assert retrieval["status"] == "complete"
    assert retrieval["total_clauses"] == 2
    assert [item["text"] for item in retrieval["candidates"]] == ["Returns 🧾 within 14 days.", "Clearance is final sale."]
    for candidate in retrieval["candidates"]:
        assert policy[slice(*candidate["chars"])] == candidate["text"]
    assert claim["evidence"] == []
    assert claim["verdict"] == "ABSTAIN"
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)


def test_exhaustive_candidate_limit_never_returns_a_partial_set():
    policy = "\n\n".join(f"Clause {index}." for index in range(200))
    retrieval = verify("Answer", policy)["claims"][0]["candidate_retrieval"]
    assert retrieval["status"] == "complete" and len(retrieval["candidates"]) == 200
    retrieval = verify("Answer", policy + "\n\nLast clause.")["claims"][0]["candidate_retrieval"]
    assert retrieval == {"method": "exhaustive_paragraphs", "status": "limit_exceeded", "total_clauses": 201, "candidates": []}


def test_cli_json_and_table_include_review_candidate_status(tmp_path):
    policy, answer = tmp_path / "policy.txt", tmp_path / "answer.txt"
    policy.write_text("First.\n\nSecond.", encoding="utf-8")
    answer.write_text("An answer.", encoding="utf-8")
    runner = CliRunner()
    args = ["check", "--policy", str(policy), "--answer", str(answer)]
    response = runner.invoke(app, args)
    assert response.exit_code == 30
    assert json.loads(response.stdout)["claims"][0]["candidate_retrieval"]["total_clauses"] == 2
    response = runner.invoke(app, args + ["--format", "table"])
    assert response.exit_code == 30 and "2 paragraphs (complete)" in response.stdout

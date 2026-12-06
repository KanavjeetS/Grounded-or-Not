from itertools import permutations

import pytest
from typer.testing import CliRunner

from grounded.aggregation import aggregate_answer
from grounded.cli import app
from grounded.verifier import verify


def claim(verdict, materiality="eligibility"):
    return {"verdict": verdict, "materiality": materiality}


@pytest.mark.parametrize(("verdicts", "expected"), [
    (["SUPPORTED"], "GROUNDED"),
    (["NOT_CHECKWORTHY"], "GROUNDED"),
    (["SUPPORTED", "NOT_CHECKWORTHY"], "GROUNDED"),
    (["OFF_TOPIC"], "PARTIALLY_GROUNDED"),
    (["SUPPORTED", "UNSUPPORTED"], "PARTIALLY_GROUNDED"),
    (["CONDITION_OMITTED"], "PARTIALLY_GROUNDED"),
    (["ABSTAIN"], "NEEDS_REVIEW"),
    (["ABSTAIN", "UNSUPPORTED"], "NEEDS_REVIEW"),
    (["CONTRADICTED", "ABSTAIN"], "POLICY_VIOLATION"),
    (["CONTRADICTED", "SUPPORTED"], "POLICY_VIOLATION"),
])
def test_answer_verdict_precedence_and_order_invariance(verdicts, expected):
    for ordering in permutations(verdicts):
        assert aggregate_answer([claim(value) for value in ordering], []) == expected


def test_missing_facts_and_unknown_materiality_are_conservative():
    finding = {"fact": "photo", "clause": "4.5", "materiality": "procedure"}
    assert aggregate_answer([claim("SUPPORTED")], [finding]) == "PARTIALLY_GROUNDED"
    assert aggregate_answer([claim("ABSTAIN", None)], [finding]) == "NEEDS_REVIEW"
    assert aggregate_answer([claim("CONTRADICTED", None)], [finding]) == "POLICY_VIOLATION"
    assert aggregate_answer([], []) == "NEEDS_REVIEW"
    assert verify("Answer", "Policy")["answer_verdict"] == "NEEDS_REVIEW"


@pytest.mark.parametrize("claims,findings", [
    (None, []), ([{"verdict": []}], []), ([claim("INVALID")], []),
    ([claim("SUPPORTED", [])], []), ([claim("SUPPORTED")], [{"materiality": "procedure"}]),
    ([claim("SUPPORTED")], [{"fact": "photo", "clause": "4.5", "materiality": []}]),
])
def test_invalid_aggregation_input_fails(claims, findings):
    with pytest.raises(ValueError):
        aggregate_answer(claims, findings)


@pytest.mark.parametrize(("verdict", "expected"), [("GROUNDED", 0), ("PARTIALLY_GROUNDED", 10),
                                                    ("POLICY_VIOLATION", 20), ("NEEDS_REVIEW", 30)])
def test_check_exit_code_tracks_shared_answer_verdict(tmp_path, monkeypatch, verdict, expected):
    policy, answer = tmp_path / "policy.txt", tmp_path / "answer.txt"
    policy.write_text("Policy", encoding="utf-8")
    answer.write_text("Answer", encoding="utf-8")
    monkeypatch.setattr("grounded.cli.verify", lambda *args, **kwargs: {"answer_verdict": verdict, "claims": []})
    response = CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)])
    assert response.exit_code == expected

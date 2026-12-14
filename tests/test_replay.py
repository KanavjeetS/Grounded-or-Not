from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app as cli
from grounded.replay import canonical_report_bytes, replay_report, report_hash, validate_replay_inputs
from grounded.verifier import verify


def test_rfc8785_serialization_and_explicit_exclusions():
    report = {"z": 1.0, "𐀀": "astral", "\ue000": "bmp", "provenance": {"report_hash": "ignored", "trace_id": "id"}}
    assert canonical_report_bytes(report) == '{"provenance":{},"z":1,"𐀀":"astral","\ue000":"bmp"}'.encode("utf-8")
    before = report_hash(report)
    report["timings"] = {"ms": 100}
    report["provenance"]["trace_id"] = "different"
    assert report_hash(report) == before
    report["z"] = 2
    assert report_hash(report) != before


def test_local_replay_detects_changes_and_does_not_claim_replica_guarantees():
    request = {"answer": "Refund in 14 days.", "policy": "Refunds are allowed. 🧾", "question": "Can I return it?"}
    original = verify(**request)
    assert original["provenance"]["report_hash"] == report_hash(original)
    result = replay_report(original, request)
    assert result["matched"] is True
    assert result["degraded"] is True and result["replica_guarantee_verified"] is False
    assert replay_report(original, {**request, "question": "Changed?"})["matched"] is False
    modified = deepcopy(original)
    modified["claims"][0]["text"] = "Altered"
    with pytest.raises(ValueError, match="hash"):
        replay_report(modified, request)
    modified = deepcopy(original)
    modified["provenance"]["pipeline"] = "historical"
    modified["provenance"]["report_hash"] = report_hash(modified)
    with pytest.raises(RuntimeError, match="unavailable"):
        replay_report(modified, request)


def test_local_replay_rejects_unsigned_policy_clause_ids():
    request = {"answer": "Refund in 14 days.", "policy": "Refunds are allowed.",
               "policy_clause_ids": ["tenant-policy/refunds"]}

    with pytest.raises(ValueError, match="unsupported fields"):
        validate_replay_inputs(request)

    original = verify(answer=request["answer"], policy=request["policy"])
    response = TestClient(api).post("/v1/replay", json={"report": original, "request": request})
    assert response.status_code == 422


def test_hashes_match_under_concurrent_local_replays():
    request = {"answer": "Within 14 days.", "policy": "Unused items can be returned."}
    original = verify(**request)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: replay_report(original, request), range(12)))
    assert all(result["matched"] for result in results)
    assert {result["actual_hash"] for result in results} == {original["provenance"]["report_hash"]}


def test_replay_cli_and_api_use_same_core(tmp_path):
    request = {"answer": "Answer", "policy": "Policy"}
    original = verify(**request)
    expected = replay_report(original, request)
    response = TestClient(api).post("/v1/replay", json={"report": original, "request": request})
    assert response.status_code == 200 and response.json() == expected
    report_file, request_file = tmp_path / "report.json", tmp_path / "request.json"
    report_file.write_text(json.dumps(original), encoding="utf-8")
    request_file.write_text(json.dumps(request), encoding="utf-8")
    runner = CliRunner()
    args = ["replay", str(report_file), "--request", str(request_file)]
    response = runner.invoke(cli, args)
    assert response.exit_code == 0 and json.loads(response.stdout) == expected
    request_file.write_text(json.dumps({**request, "answer": "Different"}), encoding="utf-8")
    assert runner.invoke(cli, args).exit_code == 10
    request_file.write_text(json.dumps({**request, "policy_clause_ids": ["tenant-policy/refunds"]}), encoding="utf-8")
    assert runner.invoke(cli, args).exit_code == 2
    original["answer"] = "Tampered"
    assert TestClient(api).post("/v1/replay", json={"report": original, "request": request}).status_code == 422

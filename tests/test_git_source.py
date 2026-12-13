"""End-to-end tests for bounded, commit-pinned Git policy ingestion."""

import json
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

import pytest
from typer.testing import CliRunner

from grounded.cli import app
from grounded.git_source import download_git_sources
from grounded.policy import validate_draft_snapshot


def _git(cwd: Path, *arguments: str) -> None:
    result = subprocess.run(
        ["git", *arguments], cwd=cwd, check=False,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError("Unable to prepare the local Git fixture.")


@pytest.mark.skipif(shutil.which("git") is None, reason="Git CLI is required for connector integration coverage.")
def test_compile_git_fetches_only_selected_path_and_records_commit_provenance(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init")
    _git(repository, "config", "user.name", "Grounded Test")
    _git(repository, "config", "user.email", "grounded-test@example.invalid")
    policies = repository / "policies"
    policies.mkdir()
    source = b"Refunds are available within 14 days.\n"
    (policies / "refund-policy.txt").write_bytes(source)
    (repository / "application.py").write_text("private application source", encoding="utf-8")
    _git(repository, "add", "policies/refund-policy.txt", "application.py")
    _git(repository, "commit", "-m", "Add policy")
    expected_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repository, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30,
    ).stdout.strip()
    output = tmp_path / "draft.json"

    result = CliRunner().invoke(app, [
        "compile-git", repository.as_uri(), "--path", "policies", "--ref", "HEAD",
        "--no-rules", "--out", str(output),
    ])

    assert result.exit_code == 0, result.output
    snapshot = json.loads(output.read_text(encoding="utf-8"))
    connector = snapshot["source_connector"]
    assert connector["type"] == "git"
    assert connector["commit_sha"] == expected_commit
    assert connector["path_prefix"] == "policies"
    assert [item["document_id"] for item in connector["objects"]] == ["policies/refund-policy.txt"]
    assert connector["objects"][0]["source_sha256"] == sha256(source).hexdigest()
    assert validate_draft_snapshot(snapshot) == snapshot


def test_git_source_rejects_credentials_and_unsafe_paths(tmp_path):
    with pytest.raises(ValueError, match="credential-free HTTPS"):
        download_git_sources("https://user:secret@example.invalid/policies.git", tmp_path / "stage")
    with pytest.raises(ValueError, match="normalized relative repository path"):
        download_git_sources("https://example.invalid/policies.git", tmp_path / "stage", path_prefix="../secrets")


def test_git_source_rejects_invalid_ref_before_network_access(tmp_path):
    with pytest.raises(ValueError, match="branch, tag, or HEAD"):
        download_git_sources("https://example.invalid/policies.git", tmp_path / "stage", ref="--upload-pack=evil")

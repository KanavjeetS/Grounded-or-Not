import json
from pathlib import Path
import subprocess
import sys

from grounded.active_policy import verify_active_publication


def test_synthetic_active_policy_demo_generates_only_public_signers_and_verifies(tmp_path: Path) -> None:
    demo = tmp_path / "synthetic-demo"
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" /
                             "create_synthetic_active_policy_demo.py"), "--out", str(demo)],
        cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True, text=True,
    )
    keyring = json.loads((demo / "keyring.json").read_text(encoding="utf-8"))
    answer = (demo / "answer.txt").read_text(encoding="utf-8")
    context = json.loads((demo / "context.json").read_text(encoding="utf-8"))

    result = verify_active_publication(
        demo / "policy-store", keyring, answer, customer_context=context,
    )

    assert result["policy_coverage"]["policy_coverage_verified"] is True
    assert result["report"]["answer_verdict"] == "POLICY_VIOLATION"
    assert result["report"]["claims"][0]["verdict"] == "CONTRADICTED"
    assert {"answer.txt", "context.json", "keyring.json", "publication.json", "policy-store"} <= {
        path.name for path in demo.iterdir()
    }
    assert not any("private" in path.name.lower() for path in demo.rglob("*"))

    second_attempt = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" /
                             "create_synthetic_active_policy_demo.py"), "--out", str(demo)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
    )
    assert second_attempt.returncode == 2
    assert "already exists" in second_attempt.stderr

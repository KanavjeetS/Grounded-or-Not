"""Create an isolated synthetic signed-policy demo without persisting private keys."""

from __future__ import annotations

import argparse
from base64 import b64decode, b64encode
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from grounded.policy import compile_text_policies
from grounded.policy_signing import create_publication, prepare_approval
from grounded.policy_store import install_publication


ROOT = Path(__file__).resolve().parents[1]
REFUNDS = ROOT / "examples" / "refunds"
REVIEWER_IDS = ("demo-reviewer-a", "demo-reviewer-b")


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def create_demo(destination: Path) -> str:
    destination = destination.expanduser().absolute()
    destination.mkdir(parents=True, exist_ok=False)

    snapshot = compile_text_policies(REFUNDS / "policies")
    rules = deepcopy(json.loads((REFUNDS / "rules.json").read_text(encoding="utf-8")))
    binding = json.loads((REFUNDS / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    rules["rules"] = [
        {**rule, "review": {"status": "approved", "by": list(REVIEWER_IDS)}}
        for rule in rules["rules"]
    ]
    demo_phrase = (REFUNDS / "answer-30-days.txt").read_text(encoding="utf-8").replace("30 days", "14 days")
    demo_claim = deepcopy(binding["claim"])
    demo_claim["conditions"][0]["value"] = 14
    rules["claim_bindings"] = [{
        "binding_id": "refunds/demo-return-window-14-days-v1",
        "phrase": demo_phrase.strip(),
        "claim": demo_claim, "registry": binding["registry"],
        "review": {"status": "approved", "by": list(REVIEWER_IDS)},
    }]
    rules["source_coverage_reviews"] = []
    for clause in snapshot["clauses"]:
        cited_rule_ids = [
            rule["rule_id"] for rule in rules["rules"]
            if any(source["clause"] == clause["clause_id"] for source in rule["source"])
        ]
        rules["source_coverage_reviews"].append({
            "clause_id": clause["clause_id"],
            "disposition": "GOVERNING" if cited_rule_ids else "NON_GOVERNING",
            "rule_ids": cited_rule_ids,
            "rationale": "Synthetic demo review for a local walkthrough.",
            "review": {"status": "approved", "by": list(REVIEWER_IDS)},
        })

    private_keys = {reviewer: Ed25519PrivateKey.generate() for reviewer in REVIEWER_IDS}
    keyring = {"reviewers": {
        reviewer: b64encode(key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )).decode("ascii")
        for reviewer, key in private_keys.items()
    }}
    prepared = prepare_approval(snapshot, rules, require_source_coverage_review=True)
    approval_message = b64decode(prepared["message_base64"], validate=True)
    approvals = {
        "schema_version": "0.1",
        "bundle_hash": prepared["bundle_hash"],
        "merkle_root": prepared["merkle_root"],
        "approvals": [{
            "reviewer_id": reviewer,
            "signature": b64encode(key.sign(approval_message)).decode("ascii"),
        } for reviewer, key in private_keys.items()],
    }
    publication = create_publication(
        snapshot, rules, approvals, keyring, require_source_coverage_review=True,
    )
    write_json(destination / "keyring.json", keyring)
    write_json(destination / "publication.json", publication)
    tenant_keyring = destination / "tenant-keyrings" / "synthetic-tenant" / "keyring.json"
    tenant_keyring.parent.mkdir(parents=True)
    write_json(tenant_keyring, keyring)
    install_publication(destination / "policy-store" / "synthetic-tenant", publication, keyring)
    (destination / "answer.txt").write_text(demo_phrase, encoding="utf-8")
    write_json(destination / "context.json", json.loads(
        (REFUNDS / "clearance-context.json").read_text(encoding="utf-8"),
    ))

    resolved_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    (destination / "README.txt").write_text(
        "Synthetic signed-policy demo. The private signing keys were generated in memory and discarded.\n"
        "This sample is not release-quality evidence and its synthetic reviewer identities are not people.\n\n"
        "CLI walkthrough (run from the repository root):\n"
        f"  uv run --locked grounded check --answer {destination / 'answer.txt'} "
        f"--context {destination / 'context.json'} --active-policy-store "
        f"{destination / 'policy-store' / 'synthetic-tenant'} "
        f"--keyring {destination / 'keyring.json'} --resolved-at {resolved_at}\n\n"
        "Expected report: POLICY_VIOLATION with a CONTRADICTED 14-day clearance claim. The command returns 30 because "
        "the delivery decision remains provisional and fails closed.\n\n"
        "For a tenant API/dashboard walkthrough, configure GROUNDED_POLICY_STORE_DIR to the policy-store "
        "directory and GROUNDED_POLICY_KEYRINGS_DIR to tenant-keyrings, then authenticate as synthetic-tenant. "
        "Keep this "
        "generated directory private; remove it when finished.\n",
        encoding="utf-8",
    )
    return str(destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(".grounded-demo"),
                        help="new output directory (must not already exist)")
    args = parser.parse_args()
    try:
        output = create_demo(args.out)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        parser.error(f"unable to create demo: {error}")
    print(f"Created isolated synthetic signed-policy demo in {output}")
    print(f"Read {Path(output) / 'README.txt'} for the walkthrough.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

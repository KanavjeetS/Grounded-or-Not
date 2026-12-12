"""Trusted active-policy resolution shared by API and MCP guardrails."""

from datetime import datetime, timezone
import re
from pathlib import Path
from typing import Any

from grounded.contracts import ActiveGuardrailRequest, validate_report
from grounded.policy_store import resolve_publication_at
from grounded.serialization import load_json
from grounded.policy import text_paragraphs
from grounded.replay import report_hash
from grounded.verifier import verify

_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


def load_tenant_policy_keyring(directory: Path, tenant_id: str) -> dict[str, Any]:
    """Load one trusted public keyring from a tenant-isolated, read-only root."""
    if not _TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise ValueError("Authenticated tenant identity is invalid.")
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Trusted policy keyring root must be an absolute, non-symlink directory.")
    root = directory.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Trusted policy keyring root must be a directory.")
    tenant_directory = root / tenant_id
    if tenant_directory.is_symlink() or not tenant_directory.is_dir():
        raise FileNotFoundError("No tenant-scoped trusted policy keyring is configured.")
    tenant_root = tenant_directory.resolve(strict=True)
    if not tenant_root.is_relative_to(root):
        raise ValueError("Tenant keyring directory resolves outside its configured root.")
    keyring_path = tenant_root / "keyring.json"
    if not keyring_path.is_file():
        raise FileNotFoundError("No tenant-scoped trusted policy keyring is configured.")
    resolved_path = keyring_path.resolve(strict=True)
    if not resolved_path.is_relative_to(root):
        raise ValueError("Tenant keyring file resolves outside its configured directory.")
    relative_parts = resolved_path.relative_to(root).parts
    if len(relative_parts) < 2 or relative_parts[-2:] != (tenant_id, "keyring.json"):
        raise ValueError("Tenant keyring file does not resolve to the authenticated tenant's keyring.")
    keyring = load_json(resolved_path.read_bytes())
    if not isinstance(keyring, dict):
        raise ValueError("Trusted tenant keyring must be a JSON object.")
    return keyring


def verify_active_publication(
    policy_root: Path,
    keyring: dict[str, Any],
    answer: str,
    question: str = "",
    *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, str]] | None = None,
    use_tier_a: bool = False,
) -> dict[str, Any]:
    """Resolve and verify the signed publication active now, then run the core verifier."""
    timestamp = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    resolved = resolve_publication_at(policy_root, timestamp, keyring)
    return verify_resolved_publication(
        resolved, answer, question, customer_context=customer_context,
        conversation=conversation, use_tier_a=use_tier_a,
    )


def verify_resolved_publication(
    resolved: dict[str, Any],
    answer: str,
    question: str = "",
    *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, str]] | None = None,
    use_tier_a: bool = False,
) -> dict[str, Any]:
    """Verify an already signature-checked publication resolution."""
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        raise ValueError("The active policy store returned an invalid publication.")
    snapshot = publication.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("clauses"), list):
        raise ValueError("The active signed publication has no valid clause list.")
    documents: list[str] = []
    policy_clause_ids: list[str] = []
    for clause in snapshot["clauses"]:
        if not isinstance(clause, dict) or not isinstance(clause.get("text"), str) or not clause["text"].strip():
            raise ValueError("The active signed publication contains a malformed clause.")
        clause_id = clause.get("clause_id")
        if not isinstance(clause_id, str) or not clause_id.strip():
            raise ValueError("The active signed publication contains a clause without a stable ID.")
        paragraphs = text_paragraphs(clause["text"])
        if not paragraphs:
            raise ValueError("The active signed publication contains an empty clause.")
        for paragraph in paragraphs:
            documents.append(paragraph["text"])
            policy_clause_ids.append(clause_id)
    if not documents:
        raise ValueError("The active signed publication contains no policy clauses.")
    report = validate_report(verify(
        answer, "\n\n".join(documents), question,
        customer_context=customer_context, conversation=conversation, use_tier_a=use_tier_a,
        policy_clause_ids=policy_clause_ids,
    )).model_dump(mode="json")
    publication_hash = publication.get("publication_hash")
    snapshot_id = snapshot.get("snapshot_id")
    if not isinstance(publication_hash, str) or not isinstance(snapshot_id, str):
        raise ValueError("The active signed publication is missing its identity fields.")
    return {
        "schema_version": "0.1",
        "resolved_at": resolved.get("resolved_at"),
        "publication_hash": publication_hash,
        "snapshot_id": snapshot_id,
        "report": report,
    }


def replay_resolved_publication(
    report: dict[str, Any],
    resolved: dict[str, Any],
    answer: str,
    question: str = "",
    *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, str]] | None = None,
    use_tier_a: bool | None = None,
) -> dict[str, Any]:
    """Re-run a report using the historically resolved, signature-checked publication."""
    report = validate_report(report).model_dump(mode="json")
    inputs = ActiveGuardrailRequest.model_validate({
        "answer": answer, "question": question, "customer_context": customer_context,
        "conversation": conversation, "use_tier_a_decomposer": use_tier_a,
    })
    expected = report.get("provenance", {}).get("report_hash") if isinstance(report, dict) else None
    if not isinstance(expected, str) or report_hash(report) != expected:
        raise ValueError("Report hash is missing or does not match its content.")
    from grounded.verifier import PIPELINE_VERSION

    if report.get("provenance", {}).get("pipeline") != PIPELINE_VERSION:
        raise RuntimeError("The report's pipeline version is unavailable in this installation.")
    models = report.get("provenance", {}).get("models")
    replay_tier_a = ("tier_a_decomposer" in models if isinstance(models, dict) else False)
    if use_tier_a is not None and use_tier_a != replay_tier_a:
        raise ValueError("Replay request parser mode does not match the report provenance.")
    verified = verify_resolved_publication(
        resolved, inputs.answer, inputs.question, customer_context=inputs.customer_context,
        conversation=([turn.model_dump() for turn in inputs.conversation]
                      if inputs.conversation else None),
        use_tier_a=replay_tier_a,
    )
    actual = verified["report"]["provenance"]["report_hash"]
    return {
        "schema_version": "0.1", "expected_hash": expected, "actual_hash": actual,
        "matched": expected == actual, "pipeline": PIPELINE_VERSION,
        "scope": "historical_signed_publication", "degraded": report["provenance"]["degraded"],
        "replica_guarantee_verified": False,
        "resolved_at": verified["resolved_at"], "publication_hash": verified["publication_hash"],
        "snapshot_id": verified["snapshot_id"],
    }

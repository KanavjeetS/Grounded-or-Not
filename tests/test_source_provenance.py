"""Source connector provenance stays valid across compile entry points."""

from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from grounded.policy import compile_text_policies, validate_draft_snapshot


@pytest.mark.parametrize(
    ("connector_type", "connector_fields", "object_fields"),
    [
        ("s3", {"bucket": "policy-bucket", "prefix": "policies/"}, {"etag": None}),
        ("zendesk", {"subdomain": "acme", "locale": "en-us"},
         {"external_id": "42", "updated_at": "2026-01-01T00:00:00Z"}),
        ("freshdesk", {"subdomain": "acme"},
         {"external_id": "42", "updated_at": "2026-01-01T00:00:00Z", "category_id": 7, "folder_id": 9}),
        ("intercom", {"api_version": "2.18"},
         {"external_id": "42", "updated_at": "2026-01-01T00:00:00Z", "parent_ids": [7, 9]}),
        ("dashboard_upload", {}, {"original_name": "policy.txt"}),
    ],
)
def test_connector_source_snapshots_validate(
    tmp_path: Path, connector_type: str, connector_fields: dict[str, Any], object_fields: dict[str, Any],
) -> None:
    source_dir = tmp_path / connector_type
    source_dir.mkdir()
    policy_path = source_dir / "policy.txt"
    content = b"Refunds are available within 14 days."
    policy_path.write_bytes(content)
    source_object = {
        "document_id": "policy.txt",
        "source_sha256": sha256(content).hexdigest(),
        "size_bytes": len(content),
        **object_fields,
    }
    connector = {
        "type": connector_type,
        **connector_fields,
        "objects": [source_object],
    }

    snapshot = compile_text_policies(source_dir, include_pdf=True, source_connector=connector)

    assert validate_draft_snapshot(snapshot) == snapshot


def test_connector_snapshot_rejects_provider_metadata_mismatch(tmp_path: Path) -> None:
    source_dir = tmp_path / "policies"
    source_dir.mkdir()
    policy_path = source_dir / "policy.txt"
    content = b"Refunds are available within 14 days."
    policy_path.write_bytes(content)
    connector = {
        "type": "freshdesk",
        "subdomain": "acme",
        "objects": [{
            "document_id": "policy.txt",
            "external_id": "42",
            "source_sha256": sha256(content).hexdigest(),
            "size_bytes": len(content),
            "updated_at": "2026-01-01T00:00:00Z",
            "category_id": True,
            "folder_id": 9,
        }],
    }

    snapshot = compile_text_policies(source_dir, include_pdf=True, source_connector=connector)
    with pytest.raises(ValueError, match="source connector object provenance"):
        validate_draft_snapshot(snapshot)

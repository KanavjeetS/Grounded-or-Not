import io
from datetime import datetime, timedelta, timezone

import pytest

from grounded import remote_backup


def test_s3_uri_rejects_ambiguous_or_credential_bearing_locations():
    assert remote_backup.parse_s3_uri("s3://bucket/path/", prefix=True) == ("bucket", "path/")
    with pytest.raises(ValueError):
        remote_backup.parse_s3_uri("https://bucket/path")
    with pytest.raises(ValueError):
        remote_backup.parse_s3_uri("s3://user:secret@bucket/path")
    with pytest.raises(ValueError):
        remote_backup.parse_s3_uri("s3://bucket/path?download=1")


def test_remote_backup_is_content_addressed_and_downloaded_as_bytes(monkeypatch):
    payload = b'{"backup_hash":"sha256:' + b"a" * 64 + b'"}'
    backup = {"backup_hash": "sha256:" + "a" * 64}

    class Client:
        object = None
        put_args = None

        def put_object(self, **kwargs):
            self.put_args = kwargs
            self.object = kwargs["Body"]

        def get_object(self, **kwargs):
            return {"ContentLength": len(self.object), "Body": io.BytesIO(self.object)}

    client = Client()
    monkeypatch.setattr(remote_backup, "_client", lambda: client)
    uri = remote_backup.upload_policy_backup("s3://bucket/policies/", backup, payload)

    assert uri == "s3://bucket/policies/policy-store-" + "a" * 64 + ".json"
    assert client.put_args["IfNoneMatch"] == "*"
    assert client.put_args["ServerSideEncryption"] == "AES256"
    assert remote_backup.download_policy_backup(uri) == payload


def test_remote_backup_download_enforces_size_limit(monkeypatch):
    class Client:
        def get_object(self, **kwargs):
            return {"ContentLength": 4, "Body": io.BytesIO(b"data")}

    monkeypatch.setattr(remote_backup, "_client", lambda: Client())
    with pytest.raises(ValueError, match="download limit"):
        remote_backup.download_policy_backup("s3://bucket/path/backup.json", max_bytes=3)


def test_hold_audit_export_requires_and_verifies_object_lock(monkeypatch):
    payload = b'{"schema_version":"0.1","count":1}'
    page = {"count": 1, "events": [{"digest": "sha256:" + "a" * 64}]}
    monkeypatch.setenv("GROUNDED_BACKUP_S3_REQUIRE_OBJECT_LOCK", "true")

    class Client:
        def get_object_lock_configuration(self, **_kwargs):
            return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", "Rule": {
                "DefaultRetention": {"Mode": "COMPLIANCE", "Days": 90},
            }}}

        def put_object(self, **_kwargs):
            pass

        def get_object_retention(self, **_kwargs):
            return {"Retention": {"Mode": "COMPLIANCE", "RetainUntilDate": datetime.now(timezone.utc) + timedelta(days=90)}}

    monkeypatch.setattr(remote_backup, "_client", lambda: Client())
    uri = remote_backup.upload_impact_review_hold_audit("s3://bucket/audit/", page, payload)
    assert uri.startswith("s3://bucket/audit/impact-review-hold-audit-")
    retention_uri = remote_backup.upload_impact_review_retention_audit("s3://bucket/audit/", page, payload)
    assert retention_uri.startswith("s3://bucket/audit/impact-review-retention-audit-")

    monkeypatch.setenv("GROUNDED_BACKUP_S3_REQUIRE_OBJECT_LOCK", "false")
    with pytest.raises(ValueError, match="OBJECT_LOCK=true"):
        remote_backup.upload_impact_review_hold_audit("s3://bucket/audit/", page, payload)

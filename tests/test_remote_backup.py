import io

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

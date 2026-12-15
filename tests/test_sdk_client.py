from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from typing import Any

import httpx
import pytest

from grounded.client import (
    AsyncGroundedClient,
    GroundedAPIError,
    GroundedClient,
    GroundedProtocolError,
    GroundedTransportError,
)


def sample_report() -> dict[str, Any]:
    return json.loads(files("grounded").joinpath("sample_report.json").read_text(encoding="utf-8"))


def test_sync_sdk_sends_validated_request_and_parses_shared_report() -> None:
    report = sample_report()
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json=report)

    with GroundedClient("https://example.test/gateway", transport=httpx.MockTransport(handle)) as client:
        result = client.verify({"answer": "Refunds are reviewed in 14 days.", "policy_set": "Refunds are reviewed in 14 days."})

    assert result.report_id == report["report_id"]
    assert received[0].url.path == "/gateway/v1/verify"
    assert json.loads(received[0].content)["answer"] == "Refunds are reviewed in 14 days."


def test_sync_sdk_retention_delete_validates_cutoff_and_bounded_response() -> None:
    before = datetime(2000, 1, 1, tzinfo=timezone.utc)
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json={
            "schema_version": "0.1", "cutoff": "2000-01-01T00:00:00Z", "deleted": 2, "audit_recorded": True,
        })

    with GroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
        result = client.delete_impact_reviews_before(before, limit=2)
        with pytest.raises(ValueError, match="past"):
            client.delete_impact_reviews_before(datetime.now(timezone.utc) + timedelta(seconds=1))
        with pytest.raises(ValueError, match="timezone-aware"):
            client.delete_impact_reviews_before(datetime(2000, 1, 1))

    assert result["deleted"] == 2
    assert received[0].method == "DELETE"
    assert received[0].url.path == "/v1/impact-reviews"
    assert received[0].url.params["limit"] == "2"
    assert received[0].url.params["before"] == "2000-01-01T00:00:00.000000Z"


def test_sync_sdk_creates_and_verifies_claim_binding_inclusion_proof() -> None:
    publication = {"publication_hash": "sha256:" + "1" * 64, "merkle_root": "sha256:" + "2" * 64}
    keyring = {"reviewers": {}}
    proof = {"kind": "claim_binding", "item_id": "refund-v1"}
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        if request.url.path.endswith("/proof/verify"):
            return httpx.Response(200, json={
                "valid": True, "publication_hash": publication["publication_hash"],
                "merkle_root": publication["merkle_root"], "kind": proof["kind"], "item_id": proof["item_id"],
            })
        return httpx.Response(200, json={
            "schema_version": "0.1", "publication_hash": publication["publication_hash"],
            "bundle_hash": "sha256:" + "3" * 64, "merkle_root": publication["merkle_root"], "proof": proof,
        })

    with GroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
        result = client.create_policy_publication_proof(publication, keyring, "claim_binding", "refund-v1")

    assert result["proof"] == proof
    assert [request.url.path for request in received] == [
        "/v1/policy-publication/proof", "/v1/policy-publication/proof/verify",
    ]
    assert json.loads(received[0].content)["kind"] == "claim_binding"


def test_sync_sdk_adjusts_policy_clause_span_and_validates_payload() -> None:
    snapshot = {"snapshot_id": "sha256:" + "1" * 64, "clauses": [{"clause_id": "c1"}]}
    rules = {"rules": []}
    response_body = {"snapshot": snapshot, "rules": rules}
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json=response_body)

    with GroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
        result = client.adjust_policy_clause_span(snapshot, rules, "c1", 2, 8)
        with pytest.raises(ValueError, match="integer offsets"):
            client.adjust_policy_clause_span(snapshot, rules, "c1", True, 8)

    assert result == response_body
    assert received[0].url.path == "/v1/policy-clause-span"
    assert json.loads(received[0].content) == {
        "snapshot": snapshot, "rules": rules, "clause_id": "c1", "start": 2, "end": 8,
    }


def test_sync_sdk_exports_and_stages_a_policy_store_backup() -> None:
    keyring = {"reviewers": {}}
    backup = {"schema_version": "0.1", "backup_hash": "sha256:" + "1" * 64, "events": [], "publications": []}
    restored = {"schema_version": "0.1", "restored": True, "configured_store_dir": "/recovery", "restart_required": True}
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json=backup if request.url.path.endswith("/backup") else restored)

    with GroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
        assert client.backup_policy_store(keyring) == backup
        assert client.restore_policy_store(backup, keyring, idempotency_key="restore-test") == restored

    assert [request.url.path for request in received] == ["/v1/policy-store/backup", "/v1/policy-store/restore"]
    assert json.loads(received[1].content) == {"backup": backup, "keyring": keyring}
    assert received[1].headers["Idempotency-Key"] == "restore-test"


def test_sdk_rejects_invalid_requests_before_network_io() -> None:
    client = GroundedClient("https://example.test", transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request")))
    try:
        with pytest.raises(ValueError, match="answer"):
            client.verify({"policy_set": "A policy."})
    finally:
        client.close()


def test_sync_sdk_surfaces_api_status_detail_and_request_id() -> None:
    client = GroundedClient(
        "https://example.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(
            422, json={"detail": "answer is required"}, headers={"x-request-id": "req-123"}
        )),
    )
    try:
        with pytest.raises(GroundedAPIError, match="HTTP 422") as error:
            client.verify({"answer": "A claim.", "policy_set": "A policy."})
    finally:
        client.close()
    assert error.value.status_code == 422
    assert error.value.detail == "answer is required"
    assert error.value.request_id == "req-123"


def test_sdk_rejects_invalid_report_contract() -> None:
    client = GroundedClient("https://example.test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"bad": True})))
    try:
        with pytest.raises(GroundedProtocolError, match="invalid verification report"):
            client.verify({"answer": "A claim.", "policy_set": "A policy."})
    finally:
        client.close()


def test_sdk_wraps_transport_failures() -> None:
    client = GroundedClient(
        "https://example.test",
        transport=httpx.MockTransport(lambda _: (_ for _ in ()).throw(httpx.ConnectError("offline"))),
    )
    try:
        with pytest.raises(GroundedTransportError, match="offline"):
            client.verify({"answer": "A claim.", "policy_set": "A policy."})
    finally:
        client.close()


def test_async_sdk_verifies_and_reports_readiness() -> None:
    report = sample_report()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health/ready":
            return httpx.Response(200, json={"status": "ready", "production_ready": False})
        if request.url.path == "/health/live":
            return httpx.Response(200, json={"status": "alive", "service": "grounded-local-api"})
        return httpx.Response(200, json=report)

    async def run() -> None:
        async with AsyncGroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
            result = await client.verify({"answer": "A claim.", "policy_set": "A policy."})
            readiness = await client.health_ready()
            liveness = await client.health_live()
        assert result.report_id == report["report_id"]
        assert readiness["status"] == "ready"
        assert readiness["production_ready"] is False
        assert liveness == {"status": "alive", "service": "grounded-local-api"}

    asyncio.run(run())


def test_async_sdk_creates_and_verifies_claim_binding_inclusion_proof() -> None:
    publication = {"publication_hash": "sha256:" + "1" * 64, "merkle_root": "sha256:" + "2" * 64}
    proof = {"kind": "claim_binding", "item_id": "refund-v1"}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/proof/verify"):
            return httpx.Response(200, json={
                "valid": True, "publication_hash": publication["publication_hash"],
                "merkle_root": publication["merkle_root"], "kind": proof["kind"], "item_id": proof["item_id"],
            })
        return httpx.Response(200, json={
            "schema_version": "0.1", "publication_hash": publication["publication_hash"],
            "bundle_hash": "sha256:" + "3" * 64, "merkle_root": publication["merkle_root"], "proof": proof,
        })

    async def run() -> None:
        async with AsyncGroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
            result = await client.create_policy_publication_proof(
                publication, {"reviewers": {}}, "claim_binding", "refund-v1",
            )
        assert result["proof"] == proof

    asyncio.run(run())


def test_async_sdk_adjusts_policy_clause_span() -> None:
    snapshot = {"snapshot_id": "sha256:" + "1" * 64, "clauses": [{"clause_id": "c1"}]}
    rules = {"rules": []}
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json={"snapshot": snapshot, "rules": rules})

    async def run() -> None:
        async with AsyncGroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
            assert await client.adjust_policy_clause_span(snapshot, rules, "c1", 1, 5) == {
                "snapshot": snapshot, "rules": rules,
            }

    asyncio.run(run())
    assert received[0].url.path == "/v1/policy-clause-span"


def test_async_sdk_exports_and_stages_a_policy_store_backup() -> None:
    keyring = {"reviewers": {}}
    backup = {"schema_version": "0.1", "backup_hash": "sha256:" + "1" * 64, "events": [], "publications": []}
    restored = {"schema_version": "0.1", "restored": True, "configured_store_dir": "/recovery", "restart_required": True}
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(200, json=backup if request.url.path.endswith("/backup") else restored)

    async def run() -> None:
        async with AsyncGroundedClient("https://example.test", transport=httpx.MockTransport(handle)) as client:
            assert await client.backup_policy_store(keyring) == backup
            assert await client.restore_policy_store(backup, keyring, idempotency_key="restore-test") == restored

    asyncio.run(run())
    assert [request.url.path for request in received] == ["/v1/policy-store/backup", "/v1/policy-store/restore"]
    assert json.loads(received[1].content) == {"backup": backup, "keyring": keyring}
    assert received[1].headers["Idempotency-Key"] == "restore-test"


def test_sync_sdk_validates_liveness_document() -> None:
    client = GroundedClient(
        "https://example.test",
        transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json={"status": "alive", "service": "grounded-local-api"}
        ) if request.url.path == "/health/live" else pytest.fail("unexpected request")),
    )
    try:
        assert client.health_live() == {"status": "alive", "service": "grounded-local-api"}
    finally:
        client.close()


def test_sdk_rejects_malformed_liveness_document() -> None:
    client = GroundedClient("https://example.test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "alive"})))
    try:
        with pytest.raises(GroundedProtocolError, match="liveness response"):
            client.health_live()
    finally:
        client.close()

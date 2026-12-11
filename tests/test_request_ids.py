from __future__ import annotations

import re

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from grounded.api import app
from grounded.request_ids import RequestIDMiddleware


def test_api_echoes_safe_caller_request_ids_on_success() -> None:
    request_id = "workflow.17:verify-2"
    response = TestClient(app).get("/health/live", headers={"x-request-id": request_id})

    assert response.status_code == 200
    assert response.headers["x-request-id"] == request_id


def test_api_generates_safe_request_ids_for_missing_or_invalid_ids() -> None:
    client = TestClient(app)
    missing_id = client.get("/health/live")
    invalid_id = client.post(
        "/v1/verify",
        content="{}",
        headers={"content-type": "application/json", "x-request-id": "bad request id"},
    )

    assert missing_id.status_code == 200
    assert invalid_id.status_code == 422
    for response in (missing_id, invalid_id):
        request_id = response.headers["x-request-id"]
        assert re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id)
    assert invalid_id.headers["x-request-id"] != "bad request id"


def test_middleware_sets_request_state_and_overrides_existing_response_header() -> None:
    test_app = FastAPI()
    test_app.add_middleware(RequestIDMiddleware)

    @test_app.get("/correlation")
    async def correlation(request: Request) -> JSONResponse:
        return JSONResponse(
            {"request_id": request.state.request_id},
            headers={"x-request-id": "stale"},
        )

    request_id = "trace.abc-123"
    response = TestClient(test_app).get("/correlation", headers={"x-request-id": request_id})

    assert response.status_code == 200
    assert response.json() == {"request_id": request_id}
    assert response.headers["x-request-id"] == request_id

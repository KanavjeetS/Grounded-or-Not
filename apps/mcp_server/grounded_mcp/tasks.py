"""MCP Tasks extension backed by the API's durable verification batches."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
import json
import os
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from mcp.server.context import CallNext, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CallToolRequestParams, RequestParams
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from grounded.serialization import load_json


TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
_API_TIMEOUT_SECONDS = 15
_MAX_API_RESPONSE_BYTES = 8 * 1024 * 1024
_TASK_ID_PATTERN = r"^[0-9a-f]{32}$"
_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=100_000)
    question: str = Field(default="", max_length=100_000)
    customer_context: dict[str, Any] | None = None
    conversation: list[dict[str, str]] | None = None
    use_tier_a_decomposer: bool = Field(default=False, strict=True)


class BatchVerificationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests: list[BatchRequest] = Field(min_length=1, max_length=100)


class TaskParams(RequestParams):
    task_id: str = Field(pattern=_TASK_ID_PATTERN)


class UpdateTaskParams(TaskParams):
    input_responses: dict[str, Any] = Field(default_factory=dict)


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request: Request, file_pointer: Any, code: int, message: str,
                         headers: Any, new_url: str) -> None:
        del request, file_pointer, code, message, headers, new_url
        return None


def _api_url() -> str:
    configured = os.environ.get("GROUNDED_MCP_API_URL", "http://api:18091").strip()
    try:
        parsed = urlsplit(configured)
        host = parsed.hostname
        _ = parsed.port
    except ValueError as error:
        raise RuntimeError("GROUNDED_MCP_API_URL must be an absolute HTTP(S) API URL.") from error
    if (parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise RuntimeError("GROUNDED_MCP_API_URL must be an absolute HTTP(S) API URL without credentials or query parameters.")
    return configured.rstrip("/")


def _api_request(token: str, method: str, path: str, *, payload: bytes | None = None,
                 content_type: str = "application/json") -> dict[str, Any]:
    request = Request(
        f"{_api_url()}{path}",
        data=payload,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": content_type},
        method=method,
    )
    try:
        with build_opener(_RejectRedirects).open(request, timeout=_API_TIMEOUT_SECONDS) as response:
            raw = response.read(_MAX_API_RESPONSE_BYTES + 1)
    except HTTPError as error:
        raise ValueError(f"The verification API rejected the MCP batch request (HTTP {error.code}).") from error
    except (URLError, TimeoutError, OSError, ValueError) as error:
        if isinstance(error, ValueError) and str(error).startswith("The verification API"):
            raise
        raise ValueError("The verification API is unavailable for this MCP batch request.") from error
    if len(raw) > _MAX_API_RESPONSE_BYTES:
        raise ValueError("The verification API response exceeded the MCP task response limit.")
    document = load_json(raw)
    if not isinstance(document, dict):
        raise ValueError("The verification API returned an invalid MCP batch response.")
    return document


def _token() -> str:
    token = get_access_token()
    if token is None or "verification:run" not in token.scopes:
        raise ValueError("This MCP batch operation requires the verification:run scope.")
    return token.token


def _client_supports_tasks(params: CallToolRequestParams) -> bool:
    metadata = params.meta
    capabilities = metadata.get(CLIENT_CAPABILITIES_META_KEY) if isinstance(metadata, Mapping) else None
    extensions = capabilities.get("extensions") if isinstance(capabilities, Mapping) else None
    return isinstance(extensions, Mapping) and TASKS_EXTENSION in extensions


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _task_ttl_ms() -> int:
    raw = os.environ.get("GROUNDED_BATCH_RETENTION_DAYS", "14").strip()
    try:
        days = int(raw)
    except ValueError as error:
        raise RuntimeError("GROUNDED_BATCH_RETENTION_DAYS must be between 1 and 365.") from error
    if not 1 <= days <= 365:
        raise RuntimeError("GROUNDED_BATCH_RETENTION_DAYS must be between 1 and 365.")
    return days * 24 * 60 * 60 * 1000


def _batch_summary(batch: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("batch_id", "status", "total", "succeeded", "failed", "pending", "running", "completed_at")
    return {key: batch.get(key) for key in keys}


def fetch_batch_results(token: str, batch_id: str, *, limit: int, offset: int) -> dict[str, Any]:
    query = urlencode({"limit": limit, "offset": offset})
    return _api_request(token, "GET", f"/v1/batches/{batch_id}/items?{query}")


def _task_from_batch(task_id: str, batch: Mapping[str, Any], *, include_result: bool) -> dict[str, Any]:
    batch_status = batch.get("status")
    if batch.get("cancel_requested"):
        status_message = "Cancellation requested; waiting for the current verification item."
    else:
        status_message = f"Batch verification is {str(batch_status).replace('_', ' ')}."
    status = "working"
    if batch_status == "cancelled":
        status = "cancelled"
    elif batch_status in {"succeeded", "completed_with_errors"}:
        status = "completed"
    task: dict[str, Any] = {
        "resultType": "complete",
        "taskId": task_id,
        "status": status,
        "statusMessage": status_message,
        "createdAt": batch.get("created_at") or _now(),
        "lastUpdatedAt": batch.get("updated_at") or _now(),
        "ttlMs": _task_ttl_ms(),
        "pollIntervalMs": 2500,
    }
    if include_result and status == "completed":
        summary = _batch_summary(batch)
        task["result"] = {
            "content": [{"type": "text", "text": json.dumps(summary, separators=(",", ":"))}],
            "structuredContent": summary,
            "isError": batch_status == "completed_with_errors",
            "resultType": "complete",
        }
    return task


def _not_supported_result() -> dict[str, Any]:
    return {
        "content": [{
            "type": "text",
            "text": "verify_batch requires a client that declares the io.modelcontextprotocol/tasks extension.",
        }],
        "isError": True,
        "resultType": "complete",
    }


class BatchTasksExtension(Extension):
    """Turn MCP batch verification calls into durable, pollable API tasks."""

    identifier = TASKS_EXTENSION

    def methods(self) -> tuple[MethodBinding, ...]:
        return (
            MethodBinding("tasks/get", TaskParams, self._get_task, frozenset({"2026-07-28"})),
            MethodBinding("tasks/cancel", TaskParams, self._cancel_task, frozenset({"2026-07-28"})),
            MethodBinding("tasks/update", UpdateTaskParams, self._update_task, frozenset({"2026-07-28"})),
        )

    async def intercept_tool_call(self, params: CallToolRequestParams,
                                  ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> Any:
        if params.name != "verify_batch":
            return await call_next(ctx)
        if not _client_supports_tasks(params):
            return _not_supported_result()
        try:
            try:
                batch_input = BatchVerificationInput.model_validate(params.arguments or {})
            except ValidationError:
                return {
                    "content": [{"type": "text", "text": "The batch request does not match the verification schema."}],
                    "isError": True,
                    "resultType": "complete",
                }
            token = _token()
            self._authenticated_tenant()
            policy = self._active_policy()
            policy_text = "\n\n".join(
                f"## {clause.get('clause_id', f'clause-{index + 1}')}\n{clause['text']}"
                for index, clause in enumerate(policy)
            )
            lines = []
            for item in batch_input.requests:
                lines.append(json.dumps({
                    "answer": item.answer,
                    "policy_set": policy_text,
                    "question": item.question,
                    "customer_context": item.customer_context,
                    "conversation": item.conversation,
                    "use_tier_a_decomposer": item.use_tier_a_decomposer,
                }, ensure_ascii=False, separators=(",", ":")))
            boundary = f"grounded-{uuid4().hex}"
            file_data = ("\n".join(lines) + "\n").encode("utf-8")
            payload = (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"requests.jsonl\"\r\n"
                "Content-Type: application/x-ndjson\r\n\r\n"
            ).encode("ascii") + file_data + f"\r\n--{boundary}--\r\n".encode("ascii")
            batch = await asyncio.to_thread(
                _api_request, token, "POST", "/v1/batches", payload=payload,
                content_type=f"multipart/form-data; boundary={boundary}",
            )
            task_id = batch.get("batch_id")
            if not isinstance(task_id, str) or not re.fullmatch(_TASK_ID_PATTERN, task_id):
                raise ValueError("The verification API did not return a durable batch ID.")
            return {
                "resultType": "task",
                "taskId": task_id,
                "status": "working",
                "statusMessage": "Batch queued for verification.",
                "createdAt": batch.get("created_at") or _now(),
                "lastUpdatedAt": batch.get("updated_at") or _now(),
                "ttlMs": _task_ttl_ms(),
                "pollIntervalMs": 2500,
            }
        except (ValueError, RuntimeError, OSError) as error:
            return {
                "content": [{"type": "text", "text": str(error)}],
                "isError": True,
                "resultType": "complete",
            }

    @staticmethod
    def _authenticated_tenant() -> str:
        token = get_access_token()
        claims = token.claims if token is not None and isinstance(token.claims, dict) else {}
        tenant_id = claims.get("tenant_id")
        if not isinstance(tenant_id, str) or not _TENANT_ID_PATTERN.fullmatch(tenant_id):
            raise ValueError("The authenticated MCP token has no tenant identity.")
        return tenant_id

    @staticmethod
    def _active_policy() -> list[dict[str, Any]]:
        from grounded_mcp.server import _current_timestamp, _resolve_publication

        publication = _resolve_publication(_current_timestamp())["publication"]
        clauses = publication["snapshot"]["clauses"]
        if not isinstance(clauses, list) or not clauses:
            raise ValueError("The active signed publication contains no policy clauses.")
        documents: list[dict[str, Any]] = []
        for clause in clauses:
            if (not isinstance(clause, dict) or not isinstance(clause.get("text"), str)
                    or not clause["text"].strip()):
                raise ValueError("The active signed publication contains a malformed policy clause.")
            documents.append(clause)
        return documents

    async def _get_task(self, ctx: ServerRequestContext[Any, Any], params: TaskParams) -> dict[str, Any]:
        del ctx
        batch = await asyncio.to_thread(
            _api_request, _token(), "GET", f"/v1/batches/{params.task_id}",
        )
        return _task_from_batch(params.task_id, batch, include_result=True)

    async def _cancel_task(self, ctx: ServerRequestContext[Any, Any], params: TaskParams) -> dict[str, Any]:
        del ctx
        await asyncio.to_thread(
            _api_request, _token(), "POST", f"/v1/batches/{params.task_id}/cancel",
        )
        return {"resultType": "complete"}

    async def _update_task(self, ctx: ServerRequestContext[Any, Any], params: UpdateTaskParams) -> dict[str, Any]:
        del ctx
        await asyncio.to_thread(_api_request, _token(), "GET", f"/v1/batches/{params.task_id}")
        return {"resultType": "complete"}

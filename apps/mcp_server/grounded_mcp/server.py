"""Stateless, OAuth-protected MCP tools backed by the Grounded core."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from grounded.contracts import validate_report
from grounded.claim_reasoning import diagnose_claim
from grounded.oidc_auth import InvalidOIDCToken, OIDCProviderUnavailable, configured_oidc_authenticator
from grounded.policy_store import resolve_publication_at
from grounded.published_claim_diagnostic import diagnose_published_phrase_at
from grounded.serialization import load_json
from grounded.telemetry import configure_telemetry, end_request_span, record_http_metrics, start_request_span
from grounded.verifier import verify
from grounded_mcp.tasks import BatchRequest, BatchTasksExtension, fetch_batch_results

logger = logging.getLogger("grounded_mcp")
_TENANT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class MCPRequestTelemetryMiddleware:
    """Trace MCP HTTP requests without recording paths, arguments, or policy content."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        raw_method = scope.get("method", "GET")
        method = raw_method if raw_method in {"GET", "POST", "DELETE", "OPTIONS"} else "OTHER"
        headers = scope.get("headers", [])
        traceparent = next((value.decode("ascii", "ignore") for key, value in headers if key.lower() == b"traceparent"), None)
        application = scope.get("app")
        state = getattr(application, "state", None)
        tracer = getattr(state, "grounded_tracer", None)
        span, token = start_request_span(tracer, method, "/mcp", None, traceparent)
        counter = getattr(state, "grounded_request_counter", None)
        duration = getattr(state, "grounded_request_duration", None)
        status_code: int | None = None
        started_at = perf_counter()

        async def send_with_status(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        except Exception:
            status_code = 500
            raise
        finally:
            end_request_span(span, token, status_code)
            record_http_metrics(counter, duration, method, "/mcp", status_code, perf_counter() - started_at)


class VerificationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=100_000)
    question: str = Field(default="", max_length=100_000)
    customer_context: dict[str, Any] | None = None
    conversation: list[dict[str, str]] | None = None
    use_tier_a_decomposer: bool = False


class ClaimDiagnosticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timestamp: str = Field(min_length=1, max_length=40)
    claim: dict[str, Any]
    registry: dict[str, Any]
    customer_context: dict[str, Any] | None = None


class ApprovedPhraseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timestamp: str = Field(min_length=1, max_length=40)
    answer: str = Field(min_length=1, max_length=100_000)
    customer_context: dict[str, Any] | None = None


class GroundedOIDCTokenVerifier(TokenVerifier):
    """Adapt the API's existing issuer, audience, tenant and scope checks to MCP OAuth."""

    def __init__(self, authenticator: Any) -> None:
        self.authenticator = authenticator

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            identity = await self.authenticator.authenticate(token)
        except InvalidOIDCToken:
            return None
        except OIDCProviderUnavailable:
            logger.exception("Grounded MCP OIDC verification service is unavailable.")
            raise
        return AccessToken(
            token=token,
            client_id=identity.key_id,
            scopes=sorted(identity.scopes),
            resource=self.authenticator.audience,
            subject=identity.key_id,
            claims={"tenant_id": identity.tenant_id, "key_id": identity.key_id},
        )


def _required_scope(scope: str) -> AccessToken:
    token = get_access_token()
    if token is None:
        raise ValueError("An authenticated OAuth request is required.")
    if scope not in token.scopes:
        raise ValueError(f"This MCP tool requires the {scope!r} scope.")
    _tenant_id(token)
    return token


def _tenant_id(token: AccessToken) -> str:
    claims = token.claims if isinstance(token.claims, dict) else {}
    tenant_id = claims.get("tenant_id")
    if not isinstance(tenant_id, str) or not _TENANT_ID.fullmatch(tenant_id):
        raise ValueError("The authenticated token has no valid tenant identity.")
    return tenant_id


def _tenant_directory(environment_name: str, tenant_id: str) -> Path:
    configured = os.environ.get(environment_name, "").strip()
    if not configured:
        raise RuntimeError(f"{environment_name} is required for this MCP tool.")
    base = Path(configured).expanduser()
    if not base.is_absolute() or base.is_symlink():
        raise RuntimeError(f"{environment_name} must be an absolute, non-symlink directory.")
    resolved_base = base.resolve(strict=True)
    if not resolved_base.is_dir():
        raise RuntimeError(f"{environment_name} must name a directory.")
    candidate = resolved_base / tenant_id
    if candidate.is_symlink() or not candidate.is_dir():
        raise FileNotFoundError("No tenant-scoped policy data is available.")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(resolved_base):
        raise RuntimeError("Tenant data resolves outside the configured directory.")
    return resolved


def _trusted_keyring(tenant_id: str) -> dict[str, Any]:
    directory = _tenant_directory("GROUNDED_POLICY_KEYRINGS_DIR", tenant_id)
    keyring_path = directory / "keyring.json"
    if keyring_path.is_symlink() or not keyring_path.is_file():
        raise FileNotFoundError("No trusted policy keyring is configured for this tenant.")
    resolved_path = keyring_path.resolve(strict=True)
    if not resolved_path.is_relative_to(directory):
        raise RuntimeError("Tenant keyring resolves outside its configured directory.")
    keyring = load_json(resolved_path.read_bytes())
    if not isinstance(keyring, dict):
        raise ValueError("The configured tenant keyring must be a JSON object.")
    return keyring


def _resolve_publication(timestamp: str) -> dict[str, Any]:
    token = _required_scope("policy:read")
    tenant_id = _tenant_id(token)
    policy_root = _tenant_directory("GROUNDED_POLICY_STORE_DIR", tenant_id)
    keyring = _trusted_keyring(tenant_id)
    try:
        resolved = resolve_publication_at(policy_root, timestamp, keyring)
    except (OSError, ValueError, KeyError, TypeError) as error:
        logger.warning("Tenant policy resolution failed.", exc_info=error)
        raise ValueError("No verified policy publication could be resolved for this tenant and time.") from error
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        raise ValueError("The policy store returned an invalid publication.")
    snapshot = publication.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("clauses"), list):
        raise ValueError("The verified publication has no clause index.")
    return {"resolved": resolved, "publication": publication, "snapshot": snapshot}


def _current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def create_server() -> MCPServer:
    authenticator = configured_oidc_authenticator(
        audience_override=os.environ.get("GROUNDED_MCP_OIDC_AUDIENCE", "").strip() or None,
    )
    if authenticator is None:
        raise RuntimeError("Configure the GROUNDED_OIDC_* settings before starting the MCP server.")
    batch_tasks_enabled = os.environ.get("GROUNDED_MCP_BATCH_TASKS_ENABLED", "0").strip() == "1"
    if (batch_tasks_enabled
            and authenticator.audience != os.environ.get("GROUNDED_OIDC_AUDIENCE", "").strip()):
        raise RuntimeError("MCP batch tasks require the MCP and API OIDC audiences to match.")
    resource_url = os.environ.get("GROUNDED_MCP_RESOURCE_URL", "").strip()
    if not resource_url:
        raise RuntimeError("GROUNDED_MCP_RESOURCE_URL must be the public URL ending in /mcp.")
    parsed = urlsplit(resource_url)
    try:
        host = parsed.hostname
        parsed.port
    except ValueError as error:
        raise RuntimeError("GROUNDED_MCP_RESOURCE_URL must be an absolute HTTP(S) URL.") from error
    if (parsed.scheme not in {"https", "http"} or not host or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path != "/mcp"):
        raise RuntimeError("GROUNDED_MCP_RESOURCE_URL must be a clean absolute URL ending in /mcp.")
    if parsed.scheme != "https" and host not in _LOOPBACK_HOSTS:
        raise RuntimeError("GROUNDED_MCP_RESOURCE_URL must use HTTPS outside loopback.")
    bind_host = os.environ.get("GROUNDED_MCP_HOST", "127.0.0.1").strip()
    if bind_host not in _LOOPBACK_HOSTS and (parsed.scheme != "https" or host in _LOOPBACK_HOSTS):
        raise RuntimeError("A non-loopback MCP bind requires a public HTTPS resource URL.")

    auth = AuthSettings(
        issuer_url=AnyHttpUrl(authenticator.issuer),
        resource_server_url=AnyHttpUrl(resource_url),
        required_scopes=["verification:run"],
        validate_token_resource=False,
    )
    server = MCPServer(
        "Grounded or Not",
        version="0.1.0",
        instructions=(
            "Use the signed active tenant policy when verifying answers. Policy lookup is read-only. "
            "The existing Grounded core is the only component that assigns verification verdicts. "
            "MCP tools never activate policy, publish artifacts, or override a core verdict."
        ),
        auth=auth,
        token_verifier=GroundedOIDCTokenVerifier(authenticator),
        extensions=[BatchTasksExtension()] if batch_tasks_enabled else [],
    )

    @server.tool()
    def verify_active_policy(request: VerificationInput) -> dict[str, Any]:
        """Verify an answer against the tenant's currently active, signed policy publication."""
        token = _required_scope("verification:run")
        tenant_id = _tenant_id(token)
        _required_scope("policy:read")
        resolved = _resolve_publication(_current_timestamp())
        snapshot = resolved["snapshot"]
        clauses = snapshot["clauses"]
        documents: list[dict[str, str]] = []
        for index, clause in enumerate(clauses):
            if not isinstance(clause, dict) or not isinstance(clause.get("text"), str) or not clause["text"].strip():
                raise ValueError("The active publication contains a malformed clause.")
            clause_id = clause.get("clause_id")
            documents.append({"name": clause_id if isinstance(clause_id, str) else f"clause-{index + 1}",
                              "text": clause["text"]})
        if not documents:
            raise ValueError("The active publication contains no policy clauses.")
        report = verify(
            request.answer,
            "\n\n".join(f"## {document['name']}\n{document['text']}" for document in documents),
            request.question,
            customer_context=request.customer_context,
            conversation=request.conversation,
            use_tier_a=request.use_tier_a_decomposer,
        )
        validated_report = validate_report(report).model_dump(mode="json")
        publication = resolved["publication"]
        return {
            "publication_hash": publication["publication_hash"],
            "snapshot_id": snapshot["snapshot_id"],
            "tenant_id": tenant_id,
            "report": validated_report,
        }

    if batch_tasks_enabled:
        @server.tool()
        def verify_batch(requests: list[BatchRequest]) -> dict[str, Any]:
            """Queue up to 100 answers for verification against the current signed policy; returns an MCP Task."""
            _required_scope("verification:run")
            # BatchTasksExtension intercepts this tool call and persists it through the API before returning.
            raise RuntimeError("MCP batch task execution was not initialized for this request.")

        @server.tool()
        def get_batch_results(batch_id: str = Field(pattern=r"^[0-9a-f]{32}$"),
                              limit: int = Field(default=10, ge=1, le=10),
                              offset: int = Field(default=0, ge=0, le=500)) -> dict[str, Any]:
            """Read one tenant-scoped page of reports from a completed or running MCP batch task."""
            _required_scope("verification:run")
            token = get_access_token()
            if token is None:
                raise ValueError("An authenticated OAuth request is required.")
            return fetch_batch_results(token.token, batch_id, limit=limit, offset=offset)

    @server.tool()
    def lookup_policy(timestamp: str, clause_id: str | None = None) -> dict[str, Any]:
        """Read the signed tenant policy publication active at a UTC timestamp."""
        _required_scope("policy:read")
        resolved = _resolve_publication(timestamp)
        publication = resolved["publication"]
        snapshot = resolved["snapshot"]
        clauses = snapshot["clauses"]
        if clause_id is not None:
            matches = [clause for clause in clauses if isinstance(clause, dict) and clause.get("clause_id") == clause_id]
            if len(matches) != 1:
                raise ValueError("The requested clause is not present in the verified publication.")
            selected = matches
        else:
            selected = [
                {key: clause[key] for key in ("clause_id", "title", "source_path", "source_regions") if key in clause}
                for clause in clauses if isinstance(clause, dict)
            ]
        return {
            "publication_hash": publication["publication_hash"],
            "snapshot_id": snapshot["snapshot_id"],
            "resolved_at": resolved["resolved"]["resolved_at"],
            "clauses": selected,
        }

    @server.tool()
    def diagnose_claim_candidate(request: ClaimDiagnosticInput) -> dict[str, Any]:
        """Diagnose one caller-structured claim against signed rules at a UTC time."""
        _required_scope("policy:read")
        resolved = _resolve_publication(request.timestamp)
        publication = resolved["publication"]
        as_of = resolved["resolved"]["resolved_at"][:10]
        result = diagnose_claim(
            publication["snapshot"],
            publication["rules"],
            request.claim,
            request.registry,
            request.customer_context,
            as_of,
        )
        return {
            "diagnostic_status": "UNVERIFIED_STRUCTURED_CLAIM_CANDIDATE",
            "policy_resolution": {
                "resolved_at": resolved["resolved"]["resolved_at"],
                "publication_hash": publication["publication_hash"],
                "bundle_hash": publication["bundle_hash"],
                "snapshot_id": publication["snapshot"]["snapshot_id"],
                "signature_verification": "verified_against_tenant_trusted_keyring",
            },
            "claim_diagnostic": result,
            "natural_language_mapping_verified": False,
            "registry_review_verified": False,
            "policy_coverage_verified": False,
        }

    @server.tool()
    def diagnose_approved_phrase(request: ApprovedPhraseInput) -> dict[str, Any]:
        """Run a signed exact-phrase diagnostic using the publication's reviewed claim and fact registry."""
        _required_scope("policy:read")
        tenant_id = _tenant_id(_required_scope("verification:run"))
        policy_root = _tenant_directory("GROUNDED_POLICY_STORE_DIR", tenant_id)
        keyring = _trusted_keyring(tenant_id)
        try:
            return diagnose_published_phrase_at(
                policy_root,
                request.timestamp,
                keyring,
                request.answer,
                request.customer_context,
            )
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
            logger.warning("Signed phrase diagnostic failed.", exc_info=error)
            raise ValueError("No verified approved phrase diagnostic could be resolved for this tenant and time.") from error

    @server.tool()
    def explain_verdict(report: dict[str, Any]) -> dict[str, Any]:
        """Explain a report's existing verdict and evidence without changing the verdict."""
        _required_scope("verification:run")
        validated = validate_report(report)
        return {
            "report_id": validated.report_id,
            "answer_verdict": validated.answer_verdict,
            "risk_score": validated.risk_score,
            "claims": [
                {
                    "text": claim.text,
                    "verdict": claim.verdict,
                    "evidence": [evidence.model_dump(mode="json") for evidence in claim.evidence],
                    "no_evidence_reason": claim.no_evidence_reason,
                }
                for claim in validated.claims
            ],
            "missing_required_facts": [finding.model_dump(mode="json") for finding in validated.missing_required_facts],
        }

    @server.resource("grounded://policy/current")
    def current_policy_resource() -> dict[str, Any]:
        """Expose metadata for the current signed policy as a read-only MCP resource."""
        _required_scope("policy:read")
        resolved = _resolve_publication(_current_timestamp())
        publication = resolved["publication"]
        snapshot = resolved["snapshot"]
        return {
            "publication_hash": publication["publication_hash"],
            "snapshot_id": snapshot["snapshot_id"],
            "clauses": [{"clause_id": clause.get("clause_id"), "title": clause.get("title")}
                        for clause in snapshot["clauses"] if isinstance(clause, dict)],
        }

    return server


def main() -> None:
    import uvicorn

    host = os.environ.get("GROUNDED_MCP_HOST", "127.0.0.1")
    port_value = os.environ.get("GROUNDED_MCP_PORT", "18092")
    try:
        port = int(port_value)
    except ValueError as error:
        raise SystemExit("GROUNDED_MCP_PORT must be an integer between 1 and 65535.") from error
    if not 1 <= port <= 65535:
        raise SystemExit("GROUNDED_MCP_PORT must be an integer between 1 and 65535.")
    server = create_server()
    app = server.streamable_http_app(
        host=host,
        stateless_http=True,
        json_response=True,
        max_request_body_size=1_048_576,
    )
    os.environ.setdefault("OTEL_SERVICE_NAME", "grounded-mcp")
    configure_telemetry(app)
    app.add_middleware(MCPRequestTelemetryMiddleware)
    uvicorn.run(app, host=host, port=port, proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()

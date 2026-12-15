"""Command line access to the sample report."""

import json
from datetime import date, datetime
from ipaddress import ip_address
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version as package_version
import os
from importlib.resources import files
from pathlib import Path
from re import fullmatch
import tempfile
from typing import Any, Literal

from filelock import Timeout as LockTimeout
from click.core import ParameterSource
import typer
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from grounded.verifier import verify
from grounded.atomic_io import create_new_file_atomic
from grounded.policy import adjust_draft_clause_span, compile_text_policies, read_draft_snapshot
from grounded.rule_validation import validate_rule_set
from grounded.policy_signing import create_publication, prepare_approval, verify_publication
from grounded.merkle import create_inclusion_proof, verify_inclusion_proof
from grounded.policy_store import (
    activate_publication, export_policy_store, install_publication, inspect_policy_store,
    create_policy_store_anchor, resolve_publication_at, restore_policy_store, verify_policy_store_anchor,
    verify_policy_store_backup,
)
from grounded.remote_backup import (
    download_impact_review_audit, download_policy_backup, download_policy_sources, upload_policy_anchor,
    upload_policy_backup,
)
from grounded.zendesk_source import download_zendesk_articles
from grounded.zendesk_oauth import get_zendesk_access_token, login_zendesk, logout_zendesk
from grounded.freshdesk_source import download_freshdesk_articles
from grounded.intercom_source import download_intercom_articles
from grounded.git_source import download_git_sources
from grounded.rule_analysis import analyze_rules
from grounded.evidence import close_evidence
from grounded.evaluation import evaluate_gates, evaluate_suite, to_junit, validate_evaluation_response
from grounded.retrieval import build_index, search_index
from grounded.retrieval_evaluation import evaluate_retrieval
from grounded.action_reasoning import analyze_action
from grounded.claim_reasoning import diagnose_claim
from grounded.policy_test_generation import generate_policy_test_candidates, run_reviewed_policy_tests
from grounded.published_claim_diagnostic import diagnose_published_claim_at, diagnose_published_phrase_at
from grounded.replay import replay_report, validate_replay_inputs
from grounded.active_policy import replay_resolved_publication
from grounded.policy_diff import compare_snapshots
from grounded.impact_store import load_impact_reviews, store_impact_review
from grounded.source_citation_review import review_source_citations
from grounded.review_agreement import adjudicate_reviews, compare_reviews, verify_adjudication_artifact
from grounded.review_dataset import build_claim_evaluation_suite, inspect_review_dataset, validate_evaluation_splits
from grounded.factcg import FactCGScorer, benchmark_cases, validate_benchmark_cases
from grounded.grounding_diagnostic import score_support
from grounded.slot_validation import compare_durations
from grounded.modernbert import ModernBertScorer, benchmark_nli, validate_nli_cases
from grounded.ensemble_diagnostic import LocalNliService, diagnose_ensemble
from grounded.grounding_diagnostic import LocalGroundingService
from grounded.model_review import review_with_models
from grounded.snapshot_review import review_snapshot
from grounded.ci_output import check_exit_code, check_junit, check_sarif
from grounded.guardrail import decide_delivery
from grounded.active_policy import verify_active_publication
from grounded.serialization import load_json, load_yaml
from grounded.runtime_health import runtime_health
from grounded.client import GroundedAPIError, GroundedClient, GroundedProtocolError, GroundedTransportError

app = typer.Typer(no_args_is_help=True)
_MAX_IMPACT_REVIEW_AUDIT_PAGE_BYTES = 67_108_864


def _read_json(path: Path) -> Any:
    """Load strict UTF-8 JSON from a user-provided CLI file."""
    return load_json(path.read_text(encoding="utf-8"))


def _batch_client(base_url: str) -> GroundedClient:
    token = (os.environ.get("GROUNDED_API_BEARER_TOKEN") or os.environ.get("GROUNDED_API_KEY") or "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else None
    try:
        return GroundedClient(base_url, headers=headers)
    except RuntimeError as error:
        raise typer.BadParameter("Install the API client extra with `pip install 'grounded-or-not[sdk]'`.") from error


def _batch_output(operation: Any) -> None:
    try:
        result = operation()
    except (GroundedAPIError, GroundedProtocolError, GroundedTransportError, OSError, ValueError) as error:
        typer.echo(f"Batch request failed: {error}", err=True)
        raise typer.Exit(3) from error
    if result is not None:
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


def _policy_store_target(ctx: typer.Context, store: Path | None, base_url: str | None) -> bool:
    """Resolve an explicit target, letting --store override only the shared URL default."""
    if store is not None and ctx.get_parameter_source("base_url") is ParameterSource.ENVIRONMENT:
        return False
    if (store is None) == (base_url is None):
        raise typer.BadParameter("provide exactly one of --store or --base-url")
    return base_url is not None


def _policy_store_path(store: Path | None) -> Path:
    if store is None:
        raise typer.BadParameter("--store is required for local policy-history mode")
    return store


def _policy_api_url(base_url: str | None) -> str:
    if base_url is None:
        raise typer.BadParameter("--base-url is required for API policy-history mode")
    return base_url


def _policy_api_request(base_url: str, operation: Any) -> Any:
    """Run one authenticated policy-history operation and map failures to CLI exits."""
    try:
        with _batch_client(base_url) as client:
            return operation(client)
    except GroundedAPIError as error:
        typer.echo(f"Policy API request failed: {error}", err=True)
        raise typer.Exit(2 if error.status_code in {400, 409, 422} else 3) from error
    except (GroundedProtocolError, GroundedTransportError, OSError) as error:
        typer.echo(f"Policy API request failed: {error}", err=True)
        raise typer.Exit(3) from error
    except (ValueError, TypeError) as error:
        typer.echo(f"Invalid policy API request: {error}", err=True)
        raise typer.Exit(2) from error


@app.command("batch-submit")
def submit_batch(
    path: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
    idempotency_key: str | None = typer.Option(None, "--idempotency-key", help="Reuse this key when retrying the same batch upload."),
) -> None:
    """Submit a .jsonl or .ndjson file to the durable API queue."""
    def submit() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.submit_batch(path, idempotency_key=idempotency_key)
    _batch_output(submit)


@app.command("batch-list")
def list_batches(
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
    limit: int = typer.Option(50, min=1, max=100),
    offset: int = typer.Option(0, min=0, max=100_000),
) -> None:
    """List retained batches visible to the current API credential."""
    def list_items() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.list_batches(limit=limit, offset=offset)
    _batch_output(list_items)


@app.command("batch-show")
def show_batch(
    batch_id: str = typer.Argument(...),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
    include_items: bool = typer.Option(False, "--items", help="Include the first ten item reports."),
    offset: int = typer.Option(0, min=0, max=500, help="First item index to include when using --items."),
) -> None:
    """Show batch progress and optionally its first page of reports."""
    def show() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            result = client.get_batch(batch_id)
            if include_items:
                result["items"] = client.get_batch_items(batch_id, offset=offset).get("items", [])
            return result
    _batch_output(show)


@app.command("batch-cancel")
def cancel_batch(
    batch_id: str = typer.Argument(...),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
    idempotency_key: str | None = typer.Option(None, "--idempotency-key", help="Reuse this key when retrying the same cancellation."),
) -> None:
    """Request that a running batch stop between verification items."""
    def cancel() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.cancel_batch(batch_id, idempotency_key=idempotency_key)
    _batch_output(cancel)


@app.command("batch-delete")
def delete_batch(
    batch_id: str = typer.Argument(...),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
    idempotency_key: str | None = typer.Option(None, "--idempotency-key", help="Reuse this key when retrying the same deletion."),
) -> None:
    """Delete a terminal batch from the active store."""
    def delete() -> None:
        with _batch_client(base_url) as client:
            client.delete_batch(batch_id, idempotency_key=idempotency_key)
    _batch_output(delete)
    typer.echo("Batch deleted.")


@app.command("impact-review-prune")
def prune_impact_reviews(
    before: str = typer.Option(..., help="Delete records at or before this timezone-aware timestamp."),
    limit: int = typer.Option(1000, min=1, max=10_000, help="Maximum records to delete in this request."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm that the deleted dependency payloads cannot be restored."),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
) -> None:
    """Delete a bounded page of old candidate dependencies for the authenticated tenant."""
    if not confirm:
        raise typer.BadParameter("pass --confirm after reviewing the cutoff and deletion scope")
    try:
        cutoff = datetime.fromisoformat(before.replace("Z", "+00:00"))
    except ValueError as error:
        raise typer.BadParameter("before must be an ISO 8601 timestamp with a UTC offset") from error
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise typer.BadParameter("before must include a timezone offset")

    def prune() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.delete_impact_reviews_before(cutoff, limit=limit)

    _batch_output(prune)


@app.command("impact-review-holds")
def list_impact_review_holds(
    limit: int = typer.Option(100, min=1, max=1000),
    offset: int = typer.Option(0, min=0, max=1_000_000),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
) -> None:
    """List active tenant legal holds for candidate impact-review records."""
    def list_holds() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.list_impact_review_holds(limit=limit, offset=offset)
    _batch_output(list_holds)


@app.command("impact-review-hold-audit")
def list_impact_review_hold_audit(
    limit: int = typer.Option(100, min=1, max=1000),
    offset: int = typer.Option(0, min=0, max=1_000_000),
    expected_tenant_id: str | None = typer.Option(None, "--expected-tenant-id", help="Fail if the credential belongs to another tenant."),
    out: Path | None = typer.Option(None, "--out", help="Write this bounded event page to a new local JSON file."),
    s3_prefix: str | None = typer.Option(None, "--s3-prefix", help="Also export to an Object-Locked S3 prefix."),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
) -> None:
    """Inspect hold events or export a bounded page to local JSON and Object-Locked S3."""
    def list_events() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            identity = client.get_auth_identity()
            if expected_tenant_id is not None and identity["tenant_id"] != expected_tenant_id:
                raise ValueError("Authenticated tenant does not match --expected-tenant-id.")
            result = client.list_impact_review_hold_audit(limit=limit, offset=offset)
        export = {"schema_version": "0.2", "audit_type": "hold", "offset": offset, "limit": limit,
                  "tenant_id": identity["tenant_id"], "events": result["events"], "count": result["count"]}
        payload = (json.dumps(export, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        remote_uri = None
        if out is not None:
            create_new_file_atomic(out, payload)
        if s3_prefix and result["count"]:
            from grounded.remote_backup import upload_impact_review_hold_audit
            remote_uri = upload_impact_review_hold_audit(s3_prefix, result, payload)
        return {**export, "out": str(out) if out is not None else None, "remote_uri": remote_uri}
    _batch_output(list_events)


@app.command("impact-review-retention-audit")
def list_impact_review_retention_audit(
    limit: int = typer.Option(100, min=1, max=1000),
    offset: int = typer.Option(0, min=0, max=1_000_000),
    expected_tenant_id: str | None = typer.Option(None, "--expected-tenant-id", help="Fail if the credential belongs to another tenant."),
    out: Path | None = typer.Option(None, "--out", help="Write this bounded deletion page to a new local JSON file."),
    s3_prefix: str | None = typer.Option(None, "--s3-prefix", help="Also export to an Object-Locked S3 prefix."),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
) -> None:
    """Inspect or export a bounded page of tenant impact-review deletion events."""
    def list_events() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            identity = client.get_auth_identity()
            if expected_tenant_id is not None and identity["tenant_id"] != expected_tenant_id:
                raise ValueError("Authenticated tenant does not match --expected-tenant-id.")
            result = client.list_impact_review_retention_audit(limit=limit, offset=offset)
        export = {"schema_version": "0.2", "audit_type": "retention", "offset": offset, "limit": limit,
                  "tenant_id": identity["tenant_id"], "events": result["events"], "count": result["count"]}
        payload = (json.dumps(export, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        remote_uri = None
        if out is not None:
            create_new_file_atomic(out, payload)
        if s3_prefix and result["count"]:
            from grounded.remote_backup import upload_impact_review_retention_audit
            remote_uri = upload_impact_review_retention_audit(s3_prefix, result, payload)
        return {**export, "out": str(out) if out is not None else None, "remote_uri": remote_uri}
    _batch_output(list_events)


@app.command("verify-impact-review-audit")
def verify_impact_review_audit(
    source: str = typer.Argument(..., help="Local JSON page or content-addressed s3:// audit object."),
    expected_tenant_id: str | None = typer.Option(None, "--expected-tenant-id", help="Require this tenant ID in the page."),
) -> None:
    """Validate a tenant-attributed impact-review audit page and any remote Object Lock evidence."""
    def verify_page() -> dict[str, Any]:
        is_remote = source.startswith("s3://")
        remote_audit_type = None
        if is_remote:
            remote_key = source.rsplit("/", 1)[-1]
            key_match = fullmatch(r"impact-review-(hold|retention)-audit-[0-9a-f]{64}\.json", remote_key)
            if key_match is None:
                raise ValueError("S3 object key does not identify a content-addressed audit page.")
            remote_audit_type = key_match.group(1)
            payload = download_impact_review_audit(source)
        else:
            path = Path(source)
            with path.open("rb") as page_file:
                payload = page_file.read(_MAX_IMPACT_REVIEW_AUDIT_PAGE_BYTES + 1)
            if len(payload) > _MAX_IMPACT_REVIEW_AUDIT_PAGE_BYTES:
                raise ValueError("Impact-review audit page exceeds the 67108864-byte verification limit.")
        try:
            page = load_json(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError("Impact-review audit page is not strict UTF-8 JSON.") from error
        if not isinstance(page, dict):
            raise ValueError("Impact-review audit page must be a JSON object.")
        audit_schema = load_json(files("grounded").joinpath("impact-review-audit-page.schema.json").read_text(encoding="utf-8"))
        errors = sorted(Draft202012Validator(audit_schema, format_checker=FormatChecker()).iter_errors(page),
                        key=lambda error: list(map(str, error.absolute_path)))
        if errors:
            schema_error = errors[0]
            location = ".".join(map(str, schema_error.absolute_path)) or "root"
            raise ValueError(f"Impact-review audit page violates schema 0.2 at {location}: {schema_error.message}")
        audit_type = page.get("audit_type")
        tenant_id = page.get("tenant_id")
        events = page.get("events")
        count = page.get("count")
        limit = page.get("limit")
        offset = page.get("offset")
        if (not isinstance(events, list) or type(count) is not int or type(limit) is not int
                or type(offset) is not int):
            raise ValueError("Impact-review audit page is missing typed paging fields.")
        if audit_type not in {"hold", "retention"} or (remote_audit_type is not None and audit_type != remote_audit_type):
            raise ValueError("Impact-review audit page type does not match its S3 object key.")
        if count != len(events) or count > limit:
            raise ValueError("Impact-review audit page count does not match its event list.")
        if expected_tenant_id is not None and tenant_id != expected_tenant_id:
            raise ValueError("Impact-review audit page tenant does not match --expected-tenant-id.")
        return {"schema_version": "0.1", "audit_type": audit_type, "tenant_id": tenant_id,
                "count": count, "offset": offset, "limit": limit,
                "sha256": "sha256:" + sha256(payload).hexdigest(), "object_lock_verified": is_remote}
    _batch_output(verify_page)


@app.command("impact-review-hold")
def place_impact_review_hold(
    digest: str = typer.Argument(..., help="The sha256 digest returned when the review was stored."),
    reason: str = typer.Option(..., "--reason", help="Required audit reason for placing the hold."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm legal retention of this review record."),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
) -> None:
    """Place a tenant-scoped legal hold on one stored review."""
    if not confirm:
        raise typer.BadParameter("pass --confirm after reviewing the digest and reason")
    def place() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.place_impact_review_hold(digest, reason)
    _batch_output(place)


@app.command("impact-review-hold-release")
def release_impact_review_hold(
    digest: str = typer.Argument(..., help="The sha256 digest whose legal hold should be released."),
    reason: str = typer.Option(..., "--reason", help="Required audit reason for releasing the hold."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm that retention may remove this review."),
    base_url: str = typer.Option("http://127.0.0.1:18091/", "--base-url", envvar="GROUNDED_API_URL"),
) -> None:
    """Release a tenant-scoped legal hold with an audit event."""
    if not confirm:
        raise typer.BadParameter("pass --confirm after reviewing the digest and reason")
    def release() -> dict[str, Any]:
        with _batch_client(base_url) as client:
            return client.release_impact_review_hold(digest, reason)
    _batch_output(release)


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=lambda value: _print_version(value),
        is_eager=True,
        help="Show the installed version and exit.",
    ),
) -> None:
    """Inspect Grounded reports."""
    del version


def _print_version(value: bool) -> bool:
    if value:
        try:
            installed_version = package_version("grounded-or-not")
        except PackageNotFoundError:
            installed_version = "unknown"
        typer.echo(f"grounded-or-not {installed_version}")
        raise typer.Exit()
    return value


@app.command()
def sample() -> None:
    """Print the example clearance-item report as JSON."""
    report = json.loads(files("grounded").joinpath("sample_report.json").read_text(encoding="utf-8"))
    typer.echo(json.dumps(report, indent=2))


@app.command()
def doctor() -> None:
    """Inspect local service contracts and optional runtime integrations."""
    result = runtime_health()
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["status"] != "ready":
        raise typer.Exit(3)


@app.command()
def interface() -> None:
    """Print the installed machine-readable CLI contract as JSON."""
    try:
        contract = files("grounded").joinpath("cli-interface.json").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        typer.echo(f"Unable to read the installed CLI interface contract: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(contract, nl=False)


def _run_local_api(host: str, port: int, use_tier_a: bool) -> None:
    """Start the optional local FastAPI service with Uvicorn."""
    try:
        import uvicorn
        from grounded.api import app as api_app
    except ImportError as error:
        raise RuntimeError("Install the server extra to run the local API: uv sync --extra server.") from error
    if use_tier_a:
        os.environ["GROUNDED_TIER_A_DECOMPOSER"] = "1"
        from grounded.tier_a_decomposer import load_tier_a_parser

        load_tier_a_parser()
    else:
        os.environ.pop("GROUNDED_TIER_A_DECOMPOSER", None)
    uvicorn.run(api_app, host=host, port=port, log_level="info")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address. Defaults to loopback."),
    port: int = typer.Option(18091, "--port", min=1, max=65535, help="TCP port for the local API."),
    use_tier_a: bool = typer.Option(False, "--tier-a-decomposer", help="Use the optional local spaCy dependency parser."),
) -> None:
    """Run the local development API for the dashboard and clients."""
    try:
        if host.lower() != "localhost":
            try:
                is_loopback = ip_address(host).is_loopback
            except ValueError:
                is_loopback = False
            oidc_settings = (
                (os.environ.get("GROUNDED_OIDC_ISSUER") or "").strip(),
                (os.environ.get("GROUNDED_OIDC_AUDIENCE") or "").strip(),
                (os.environ.get("GROUNDED_OIDC_JWKS_URL") or "").strip(),
            )
            if any(oidc_settings) and not all(oidc_settings):
                raise RuntimeError(
                    "OIDC binds require GROUNDED_OIDC_ISSUER, GROUNDED_OIDC_AUDIENCE, and GROUNDED_OIDC_JWKS_URL."
                )
            if not is_loopback and not (
                os.environ.get("GROUNDED_API_KEY") or os.environ.get("GROUNDED_API_KEY_FILE")
                or os.environ.get("GROUNDED_API_TENANT_KEYS_FILE")
                or all(oidc_settings)
            ):
                raise RuntimeError(
                    "Non-loopback binds require GROUNDED_API_KEY, GROUNDED_API_KEY_FILE, or "
                    "GROUNDED_API_TENANT_KEYS_FILE, or a complete OIDC issuer/audience/JWKS configuration."
                )
        _run_local_api(host, port, use_tier_a)
    except (OSError, RuntimeError, ValueError) as error:
        typer.echo(f"Unable to start the local API: {error}", err=True)
        raise typer.Exit(3) from error


@app.command()
def check(
    policy: Path = typer.Option(None, exists=True, dir_okay=False, readable=True, help="UTF-8 policy text file."),
    answer: Path = typer.Option(..., exists=True, dir_okay=False, readable=True, help="UTF-8 answer text file."),
    question: Path = typer.Option(None, exists=True, dir_okay=False, readable=True, help="Optional UTF-8 question text file."),
    context: Path = typer.Option(None, exists=True, dir_okay=False, readable=True, help="Optional customer context JSON file."),
    conversation: Path = typer.Option(None, exists=True, dir_okay=False, readable=True, help="Optional conversation JSON file."),
    active_policy_store: Path = typer.Option(None, "--active-policy-store", exists=True, file_okay=False, readable=True,
                                             help="Verify using the signed publication active in this local policy store."),
    keyring: Path = typer.Option(None, "--keyring", exists=True, dir_okay=False, readable=True,
                                help="Trusted public keyring for --active-policy-store."),
    format: str = typer.Option("json", "--format", help="Output format: json, table, junit, or sarif."),
    fail_on: str = typer.Option(None, "--fail-on", help="CI gate: violation, partial, or review."),
    delivery_decision: bool = typer.Option(False, "--delivery-decision", help="Emit a provisional fail-closed delivery decision with the JSON report."),
    use_tier_a: bool = typer.Option(False, "--tier-a-decomposer", help="Use the optional local spaCy dependency parser."),
    resolved_at: str = typer.Option(None, "--resolved-at", help="Resolve the signed publication active at this UTC ISO timestamp (requires --active-policy-store)."),
    impact_review_out: Path = typer.Option(None, "--impact-review-out", dir_okay=False,
                                           help="Write candidate signed-policy dependencies as a JSON array for grounded diff."),
    impact_review_store: Path = typer.Option(None, "--impact-review-store", dir_okay=False,
                                              help="Append candidate signed-policy dependencies to a local SQLite store."),
) -> None:
    """Check an answer and return a review report."""
    if format not in {"json", "table", "junit", "sarif"}:
        typer.echo("Format must be json, table, junit, or sarif.", err=True)
        raise typer.Exit(2)
    if fail_on is not None and fail_on not in {"violation", "partial", "review"}:
        typer.echo("Fail policy must be violation, partial, or review.", err=True)
        raise typer.Exit(2)
    if delivery_decision and format != "json":
        typer.echo("--delivery-decision requires --format json.", err=True)
        raise typer.Exit(2)
    if active_policy_store is None and policy is None:
        typer.echo("Provide --policy or --active-policy-store.", err=True)
        raise typer.Exit(2)
    if active_policy_store is not None and (policy is not None or keyring is None):
        typer.echo("--active-policy-store requires --keyring and cannot be combined with --policy.", err=True)
        raise typer.Exit(2)
    if active_policy_store is None and keyring is not None:
        typer.echo("--keyring requires --active-policy-store.", err=True)
        raise typer.Exit(2)
    if resolved_at is not None and active_policy_store is None:
        typer.echo("--resolved-at requires --active-policy-store.", err=True)
        raise typer.Exit(2)
    if (impact_review_out is not None or impact_review_store is not None) and active_policy_store is None:
        typer.echo("--impact-review-out and --impact-review-store require --active-policy-store.", err=True)
        raise typer.Exit(2)
    if active_policy_store is not None and format != "json":
        typer.echo("--active-policy-store requires --format json.", err=True)
        raise typer.Exit(2)
    try:
        # Decode bytes directly so report offsets refer to the original text,
        # including CRLF line endings.
        answer_text = answer.read_bytes().decode("utf-8")
        question_text = question.read_bytes().decode("utf-8") if question else ""
        context_data = _read_json(context) if context else None
        conversation_data = _read_json(conversation) if conversation else None
        active_policy_result: dict[str, Any] | None = None
        if active_policy_store is not None and keyring is not None:
            keyring_data = _read_json(keyring)
            if not isinstance(keyring_data, dict):
                raise ValueError("Trusted keyring must be a JSON object.")
            active_policy_result = verify_active_publication(
                active_policy_store, keyring_data, answer_text, question_text,
                customer_context=context_data, conversation=conversation_data, use_tier_a=use_tier_a,
                resolved_at=resolved_at,
            )
            report = active_policy_result["report"]
            delivery_decision = True
            if impact_review_out is not None:
                impact_review = active_policy_result.get("impact_review")
                if not isinstance(impact_review, dict):
                    raise ValueError("Active policy verification did not return a candidate impact review.")
                create_new_file_atomic(
                    impact_review_out,
                    (json.dumps([impact_review], indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
                )
            if impact_review_store is not None:
                impact_review = active_policy_result.get("impact_review")
                stored = store_impact_review(impact_review_store, impact_review)
                state = "stored" if stored["inserted"] else "already present"
                typer.echo(f"Impact review {state}: {stored['digest']} ({stored['snapshot_id']}).", err=True)
        else:
            if policy is None:
                raise ValueError("A policy text file is required without --active-policy-store.")
            policy_text = policy.read_bytes().decode("utf-8")
            report = verify(answer_text, policy_text, question_text,
                            customer_context=context_data, conversation=conversation_data,
                            use_tier_a=use_tier_a)
    except (OSError, UnicodeError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Runtime error: {error}", err=True)
        raise typer.Exit(3) from error
    if format == "json":
        output: dict[str, Any] = report
        if delivery_decision:
            output = ({key: value for key, value in active_policy_result.items() if key != "report"}
                      if active_policy_result is not None else {"schema_version": "0.1"})
            output.update({"report": report, "delivery": decide_delivery(report)})
        typer.echo(json.dumps(output, indent=2, ensure_ascii=False))
    elif format == "junit":
        typer.echo(check_junit(report, fail_on))
    elif format == "sarif":
        typer.echo(json.dumps(check_sarif(report, answer), indent=2, ensure_ascii=False))
    else:
        typer.echo(f"Verdict: {report['answer_verdict']}")
        for claim in report["claims"]:
            typer.echo(f"Claim: {claim['verdict']}")
            typer.echo(f"  {claim['text']}")
            if claim.get("claim_kind"):
                typer.echo(f"Content type (provisional): {claim['claim_kind']} via {claim['classification_method']}")
            if claim.get("decided_by") == "exact_policy_echo_v1":
                typer.echo("Decision basis: exact match to one policy paragraph (text identity only).")
            if claim.get("decided_by") in {"exact_duration_subset_v1", "exact_duration_conflict_v1"}:
                if claim["verdict"] == "SUPPORTED":
                    typer.echo("Decision basis: exact wording outside one anchored duration; the claimed duration is contained by the policy duration.")
                else:
                    typer.echo("Decision basis: exact wording outside one anchored duration; the duration rule trace gives a policy counterexample.")
                comparison = (claim.get("rule_trace") or {}).get("duration_comparison") or {}
                if comparison:
                    typer.echo(f"Duration rule trace ({comparison['status'].lower().replace('_', ' ')}):")
                    typer.echo(f"  Claim:  {json.dumps(comparison['claim'], ensure_ascii=False, sort_keys=True)}")
                    typer.echo(f"  Policy: {json.dumps(comparison['policy'], ensure_ascii=False, sort_keys=True)}")
                    if comparison.get("counterexample") is not None:
                        typer.echo(f"  Counterexample: {json.dumps(comparison['counterexample'], ensure_ascii=False, sort_keys=True)}")
                for evidence in claim.get("evidence", []):
                    typer.echo(f"Evidence {evidence['clause']}: {evidence['text']}")
            if claim.get("condition_spans"):
                conditions = ", ".join(answer_text[start:end] for start, end in claim["condition_spans"])
                typer.echo(f"Detected condition phrases (scope not inferred): {conditions}")
            if claim.get("context_references"):
                references = ", ".join(
                    f"{item['kind']}: {answer_text[item['span'][0]:item['span'][1]]}"
                    for item in claim["context_references"]
                )
                typer.echo(f"Context references (not resolved): {references}")
            if claim.get("syntactic_slots"):
                roles = ", ".join(
                    f"{item['role']}: {answer_text[item['span'][0]:item['span'][1]]}"
                    for item in claim["syntactic_slots"]
                )
                typer.echo(f"Syntactic role proposals (not semantic bindings): {roles}")
            if claim.get("source_text") and claim["source_text"] != claim["text"]:
                typer.echo(f"Source wording: {claim['source_text']}")
            if claim["verdict"] == "NOT_CHECKWORTHY":
                typer.echo("Standalone conversational phrase matched the exact allowlist; it was not checked against policy.")
            if claim.get("no_evidence_reason"):
                typer.echo(claim["no_evidence_reason"])
            slots = claim.get("slots") or {}
            if slots.get("markers"):
                markers = ", ".join(f"{marker['kind']}: {marker['text']}" for marker in slots["markers"])
                typer.echo(f"Surface markers (scope not inferred): {markers}")
            if slots.get("amounts"):
                amounts = ", ".join(
                    f"{amount['text']} → {amount['value']} {amount['currency'] or '(currency unresolved)'}"
                    for amount in slots["amounts"]
                )
                typer.echo(f"Normalized money: {amounts}")
            if slots.get("dates"):
                dates = ", ".join(f"{item['text']} → {item['value']}" for item in slots["dates"])
                typer.echo(f"Normalized dates: {dates}")
            if slots.get("quantities"):
                quantities = ", ".join(
                    f"{item['text']} → {(item['comparator'] + ' ') if item['comparator'] else ''}{item['value']} {item['unit'] or ''}".strip()
                    for item in slots["quantities"]
                )
                typer.echo(f"Normalized quantities: {quantities}")
            if retrieval := claim.get("candidate_retrieval"):
                typer.echo(f"Policy candidates: {retrieval['total_clauses']} paragraphs ({retrieval['status']}).")
    if delivery_decision:
        action = decide_delivery(report)["action"]
        raise typer.Exit({"allow": 0, "block": 20, "handoff": 30}[action])
    raise typer.Exit(check_exit_code(report["answer_verdict"], fail_on))


@app.command("review-snapshot")
def review_snapshot_answer(
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    rules: Path = typer.Option(..., "--rules", exists=True, dir_okay=False, readable=True),
    answer: Path = typer.Option(..., "--answer", exists=True, dir_okay=False, readable=True),
    action: str = typer.Option(None, "--action", help="Caller-selected policy action."),
    index: Path = typer.Option(None, "--index", exists=True, file_okay=False, readable=True),
    model_dir: Path = typer.Option(None, "--model-dir", exists=True, file_okay=False, readable=True,
                                   help="Local Qwen3 Embedding artifact directory for dense indexes."),
    reranker_model_dir: Path = typer.Option(None, "--reranker-model-dir", exists=True, file_okay=False, readable=True,
                                            help="Optional local Qwen3 Reranker artifact for candidate ordering."),
    support_model: Path = typer.Option(None, "--support-model", exists=True, file_okay=False, readable=True),
    nli_model: Path = typer.Option(None, "--nli-model", exists=True, file_okay=False, readable=True),
    bindings: Path = typer.Option(None, "--bindings", exists=True, dir_okay=False, readable=True),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
) -> None:
    """Inspect draft snapshot evidence for provisional claims."""
    if (support_model is None) != (nli_model is None):
        typer.echo("Both --support-model and --nli-model are required for model observations.", err=True)
        raise typer.Exit(2)
    try:
        result = review_snapshot(read_draft_snapshot(snapshot), _read_json(rules),
                                 answer.read_bytes().decode("utf-8"), action=action, index_path=index,
                                 embedding_model_dir=model_dir,
                                 reranker_model_dir=reranker_model_dir,
                                 include_models=support_model is not None,
                                 grounding_service=LocalGroundingService(str(support_model)) if support_model else None,
                                 nli_service=LocalNliService(str(nli_model)) if nli_model else None,
                                 bindings=_read_json(bindings) if bindings else None,
                                 customer_context=_read_json(context) if context else None,
                                 as_of=as_of)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to review snapshot: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Unable to review snapshot: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    raise typer.Exit(30)


@app.command("review-models")
def review_models(
    policy: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    answer: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    support_model: Path = typer.Option(..., "--support-model", exists=True, file_okay=False, readable=True),
    nli_model: Path = typer.Option(..., "--nli-model", exists=True, file_okay=False, readable=True),
    question: Path = typer.Option(None, exists=True, dir_okay=False, readable=True),
    context: Path = typer.Option(None, exists=True, dir_okay=False, readable=True),
    conversation: Path = typer.Option(None, exists=True, dir_okay=False, readable=True),
) -> None:
    """Review an answer with separate, uncalibrated local model observations."""
    try:
        result = review_with_models(answer.read_bytes().decode("utf-8"), policy.read_bytes().decode("utf-8"),
                                    question.read_bytes().decode("utf-8") if question else "",
                                    LocalGroundingService(str(support_model)), LocalNliService(str(nli_model)),
                                    customer_context=_read_json(context) if context else None,
                                    conversation=_read_json(conversation) if conversation else None)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to review: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    raise typer.Exit(30)


@app.command("replay")
def replay(
    report: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    request: Path = typer.Option(..., "--request", exists=True, dir_okay=False, readable=True,
                                 help="Original inputs JSON; include signed publication identity for active-policy replay."),
    active_policy_store: Path = typer.Option(None, "--active-policy-store", exists=True, file_okay=False, readable=True,
                                             help="Historical signed policy store for tenant-policy replay."),
    keyring: Path = typer.Option(None, "--keyring", exists=True, dir_okay=False, readable=True,
                                 help="Trusted public keyring JSON for --active-policy-store."),
) -> None:
    """Rerun with explicit local inputs or a historically signed publication."""
    try:
        original = _read_json(report)
        inputs = _read_json(request)
        if active_policy_store is None and keyring is None:
            result = replay_report(original, inputs)
        elif active_policy_store is None or keyring is None:
            raise ValueError("--active-policy-store and --keyring must be supplied together.")
        else:
            if not isinstance(inputs, dict):
                raise ValueError("Active-policy replay inputs must be a JSON object.")
            identity = {name: inputs.pop(name, None) for name in
                        ("resolved_at", "publication_hash", "snapshot_id")}
            if not all(isinstance(value, str) and value for value in identity.values()):
                raise ValueError("Active-policy replay inputs need resolved_at, publication_hash, and snapshot_id.")
            replay_inputs = validate_replay_inputs(
                inputs, policy_text="resolved signed publication", allow_policy=False,
            )
            requested_tier_a = replay_inputs.get("use_tier_a_decomposer")
            keyring_value = _read_json(keyring)
            if not isinstance(keyring_value, dict):
                raise ValueError("Trusted keyring must be a JSON object.")
            resolved = resolve_publication_at(active_policy_store, identity["resolved_at"], keyring_value)
            publication = resolved.get("publication")
            if not isinstance(publication, dict):
                raise ValueError("The historical policy store returned an invalid publication.")
            snapshot = publication.get("snapshot")
            if not isinstance(snapshot, dict):
                raise ValueError("The historical signed publication has no valid snapshot.")
            if (publication.get("publication_hash") != identity["publication_hash"]
                    or snapshot.get("snapshot_id") != identity["snapshot_id"]):
                raise ValueError("The requested signed publication identity does not match the historical policy store.")
            result = replay_resolved_publication(
                original, resolved, replay_inputs["answer"], replay_inputs.get("question", ""),
                customer_context=replay_inputs.get("customer_context"),
                conversation=replay_inputs.get("conversation"),
                use_tier_a=requested_tier_a,
            )
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to replay: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Unable to replay: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["matched"]:
        raise typer.Exit(10)


@app.command("compile")
def compile_policy(
    directory: Path = typer.Argument(exists=True, file_okay=False, readable=True),
    out: Path = typer.Option(..., "--out", help="New snapshot JSON file."),
    metadata: Path = typer.Option(None, "--metadata", exists=True, dir_okay=False, readable=True,
                                  help="JSON manifest with ownership, effective dates, and precedence for every source."),
    no_rules: bool = typer.Option(False, "--no-rules", help="Create an unapproved draft without extracted rules."),
    pdf_parser: str = typer.Option("pypdf", "--pdf-parser", help="PDF parser: pypdf or docling (local OCR and layout extraction)."),
    pdf_ocr_language: str = typer.Option("iso:en", "--pdf-ocr-language", help="Single OCR language as a BCP-47 tag prefixed with iso:, for example iso:en or iso:fr."),
    pdf_fallback: str = typer.Option("none", "--pdf-fallback", help="Optional Docling fallback: none or granite_docling; runs for textless pages or tables with 8+ rows, 4+ columns, or merged cells."),
    docling_artifacts: Path = typer.Option(None, "--docling-artifacts", exists=True, file_okay=False, readable=True,
                                           help="Pre-fetched local Docling model artifacts directory."),
) -> None:
    """Compile text, PDF, DOCX, and HTML policies into an unapproved draft snapshot."""
    if not no_rules:
        typer.echo("Rule extraction is not available. Use --no-rules to create a draft.", err=True)
        raise typer.Exit(2)
    try:
        metadata_manifest = _read_json(metadata) if metadata else None
        if metadata is not None and not isinstance(metadata_manifest, dict):
            raise ValueError("Policy metadata manifest root must be a JSON object.")
        snapshot = compile_text_policies(directory, include_pdf=True, metadata=metadata_manifest,
                                         pdf_parser=pdf_parser, docling_artifacts=docling_artifacts,
                                         pdf_fallback=pdf_fallback, pdf_ocr_language=pdf_ocr_language)
        output = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created draft snapshot {snapshot['snapshot_id']} at {out}")


@app.command("compile-s3")
def compile_s3_policy(
    source: str = typer.Argument(..., help="S3-compatible policy prefix, for example s3://bucket/policies/."),
    out: Path = typer.Option(..., "--out", help="New snapshot JSON file."),
    metadata: Path = typer.Option(None, "--metadata", exists=True, dir_okay=False, readable=True,
                                  help="Local JSON manifest keyed by paths relative to the S3 prefix."),
    no_rules: bool = typer.Option(False, "--no-rules", help="Create an unapproved draft without extracted rules."),
    pdf_parser: str = typer.Option("pypdf", "--pdf-parser", help="PDF parser: pypdf or docling (local OCR and layout extraction)."),
    pdf_ocr_language: str = typer.Option("iso:en", "--pdf-ocr-language", help="Single OCR language as a BCP-47 tag prefixed with iso:, for example iso:en or iso:fr."),
    pdf_fallback: str = typer.Option("none", "--pdf-fallback", help="Optional Docling fallback: none or granite_docling."),
    docling_artifacts: Path = typer.Option(None, "--docling-artifacts", exists=True, file_okay=False, readable=True,
                                           help="Pre-fetched local Docling model artifacts directory."),
) -> None:
    """Download a bounded S3 policy prefix and compile it into an unapproved draft."""
    if not no_rules:
        typer.echo("Rule extraction is not available. Use --no-rules to create a draft.", err=True)
        raise typer.Exit(2)
    try:
        metadata_manifest = _read_json(metadata) if metadata else None
        if metadata is not None and not isinstance(metadata_manifest, dict):
            raise ValueError("Policy metadata manifest root must be a JSON object.")
        with tempfile.TemporaryDirectory(prefix="grounded-s3-policies-") as staging:
            source_directory = Path(staging)
            source_connector = download_policy_sources(source, source_directory)
            snapshot = compile_text_policies(source_directory, include_pdf=True, metadata=metadata_manifest,
                                             pdf_parser=pdf_parser, docling_artifacts=docling_artifacts,
                                             pdf_fallback=pdf_fallback, source_connector=source_connector,
                                             pdf_ocr_language=pdf_ocr_language)
            output = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created draft snapshot {snapshot['snapshot_id']} from {source} at {out}")


@app.command("compile-git")
def compile_git_policy(
    repository: str = typer.Argument(..., help="Credential-free HTTPS or local file URL for a Git repository."),
    out: Path = typer.Option(..., "--out", help="New snapshot JSON file."),
    path_prefix: str = typer.Option(".", "--path", help="Repository-relative path containing policy documents."),
    ref: str = typer.Option("HEAD", "--ref", help="Branch, tag, or HEAD to fetch; its resolved commit is recorded."),
    metadata: Path = typer.Option(None, "--metadata", exists=True, dir_okay=False, readable=True,
                                  help="Local JSON manifest keyed by paths relative to the repository."),
    no_rules: bool = typer.Option(False, "--no-rules", help="Create an unapproved draft without extracted rules."),
    pdf_parser: str = typer.Option("pypdf", "--pdf-parser", help="PDF parser: pypdf or docling (local OCR and layout extraction)."),
    pdf_ocr_language: str = typer.Option("iso:en", "--pdf-ocr-language", help="Single OCR language as a BCP-47 tag prefixed with iso:, for example iso:en or iso:fr."),
    pdf_fallback: str = typer.Option("none", "--pdf-fallback", help="Optional Docling fallback: none or granite_docling."),
    docling_artifacts: Path = typer.Option(None, "--docling-artifacts", exists=True, file_okay=False, readable=True,
                                           help="Pre-fetched local Docling model artifacts directory."),
) -> None:
    """Fetch policy documents from a Git ref and compile an unapproved draft."""
    if not no_rules:
        typer.echo("Rule extraction is not available. Use --no-rules to create a draft.", err=True)
        raise typer.Exit(2)
    try:
        metadata_manifest = _read_json(metadata) if metadata else None
        if metadata is not None and not isinstance(metadata_manifest, dict):
            raise ValueError("Policy metadata manifest root must be a JSON object.")
        with tempfile.TemporaryDirectory(prefix="grounded-git-policies-") as staging:
            source_directory = Path(staging)
            source_connector = download_git_sources(
                repository, source_directory, ref=ref, path_prefix=path_prefix,
            )
            snapshot = compile_text_policies(
                source_directory, include_pdf=True, metadata=metadata_manifest,
                pdf_parser=pdf_parser, docling_artifacts=docling_artifacts,
                pdf_fallback=pdf_fallback, source_connector=source_connector,
                pdf_ocr_language=pdf_ocr_language,
            )
            output = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created draft snapshot {snapshot['snapshot_id']} from Git {repository} at {out}")


@app.command("compile-zendesk")
def compile_zendesk_policy(
    subdomain: str = typer.Argument(..., help="Zendesk subdomain, for example acme in acme.zendesk.com."),
    out: Path = typer.Option(..., "--out", help="New snapshot JSON file."),
    locale: str = typer.Option(None, "--locale", help="Keep articles in one locale, such as en-us."),
    metadata: Path = typer.Option(None, "--metadata", exists=True, dir_okay=False, readable=True,
                                  help="Local JSON manifest keyed by articles/<article-id>.html."),
    no_rules: bool = typer.Option(False, "--no-rules", help="Create an unapproved draft without extracted rules."),
    pdf_parser: str = typer.Option("pypdf", "--pdf-parser", help="PDF parser: pypdf or docling (local OCR and layout extraction)."),
    pdf_ocr_language: str = typer.Option("iso:en", "--pdf-ocr-language", help="Single OCR language as a BCP-47 tag prefixed with iso:, for example iso:en or iso:fr."),
    pdf_fallback: str = typer.Option("none", "--pdf-fallback", help="Optional Docling fallback: none or granite_docling."),
    docling_artifacts: Path = typer.Option(None, "--docling-artifacts", exists=True, file_okay=False, readable=True,
                                           help="Pre-fetched local Docling model artifacts directory."),
) -> None:
    """Read published Help Center articles and compile an unapproved draft."""
    if not no_rules:
        typer.echo("Rule extraction is not available. Use --no-rules to create a draft.", err=True)
        raise typer.Exit(2)
    try:
        metadata_manifest = _read_json(metadata) if metadata else None
        if metadata is not None and not isinstance(metadata_manifest, dict):
            raise ValueError("Policy metadata manifest root must be a JSON object.")
        client_id = os.environ.get("GROUNDED_ZENDESK_CLIENT_ID", "")
        access_token = get_zendesk_access_token(
            subdomain, client_id, environment_token=os.environ.get("GROUNDED_ZENDESK_ACCESS_TOKEN", ""),
        )
        with tempfile.TemporaryDirectory(prefix="grounded-zendesk-policies-") as staging:
            source_directory = Path(staging)
            source_connector = download_zendesk_articles(
                subdomain, access_token, source_directory, locale=locale,
            )
            snapshot = compile_text_policies(source_directory, include_pdf=True, metadata=metadata_manifest,
                                             pdf_parser=pdf_parser, docling_artifacts=docling_artifacts,
                                             pdf_fallback=pdf_fallback, source_connector=source_connector,
                                             pdf_ocr_language=pdf_ocr_language)
            output = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created draft snapshot {snapshot['snapshot_id']} from Zendesk {subdomain} at {out}")


@app.command("compile-freshdesk")
def compile_freshdesk_policy(
    subdomain: str = typer.Argument(..., help="Freshdesk subdomain, for example acme in acme.freshdesk.com."),
    out: Path = typer.Option(..., "--out", help="New snapshot JSON file."),
    metadata: Path = typer.Option(None, "--metadata", exists=True, dir_okay=False, readable=True,
                                  help="Local JSON manifest keyed by articles/<article-id>.html."),
    no_rules: bool = typer.Option(False, "--no-rules", help="Create an unapproved draft without extracted rules."),
    pdf_parser: str = typer.Option("pypdf", "--pdf-parser", help="PDF parser: pypdf or docling (local OCR and layout extraction)."),
    pdf_ocr_language: str = typer.Option("iso:en", "--pdf-ocr-language", help="Single OCR language as a BCP-47 tag prefixed with iso:, for example iso:en or iso:fr."),
    pdf_fallback: str = typer.Option("none", "--pdf-fallback", help="Optional Docling fallback: none or granite_docling."),
    docling_artifacts: Path = typer.Option(None, "--docling-artifacts", exists=True, file_okay=False, readable=True,
                                           help="Pre-fetched local Docling model artifacts directory."),
) -> None:
    """Read published Freshdesk solution articles and compile an unapproved draft."""
    if not no_rules:
        typer.echo("Rule extraction is not available. Use --no-rules to create a draft.", err=True)
        raise typer.Exit(2)
    try:
        metadata_manifest = _read_json(metadata) if metadata else None
        if metadata is not None and not isinstance(metadata_manifest, dict):
            raise ValueError("Policy metadata manifest root must be a JSON object.")
        api_key = os.environ.get("GROUNDED_FRESHDESK_API_KEY", "")
        with tempfile.TemporaryDirectory(prefix="grounded-freshdesk-policies-") as staging:
            source_directory = Path(staging)
            source_connector = download_freshdesk_articles(subdomain, api_key, source_directory)
            snapshot = compile_text_policies(source_directory, include_pdf=True, metadata=metadata_manifest,
                                             pdf_parser=pdf_parser, docling_artifacts=docling_artifacts,
                                             pdf_fallback=pdf_fallback, source_connector=source_connector,
                                             pdf_ocr_language=pdf_ocr_language)
            output = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created draft snapshot {snapshot['snapshot_id']} from Freshdesk {subdomain} at {out}")


@app.command("compile-intercom")
def compile_intercom_policy(
    out: Path = typer.Option(..., "--out", help="New snapshot JSON file."),
    metadata: Path = typer.Option(None, "--metadata", exists=True, dir_okay=False, readable=True,
                                  help="Local JSON manifest keyed by articles/<article-id>.html."),
    no_rules: bool = typer.Option(False, "--no-rules", help="Create an unapproved draft without extracted rules."),
    pdf_parser: str = typer.Option("pypdf", "--pdf-parser", help="PDF parser: pypdf or docling (local OCR and layout extraction)."),
    pdf_ocr_language: str = typer.Option("iso:en", "--pdf-ocr-language", help="Single OCR language as a BCP-47 tag prefixed with iso:, for example iso:en or iso:fr."),
    pdf_fallback: str = typer.Option("none", "--pdf-fallback", help="Optional Docling fallback: none or granite_docling."),
    docling_artifacts: Path = typer.Option(None, "--docling-artifacts", exists=True, file_okay=False, readable=True,
                                           help="Pre-fetched local Docling model artifacts directory."),
) -> None:
    """Read published Intercom Help Center articles and compile an unapproved draft."""
    if not no_rules:
        typer.echo("Rule extraction is not available. Use --no-rules to create a draft.", err=True)
        raise typer.Exit(2)
    try:
        metadata_manifest = _read_json(metadata) if metadata else None
        if metadata is not None and not isinstance(metadata_manifest, dict):
            raise ValueError("Policy metadata manifest root must be a JSON object.")
        access_token = os.environ.get("GROUNDED_INTERCOM_ACCESS_TOKEN", "")
        with tempfile.TemporaryDirectory(prefix="grounded-intercom-policies-") as staging:
            source_directory = Path(staging)
            source_connector = download_intercom_articles(access_token, source_directory)
            snapshot = compile_text_policies(source_directory, include_pdf=True, metadata=metadata_manifest,
                                             pdf_parser=pdf_parser, docling_artifacts=docling_artifacts,
                                             pdf_fallback=pdf_fallback, source_connector=source_connector,
                                             pdf_ocr_language=pdf_ocr_language)
            output = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created draft snapshot {snapshot['snapshot_id']} from Intercom at {out}")


@app.command("zendesk-login")
def zendesk_login(
    subdomain: str = typer.Argument(..., help="Zendesk subdomain, for example acme."),
    redirect_uri: str = typer.Option(
        "http://127.0.0.1:8765/grounded-zendesk-callback", "--redirect-uri",
        help="Loopback redirect URI registered on the public Zendesk OAuth client.",
    ),
) -> None:
    """Authorize the public Zendesk OAuth client and save rotating tokens securely."""
    client_id = os.environ.get("GROUNDED_ZENDESK_CLIENT_ID", "")
    try:
        login_zendesk(subdomain, client_id, redirect_uri)
    except (OSError, ValueError, RuntimeError, TimeoutError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Zendesk OAuth connected for {subdomain}; tokens are stored in the OS credential store.")


@app.command("zendesk-logout")
def zendesk_logout(subdomain: str = typer.Argument(..., help="Zendesk subdomain, for example acme.")) -> None:
    """Remove stored Zendesk OAuth credentials for this subdomain."""
    client_id = os.environ.get("GROUNDED_ZENDESK_CLIENT_ID", "")
    try:
        removed = logout_zendesk(subdomain, client_id)
    except (OSError, ValueError, RuntimeError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo("Zendesk credentials removed." if removed else "No stored Zendesk credentials were found.")


@app.command("adjust-clause-span")
def adjust_clause_span(
    snapshot: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    clause_id: str = typer.Argument(),
    start: int = typer.Argument(),
    end: int = typer.Argument(),
) -> None:
    """Revise a clause's source span and print the integrity-checked snapshot/rule pair."""
    try:
        updated_snapshot, updated_rules = adjust_draft_clause_span(
            read_draft_snapshot(snapshot), _read_json(rules), clause_id, start, end,
        )
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to adjust clause span: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps({"snapshot": updated_snapshot, "rules": updated_rules}, ensure_ascii=False, indent=2))


@app.command("diff")
def diff_snapshots(
    before: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    after: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    format: str = typer.Option("json", "--format", help="Output format: json or table."),
    before_rules: Path = typer.Option(None, "--before-rules", exists=True, dir_okay=False, readable=True),
    after_rules: Path = typer.Option(None, "--after-rules", exists=True, dir_okay=False, readable=True),
    impact_reviews: Path = typer.Option(None, "--impact-reviews", exists=True, dir_okay=False, readable=True,
                                        help="JSON array of prior snapshot review artifacts with captured dependencies."),
    impact_review_store: Path = typer.Option(None, "--impact-review-store", exists=True, dir_okay=False, readable=True,
                                             help="Load candidate review dependencies from a local SQLite store."),
) -> None:
    """Compare draft snapshots and optionally find candidate dependency intersections."""
    if format not in {"json", "table"}:
        typer.echo("Format must be json or table.", err=True)
        raise typer.Exit(2)
    if impact_reviews is not None and impact_review_store is not None:
        typer.echo("Use either --impact-reviews or --impact-review-store, not both.", err=True)
        raise typer.Exit(2)
    try:
        old_rules = _read_json(before_rules) if before_rules else None
        new_rules = _read_json(after_rules) if after_rules else None
        reviews = _read_json(impact_reviews) if impact_reviews else None
        if reviews is not None and (not isinstance(reviews, list) or any(not isinstance(item, dict) for item in reviews)):
            raise ValueError("Impact reviews must be a JSON array of snapshot review objects.")
        before_snapshot = read_draft_snapshot(before)
        if impact_review_store is not None:
            reviews = load_impact_reviews(impact_review_store, before_snapshot["snapshot_id"])
        result = compare_snapshots(before_snapshot, read_draft_snapshot(after), old_rules, new_rules, reviews)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to compare snapshots: {error}", err=True)
        raise typer.Exit(2) from error
    if format == "json":
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        for document in result["documents"]:
            typer.echo(f"{document['status'].upper():9} {document['document']}")
        clauses = result["clauses"]
        typer.echo(f"Clauses: {len(clauses['added'])} added, {len(clauses['removed'])} removed, {len(clauses['retained'])} retained.")
        for rule in result.get("rules", []):
            typer.echo(f"RULE {rule['status'].upper():9} {rule['rule_id']} {', '.join(rule['changed_fields'])}")
        for fact in result.get("required_facts", []):
            typer.echo(f"REQUIRED FACT {fact['status'].upper():9} {fact['fact_id']} (binding {fact['binding_id']})")
        for variable in result.get("ontology", []):
            typer.echo(f"ONTOLOGY {variable['status'].upper():9} {variable['variable']} {', '.join(variable['changed_fields'])}")
        if "impact_analysis" in result:
            typer.echo(f"Potential candidate dependencies intersected: {result['impact_analysis']['potentially_impacted_claims']}; coverage is unverified.")
            for item in result["impact_analysis"]["results"]:
                details = [
                    *(f"clause {value}" for value in item["changed_clauses"]),
                    *(f"rule {value}" for value in item["changed_rules"]),
                    *(f"same-action rule {value}" for value in item["changed_rules_for_action"]),
                    *(f"binding {value}" for value in item.get("changed_bindings", [])),
                    *(f"required fact {value}" for value in item.get("changed_required_facts", [])),
                ]
                if details:
                    typer.echo(f"REVIEW {item['review_index'] + 1} CLAIM {item['claim_id']}: " + "; ".join(details))
        else:
            typer.echo("Text changes are represented as additions and removals; downstream impact is not computed.")


@app.command("validate-rules")
def validate_policy_rules(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
    for_publication: bool = typer.Option(
        False, "--for-publication",
        help="Require approved rules with two distinct reviewer IDs and a resolved exception graph.",
    ),
    require_source_coverage_review: bool = typer.Option(
        False, "--require-source-coverage-review",
        help="Require an approved two-reviewer disposition for every source clause.",
    ),
) -> None:
    """Validate proposed Policy IR and optionally check publication readiness."""
    try:
        rule_set = _read_json(rules)
        draft = read_draft_snapshot(snapshot)
        errors = validate_rule_set(
            draft, rule_set, as_of=as_of,
            for_publication=for_publication or require_source_coverage_review,
            require_source_coverage_review=require_source_coverage_review,
        )
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to validate rules: {error}", err=True)
        raise typer.Exit(2) from error
    if errors:
        for issue in errors:
            typer.echo(issue, err=True)
        raise typer.Exit(2)
    citation_review = review_source_citations(draft, rule_set)
    if for_publication:
        typer.echo("Publication readiness checks passed. This does not authenticate reviewer identities or publish a signed snapshot.")
    else:
        typer.echo("Rule structure, source references, and active precedence are valid. Review and publication are still required.")
    typer.echo(
        "Source citation inventory: "
        f"{citation_review['fully_cited_clause_count']} fully cited, "
        f"{citation_review['partially_cited_clause_count']} partially cited, "
        f"{citation_review['uncited_clause_count']} uncited source clauses."
    )
    typer.echo("Citation spans do not prove that rules faithfully represent the policy or establish policy coverage.")
    typer.echo(
        "Source coverage review records: "
        f"{citation_review['coverage_review_approved_count']}/{citation_review['source_clause_count']} approved; "
        f"{citation_review['coverage_review_missing_clause_count']} missing, "
        f"{citation_review['coverage_review_unresolved_count']} unresolved."
    )
    for clause_id in citation_review["partially_cited_clause_ids"]:
        typer.echo(f"PARTIALLY CITED {clause_id}")
    if citation_review["partially_cited_clause_ids_truncated"]:
        typer.echo("Additional partially cited clauses were omitted from this report.")
    for clause_id in citation_review["uncited_clause_ids"]:
        typer.echo(f"UNCITED {clause_id}")
    if citation_review["uncited_clause_ids_truncated"]:
        typer.echo("Additional uncited clauses were omitted from this report.")


@app.command("approval-message")
def policy_approval_message(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
    require_source_coverage_review: bool = typer.Option(
        False, "--require-source-coverage-review",
        help="Require approved source coverage reviews before preparing publication approval bytes.",
    ),
) -> None:
    """Print the canonical message for external Ed25519 reviewer signing."""
    try:
        rule_set = _read_json(rules)
        draft = read_draft_snapshot(snapshot)
        result = prepare_approval(draft, rule_set, as_of,
                                  require_source_coverage_review=require_source_coverage_review)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to prepare approval message: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("publish")
def publish_policy(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    approvals: Path = typer.Option(..., "--approvals", exists=True, dir_okay=False, readable=True),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    out: Path = typer.Option(..., "--out", help="New immutable publication JSON file."),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
    reviewed_tests: Path = typer.Option(None, "--reviewed-tests", exists=True, dir_okay=False, readable=True,
                                        help="Reviewed policy test candidates JSON to run before publication."),
    registry: Path = typer.Option(None, "--registry", exists=True, dir_okay=False, readable=True,
                                  help="Required-facts registry used to regenerate the candidate suite."),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True,
                                 help="Customer context used to run reviewed policy tests."),
    require_source_coverage_review: bool = typer.Option(
        False, "--require-source-coverage-review",
        help="Require signed two-reviewer dispositions for every source clause.",
    ),
) -> None:
    """Publish after readiness and trusted signatures verify, optionally gating on reviewed tests."""
    try:
        rule_set = _read_json(rules)
        draft = read_draft_snapshot(snapshot)
        signature_document = _read_json(approvals)
        trusted_keys = _read_json(keyring)
        if (reviewed_tests is None) != (registry is None):
            raise ValueError("--reviewed-tests and --registry must be supplied together.")
        if context is not None and reviewed_tests is None:
            raise ValueError("--context for reviewed policy tests requires --reviewed-tests and --registry.")
        if reviewed_tests is not None and registry is not None:
            test_run = run_reviewed_policy_tests(
                draft, rule_set, _read_json(registry), _read_json(reviewed_tests),
                _read_json(context) if context else {}, as_of,
            )
            typer.echo(json.dumps({"policy_test_run": test_run}, indent=2, ensure_ascii=False))
            if not test_run["publication_gate_passed"]:
                raise typer.Exit(10)
        artifact = create_publication(
            draft, rule_set, signature_document, trusted_keys, as_of,
            require_source_coverage_review=require_source_coverage_review,
        )
        output = (json.dumps(artifact, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        create_new_file_atomic(out, output)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
        typer.echo(f"Unable to publish policy: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Created signed policy publication {artifact['publication_hash']} at {out}")


@app.command("verify-publication")
def verify_policy_publication(
    artifact: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
) -> None:
    """Verify a signed policy publication against the trusted reviewer keyring."""
    try:
        result = verify_publication(_read_json(artifact), _read_json(keyring))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
        typer.echo(f"Unable to verify publication: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("prove-publication")
def prove_policy_publication(
    artifact: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    kind: Literal["clause", "rule", "claim_binding"] = typer.Option(..., "--kind"),
    item_id: str = typer.Option(..., "--item-id"),
) -> None:
    """Create a Merkle inclusion proof for a clause, rule, or claim binding."""
    try:
        publication = _read_json(artifact)
        summary = verify_publication(publication, _read_json(keyring))
        if summary["merkle_root"] is None:
            raise ValueError("Legacy version 1.0 publications do not contain an authenticated Merkle root.")
        proof = create_inclusion_proof(
            publication["snapshot"], publication["rules"], kind, item_id,
            include_claim_bindings=publication["schema_version"] == "1.2",
        )
        result = {"schema_version": "0.1", "publication_hash": summary["publication_hash"],
                  "bundle_hash": summary["bundle_hash"], "merkle_root": summary["merkle_root"], "proof": proof}
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
        typer.echo(f"Unable to prove policy inclusion: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("verify-proof")
def verify_policy_proof(
    artifact: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    proof: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
) -> None:
    """Verify a Merkle proof after authenticating the publication root."""
    try:
        publication = _read_json(artifact)
        summary = verify_publication(publication, _read_json(keyring))
        proof_document = _read_json(proof)
        value = proof_document.get("proof") if isinstance(proof_document, dict) and "proof" in proof_document else proof_document
        valid = verify_inclusion_proof(value, summary["merkle_root"])
        result = {"schema_version": "0.1", "valid": valid,
                  "publication_hash": summary["publication_hash"], "merkle_root": summary["merkle_root"]}
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
        typer.echo(f"Unable to verify policy proof: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if not valid:
        raise typer.Exit(2)


@app.command("install-publication")
def install_stored_publication(
    ctx: typer.Context,
    artifact: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, help="Local publication store directory."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    idempotency_key: str | None = typer.Option(None, "--idempotency-key", help="Reuse this key when retrying the same install."),
) -> None:
    """Verify and install a signed publication into local or API policy history."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        publication, trusted_keys = _read_json(artifact), _read_json(keyring)
        if remote:
            result = _policy_api_request(_policy_api_url(base_url), lambda client: client.install_policy_publication(
                publication, trusted_keys, idempotency_key=idempotency_key,
            ))
        else:
            result = install_publication(_policy_store_path(store), publication, trusted_keys)
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to install policy publication: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("activate-publication")
def activate_stored_publication(
    ctx: typer.Context,
    publication_hash: str = typer.Argument(...),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    idempotency_key: str | None = typer.Option(None, "--idempotency-key", help="Reuse this key when retrying the same activation."),
) -> None:
    """Activate a verified prior publication in local or API policy history."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        trusted_keys = _read_json(keyring)
        if remote:
            result = _policy_api_request(_policy_api_url(base_url), lambda client: client.activate_policy_publication(
                publication_hash, trusted_keys, idempotency_key=idempotency_key,
            ))
        else:
            result = activate_publication(_policy_store_path(store), publication_hash, trusted_keys)
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to activate stored publication: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("inspect-policy-store")
def inspect_stored_policies(
    ctx: typer.Context,
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
) -> None:
    """Verify policy history and report its active publication."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        trusted_keys = _read_json(keyring)
        result = (_policy_api_request(_policy_api_url(base_url), lambda client: client.inspect_policy_store(trusted_keys))
                  if remote else inspect_policy_store(_policy_store_path(store), trusted_keys))
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to verify policy store: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("backup-policy-store")
def backup_stored_policies(
    ctx: typer.Context,
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    out: Path = typer.Option(..., "--out", help="New content-hashed backup file path."),
    s3_uri: str | None = typer.Option(None, "--s3-uri", help="Optional S3 prefix for an immutable off-cluster copy (s3://bucket/prefix/)."),
) -> None:
    """Verify and export a local or API publication archive and event ledger."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        trusted_keys = _read_json(keyring)
        backup = (_policy_api_request(_policy_api_url(base_url), lambda client: client.backup_policy_store(trusted_keys))
                  if remote else export_policy_store(_policy_store_path(store), trusted_keys))
        payload = (json.dumps(backup, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        create_new_file_atomic(out, payload)
        remote_uri = upload_policy_backup(s3_uri, backup, payload) if s3_uri else None
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to back up policy store: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps({
        "backup_hash": backup["backup_hash"], "event_count": len(backup["events"]),
        "publication_count": len(backup["publications"]), "out": str(out), "remote_uri": remote_uri,
    }, indent=2))


@app.command("anchor-policy-store")
def anchor_stored_policy_ledger(
    ctx: typer.Context,
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    anchor_date: str = typer.Option(..., "--date", help="UTC day to checkpoint in YYYY-MM-DD format."),
    out: Path = typer.Option(..., "--out", help="New path for the daily anchor artifact."),
    s3_uri: str | None = typer.Option(None, "--s3-uri", help="Optional S3-compatible prefix for an immutable off-cluster copy (s3://bucket/prefix/)."),
) -> None:
    """Write a verified daily ledger checkpoint for external write-once storage."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        parsed_date = date.fromisoformat(anchor_date)
        if parsed_date.isoformat() != anchor_date:
            raise ValueError("--date must use canonical YYYY-MM-DD format.")
        trusted_keys = _read_json(keyring)
        anchor = (_policy_api_request(_policy_api_url(base_url), lambda client: client.create_policy_store_anchor(
            anchor_date, trusted_keys,
        )) if remote else create_policy_store_anchor(_policy_store_path(store), parsed_date, trusted_keys))
        payload = (json.dumps(anchor, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if os.path.lexists(out):
            if out.is_symlink() or not out.is_file() or out.read_bytes() != payload:
                raise ValueError("Existing anchor output must be a regular file with identical verified contents.")
        else:
            create_new_file_atomic(out, payload)
        remote_uri = upload_policy_anchor(s3_uri, anchor, payload) if s3_uri else None
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to create policy store anchor: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps({"anchor_hash": anchor["anchor_hash"], "event_count": anchor["event_count"],
                           "event_hash": anchor["event_hash"], "anchor_date": anchor["anchor_date"],
                           "out": str(out), "remote_uri": remote_uri}, indent=2))


@app.command("verify-policy-store-anchor")
def verify_stored_policy_anchor(
    ctx: typer.Context,
    anchor: str = typer.Argument(..., help="Local anchor JSON file or exact s3://bucket/key object."),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
) -> None:
    """Verify an externally retained daily ledger checkpoint against policy history."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        anchor_data = load_json(download_policy_backup(
            anchor, max_bytes=65_536, label="Policy store anchor",
        )) if anchor.startswith("s3://") else _read_json(Path(anchor))
        trusted_keys = _read_json(keyring)
        result = (_policy_api_request(_policy_api_url(base_url), lambda client: client.verify_policy_store_anchor(
            anchor_data, trusted_keys,
        )) if remote else verify_policy_store_anchor(_policy_store_path(store), anchor_data, trusted_keys))
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to verify policy store anchor: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("restore-policy-store")
def restore_stored_policies(
    ctx: typer.Context,
    backup: str = typer.Argument(..., help="Local backup JSON file or s3://bucket/key object."),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, help="New destination directory; it must not exist."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    idempotency_key: str | None = typer.Option(None, "--idempotency-key", help="Reuse this key when retrying the same restore."),
) -> None:
    """Restore a verified backup locally or stage it through the tenant API."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        if backup.startswith("s3://"):
            backup_data = load_json(download_policy_backup(backup))
        else:
            backup_data = _read_json(Path(backup))
        trusted_keys = _read_json(keyring)
        result = (_policy_api_request(_policy_api_url(base_url), lambda client: client.restore_policy_store(
            backup_data, trusted_keys, idempotency_key=idempotency_key,
        )) if remote else restore_policy_store(_policy_store_path(store), backup_data, trusted_keys))
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to restore policy store: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("verify-policy-store-backup")
def verify_stored_policy_backup(
    backup: str = typer.Argument(..., help="Local backup JSON file or s3://bucket/key object."),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
) -> None:
    """Verify a backup by exercising the full restore path in a temporary store."""
    try:
        if backup.startswith("s3://"):
            backup_data = load_json(download_policy_backup(backup))
        else:
            backup_data = _read_json(Path(backup))
        result = verify_policy_store_backup(backup_data, _read_json(keyring))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to verify policy store backup: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("resolve-publication")
def resolve_stored_publication(
    ctx: typer.Context,
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    at: str = typer.Option(..., "--at", help="ISO-8601 UTC activation timestamp, such as 2026-12-10T12:00:00Z."),
) -> None:
    """Resolve and return the signed policy publication active at a UTC instant."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        trusted_keys = _read_json(keyring)
        result = (_policy_api_request(_policy_api_url(base_url), lambda client: client.resolve_policy_publication(at, trusted_keys))
                  if remote else resolve_publication_at(_policy_store_path(store), at, trusted_keys))
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to resolve historical policy publication: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("diagnose-published-claim")
def diagnose_claim_against_stored_policy(
    ctx: typer.Context,
    claim: Path = typer.Option(..., "--claim", exists=True, dir_okay=False, readable=True),
    registry: Path = typer.Option(..., "--registry", exists=True, dir_okay=False, readable=True),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    at: str = typer.Option(..., "--at", help="ISO-8601 UTC instant for policy activation and evaluation."),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
) -> None:
    """Diagnose a structured claim against the signed publication active at a time."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        trusted_keys = _read_json(keyring)
        claim_data, registry_data = _read_json(claim), _read_json(registry)
        customer_context = _read_json(context) if context else {}
        result = (_policy_api_request(_policy_api_url(base_url), lambda client: client.diagnose_published_claim(
            at, trusted_keys, claim_data, registry_data, customer_context=customer_context,
        )) if remote else diagnose_published_claim_at(
            _policy_store_path(store), at, trusted_keys, claim_data, registry_data, customer_context,
        ))
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to diagnose claim against historical policy: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("diagnose-published-phrase")
def diagnose_phrase_against_stored_policy(
    ctx: typer.Context,
    answer: Path = typer.Option(..., "--answer", exists=True, dir_okay=False, readable=True,
                                help="Complete single-claim answer text to match exactly."),
    keyring: Path = typer.Option(..., "--keyring", exists=True, dir_okay=False, readable=True),
    store: Path | None = typer.Option(None, "--store", file_okay=False, exists=True, help="Existing local publication store."),
    base_url: str | None = typer.Option(None, "--base-url", envvar="GROUNDED_API_URL", help="Authenticated API URL for a tenant policy store."),
    at: str = typer.Option(..., "--at", help="ISO-8601 UTC instant for policy activation and evaluation."),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
) -> None:
    """Diagnose an exactly bound phrase against the signed publication active at a time."""
    remote = _policy_store_target(ctx, store, base_url)
    if remote:
        assert base_url is not None
    else:
        assert store is not None
    try:
        trusted_keys = _read_json(keyring)
        answer_text = answer.read_bytes().decode("utf-8")
        customer_context = _read_json(context) if context else {}
        result = (_policy_api_request(_policy_api_url(base_url), lambda client: client.diagnose_published_phrase(
            at, trusted_keys, answer_text, customer_context=customer_context,
        )) if remote else diagnose_published_phrase_at(
            _policy_store_path(store), at, trusted_keys, answer_text, customer_context,
        ))
    except typer.Exit:
        raise
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError, LockTimeout) as error:
        typer.echo(f"Unable to diagnose phrase against historical policy: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("analyze-rules")
def analyze_policy_rules(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
) -> None:
    """Analyze proposed rules for applicability and conflicting overlaps."""
    try:
        rule_set = _read_json(rules)
        customer_context = _read_json(context) if context else {}
        result = analyze_rules(rule_set, read_draft_snapshot(snapshot), customer_context, as_of)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to analyze rules: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("inspect-evidence")
def inspect_evidence(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    clause: list[str] = typer.Option(None, "--clause", help="Seed clause ID; may be repeated."),
    action: str = typer.Option(None, "--action", help="Ontology action whose rules should be included."),
    depth: int = typer.Option(2, "--depth", min=0, max=10, help="Maximum rule-link traversal depth."),
) -> None:
    """Show draft evidence closure for seed clauses or an action."""
    try:
        rule_set = _read_json(rules)
        result = close_evidence(read_draft_snapshot(snapshot), rule_set, clause or [], action, depth)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to inspect evidence: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("index")
def index_policy(
    snapshot: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    out: Path = typer.Option(..., "--out", help="New local index directory."),
    engine: str = typer.Option("qdrant-edge", "--engine", help="Index engine: qdrant-edge, sqlite, qwen3-dense, or hybrid."),
    model_dir: Path = typer.Option(None, "--model-dir", exists=True, file_okay=False, readable=True,
                                   help="Local Qwen3 Embedding artifact directory for qwen3-dense."),
) -> None:
    """Build a draft snapshot's local lexical or dense candidate index."""
    try:
        manifest = build_index(read_draft_snapshot(snapshot), out, engine, model_dir)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to create index: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Index runtime failed: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(manifest, indent=2))


@app.command("search")
def search_policy(
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    index: Path = typer.Option(..., "--index", exists=True, file_okay=False, readable=True),
    query: str = typer.Option(..., "--query", help="Text to search for."),
    rules: Path = typer.Option(None, "--rules", exists=True, dir_okay=False, readable=True),
    action: str = typer.Option(None, "--action", help="Optional ontology action for closure."),
    limit: int = typer.Option(50, "--limit", min=1, max=1000),
    model_dir: Path = typer.Option(None, "--model-dir", exists=True, file_okay=False, readable=True,
                                   help="Local Qwen3 Embedding artifact directory for dense indexes."),
    reranker_model_dir: Path = typer.Option(None, "--reranker-model-dir", exists=True, file_okay=False, readable=True,
                                            help="Optional local Qwen3 Reranker artifact for candidate ordering."),
) -> None:
    """Find draft policy candidates and optionally close over linked rules."""
    try:
        rule_set = _read_json(rules) if rules else None
        result = search_index(read_draft_snapshot(snapshot), index, query, limit, rule_set, action, model_dir,
                              reranker_model_dir)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to search index: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Search runtime failed: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("analyze-action")
def analyze_policy_action(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    subject: str = typer.Option(..., "--subject"),
    action: str = typer.Option(..., "--action"),
    object_name: str = typer.Option(..., "--object"),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
    assumptions: Path = typer.Option(None, "--assumptions", exists=True, dir_okay=False, readable=True,
                                    help="JSON array of typed predicate constraints."),
    favorable_open_exceptions: bool = typer.Option(
        False, "--favorable-open-exceptions", help="Include inactive scenarios for open exceptions when both states are feasible."
    ),
    required_exception_ids: Path = typer.Option(
        None, "--required-exceptions", exists=True, dir_okay=False, readable=True,
        help="JSON array of exception IDs that must remain active.",
    ),
    assume_exceptions_absent: Path = typer.Option(
        None, "--assume-exceptions-absent", exists=True, dir_okay=False, readable=True,
        help="JSON array of linked exception IDs to assume inactive.",
    ),
    assumption_alternatives: Path = typer.Option(
        None, "--assumption-alternatives", exists=True, dir_okay=False, readable=True,
        help="JSON array of nonempty arrays of alternative typed predicate constraints.",
    ),
) -> None:
    """Analyze a structured action using draft policy rules."""
    try:
        rule_set = _read_json(rules)
        customer_context = _read_json(context) if context else {}
        claim_assumptions = _read_json(assumptions) if assumptions else []
        required_ids = _read_json(required_exception_ids) if required_exception_ids else None
        absent_ids = _read_json(assume_exceptions_absent) if assume_exceptions_absent else None
        alternatives = _read_json(assumption_alternatives) if assumption_alternatives else None
        result = analyze_action(read_draft_snapshot(snapshot), rule_set, subject, action, object_name,
                                customer_context, as_of, claim_assumptions,
                                favorable_open_exceptions=favorable_open_exceptions,
                                required_exception_ids=required_ids,
                                assume_exceptions_absent=absent_ids,
                                assumption_alternatives=alternatives)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to analyze action: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("diagnose-claim")
def diagnose_policy_claim(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    claim: Path = typer.Option(..., "--claim", exists=True, dir_okay=False, readable=True),
    registry: Path = typer.Option(..., "--registry", exists=True, dir_okay=False, readable=True),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
) -> None:
    """Diagnose a caller-structured permission claim against draft rules."""
    try:
        rule_set = _read_json(rules)
        claim_data = _read_json(claim)
        registry_data = _read_json(registry)
        customer_context = _read_json(context) if context else {}
        result = diagnose_claim(read_draft_snapshot(snapshot), rule_set, claim_data, registry_data,
                                customer_context, as_of)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to diagnose claim: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("generate-policy-tests")
def generate_policy_tests(
    rules: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    registry: Path = typer.Option(..., "--registry", exists=True, dir_okay=False, readable=True),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
) -> None:
    """Generate draft structured regression candidates from rules and reviewed facts."""
    try:
        result = generate_policy_test_candidates(
            read_draft_snapshot(snapshot), _read_json(rules), _read_json(registry),
            _read_json(context) if context else {}, as_of,
        )
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to generate policy test candidates: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("run-policy-tests")
def run_policy_test_suite(
    suite: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    rules: Path = typer.Option(..., "--rules", exists=True, dir_okay=False, readable=True),
    snapshot: Path = typer.Option(..., "--snapshot", exists=True, dir_okay=False, readable=True),
    registry: Path = typer.Option(..., "--registry", exists=True, dir_okay=False, readable=True),
    context: Path = typer.Option(None, "--context", exists=True, dir_okay=False, readable=True),
    as_of: str = typer.Option(None, "--as-of", help="Policy date in YYYY-MM-DD format."),
) -> None:
    """Run a two-reviewer policy test suite against the supplied draft bundle."""
    try:
        result = run_reviewed_policy_tests(
            read_draft_snapshot(snapshot), _read_json(rules), _read_json(registry), _read_json(suite),
            _read_json(context) if context else {}, as_of,
        )
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        typer.echo(f"Unable to run reviewed policy tests: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    if result["status"] != "PASS":
        raise typer.Exit(10)


@app.command("score-ensemble")
def score_model_ensemble(
    evidence: Path = typer.Option(..., "--evidence", exists=True, dir_okay=False, readable=True),
    claim: Path = typer.Option(..., "--claim", exists=True, dir_okay=False, readable=True),
    support_model: Path = typer.Option(..., "--support-model", exists=True, file_okay=False, readable=True),
    nli_model: Path = typer.Option(..., "--nli-model", exists=True, file_okay=False, readable=True),
    chunked: bool = typer.Option(False, "--chunked", help="Score support on bounded evidence chunks."),
) -> None:
    """Show independent, uncalibrated support and NLI signals for a selected pair."""
    try:
        evidence_text, claim_text = evidence.read_bytes().decode("utf-8"), claim.read_bytes().decode("utf-8")
        result = diagnose_ensemble(LocalGroundingService(str(support_model)), LocalNliService(str(nli_model)),
                                   evidence_text, claim_text, chunked=chunked)
    except (OSError, UnicodeError, ValueError) as error:
        typer.echo(f"Unable to score ensemble: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Unable to score ensemble: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("compare-duration")
def compare_duration_slots(
    claim: Path = typer.Option(..., "--claim", exists=True, dir_okay=False, readable=True),
    policy: Path = typer.Option(..., "--policy", exists=True, dir_okay=False, readable=True),
) -> None:
    """Compare two caller-bound whole-day predicates without inferring a verdict."""
    try:
        claim_slot = _read_json(claim)
        policy_slot = _read_json(policy)
        result = compare_durations(claim_slot, policy_slot)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to compare durations: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("score-support")
def score_policy_support(
    evidence: Path = typer.Option(..., "--evidence", exists=True, dir_okay=False, readable=True),
    claim: Path = typer.Option(..., "--claim", exists=True, dir_okay=False, readable=True),
    model_dir: Path = typer.Option(..., "--model-dir", exists=True, file_okay=False, readable=True),
    chunked: bool = typer.Option(False, "--chunked", help="Score bounded evidence chunks and return their maximum."),
) -> None:
    """Score a selected evidence/claim pair with local, uncalibrated FactCG."""
    try:
        evidence_text, claim_text = evidence.read_bytes().decode("utf-8"), claim.read_bytes().decode("utf-8")
        if not evidence_text.strip() or not claim_text.strip():
            raise ValueError("Evidence and claim must be nonempty strings.")
        result = score_support(FactCGScorer(model_dir), evidence_text, claim_text, chunked=chunked)
    except (OSError, UnicodeError, ValueError) as error:
        typer.echo(f"Unable to score support: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Unable to score support: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("benchmark-nli")
def benchmark_nli_model(
    suite: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    model_dir: Path = typer.Option(..., "--model-dir", exists=True, file_okay=False, readable=True),
) -> None:
    """Run an opt-in local ModernBERT NLI benchmark; never assigns verdicts."""
    try:
        suite_bytes = suite.read_bytes()
        data = load_yaml(suite_bytes.decode("utf-8"))
        if (not isinstance(data, dict) or set(data) != {"name", "cases"} or
            not isinstance(data["name"], str) or not data["name"].strip()):
            raise ValueError("Benchmark suite must contain name and cases.")
        validate_nli_cases(data["cases"])
        result = benchmark_nli(data["cases"], ModernBertScorer(model_dir))
        result["suite"] = data["name"]
        result["suite_sha256"] = sha256(suite_bytes).hexdigest()
    except (OSError, UnicodeError, ValueError, TypeError, yaml.YAMLError) as error:
        typer.echo(f"Unable to run NLI benchmark: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Unable to run NLI benchmark: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("benchmark-factcg")
def benchmark_factcg(
    suite: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    model_dir: Path = typer.Option(..., "--model-dir", exists=True, file_okay=False, readable=True),
    threshold: float = typer.Option(0.5, "--threshold", min=0, max=1, help="Uncalibrated benchmark threshold."),
) -> None:
    """Run an opt-in local FactCG support benchmark; never assigns verdicts."""
    try:
        suite_bytes = suite.read_bytes()
        data = load_yaml(suite_bytes.decode("utf-8"))
        if (not isinstance(data, dict) or set(data) != {"name", "cases"} or
            not isinstance(data["name"], str) or not data["name"].strip()):
            raise ValueError("Benchmark suite must contain name and cases.")
        validate_benchmark_cases(data["cases"])
        scorer = FactCGScorer(model_dir)
        result = benchmark_cases(data["cases"], scorer, threshold)
        result["suite"] = data["name"]
        result["suite_sha256"] = sha256(suite_bytes).hexdigest()
    except (OSError, UnicodeError, ValueError, TypeError, yaml.YAMLError) as error:
        typer.echo(f"Unable to run FactCG benchmark: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Unable to run FactCG benchmark: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("compare-reviews")
def compare_review_files(
    left: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    right: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
) -> None:
    """Compare independent claim and optional whole-answer label sets."""
    try:
        result = compare_reviews(_read_json(left), _read_json(right))
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to compare reviews: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("adjudicate-reviews")
def adjudicate_review_files(
    left: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    right: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    decisions: Path = typer.Option(..., "--decisions", exists=True, dir_okay=False, readable=True),
    answer_decisions: Path = typer.Option(None, "--answer-decisions", exists=True, dir_okay=False, readable=True),
    adjudicator_id: str = typer.Option(..., "--adjudicator-id", help="Distinct, non-identifying adjudicator ID."),
    out: Path = typer.Option(..., "--out", help="New adjudicated label artifact path."),
) -> None:
    """Resolve disagreements between complete claim and optional answer labels."""
    try:
        artifact = adjudicate_reviews(
            _read_json(left), _read_json(right), adjudicator_id, _read_json(decisions),
            _read_json(answer_decisions) if answer_decisions else None,
        )
        create_new_file_atomic(out, (json.dumps(artifact, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to adjudicate reviews: {error}", err=True)
        raise typer.Exit(2) from error
    summary = {"artifact_sha256": artifact["artifact_sha256"],
               "reviewed_claims": len(artifact["final_labels"]),
               "adjudicated_claims": len(artifact["adjudications"])}
    if artifact["schema_version"] == "1.1":
        summary["reviewed_answers"] = len(artifact.get("final_answer_labels", []))
        summary["adjudicated_answers"] = len(artifact.get("answer_adjudications", []))
    typer.echo(json.dumps(summary))


@app.command("verify-adjudication")
def verify_adjudication_file(
    artifact: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
) -> None:
    """Check an adjudicated label artifact's canonical content hash."""
    try:
        result = verify_adjudication_artifact(_read_json(artifact))
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to verify adjudication artifact: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result))


@app.command("compile-review-eval")
def compile_review_evaluation(
    dataset: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    artifact: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    name: str = typer.Option(..., "--name", help="Name for the resulting evaluation suite."),
    out: Path = typer.Option(..., "--out", help="New .yaml, .yml, or .json suite path."),
    split_datasets: list[Path] = typer.Option(
        [], "--split-dataset", exists=True, dir_okay=False, readable=True,
        help="Repeat for fitting/calibration peers to bind a strict three-split leakage audit.",
    ),
) -> None:
    """Bind frozen claim and direct answer labels into an evaluation suite."""
    try:
        suite = build_claim_evaluation_suite(
            dataset.read_bytes(), _read_json(artifact), name=name,
            split_datasets=[path.read_bytes() for path in split_datasets] if split_datasets else None,
        )
        if out.suffix.lower() == ".json":
            content = (json.dumps(suite, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        elif out.suffix.lower() in {".yaml", ".yml"}:
            content = yaml.safe_dump(suite, allow_unicode=True, sort_keys=False).encode("utf-8")
        else:
            raise ValueError("Output filename must end with .yaml, .yml, or .json.")
        create_new_file_atomic(out, content)
    except (OSError, UnicodeError, ValueError, TypeError, yaml.YAMLError) as error:
        typer.echo(f"Unable to compile review evaluation suite: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps({"suite": name, "cases": len(suite["cases"]),
                           "reviewed_claims": suite["label_provenance"]["reviewed_claims"],
                           "reviewed_answers": suite["label_provenance"].get("reviewed_answers", 0),
                           "dataset_id": suite["label_provenance"]["dataset_id"],
                           "split": suite["label_provenance"]["split"],
                           "answer_labels_included": suite["label_provenance"]["answer_labels_included"],
                           "split_audit_sha256": suite["label_provenance"].get("split_audit", {}).get("sha256")}))


@app.command("validate-review-dataset")
def validate_review_dataset_file(
    dataset: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    require_evaluation_ready: bool = typer.Option(False, "--require-evaluation-ready",
                                                   help="Require frozen policy, split, answers and exact claim spans."),
) -> None:
    """Validate the shared frozen reviewer dataset contract and exact spans."""
    try:
        result = inspect_review_dataset(dataset.read_bytes(), require_evaluation_ready=require_evaluation_ready)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to validate review dataset: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, ensure_ascii=False))


@app.command("validate-eval-splits")
def validate_eval_splits_command(
    datasets: list[Path] = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                                          help="At least two frozen review datasets with declared split assignments."),
    allow_missing_source_groups: bool = typer.Option(
        False, "--allow-missing-source-groups",
        help="Report incomplete source grouping without failing the split gate."),
    allow_missing_splits: bool = typer.Option(
        False, "--allow-missing-splits", help="Allow exploratory audits that do not include all three splits."),
) -> None:
    """Check split-level leakage using opaque source-interaction group IDs."""
    try:
        result = validate_evaluation_splits(
            [(path.name, path.read_bytes()) for path in datasets],
            require_source_groups=not allow_missing_source_groups,
            require_all_splits=not allow_missing_splits,
        )
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        typer.echo(f"Unable to validate evaluation splits: {error}", err=True)
        raise typer.Exit(2) from error
    typer.echo(json.dumps(result, ensure_ascii=False))
    if not result["passed"]:
        raise typer.Exit(10)


@app.command("eval")
def evaluate(
    suite: Path = typer.Argument(exists=True, dir_okay=False, readable=True),
    gates: Path = typer.Option(None, "--gates", exists=True, dir_okay=False, readable=True),
    format: str = typer.Option("json", "--format", help="Output format: json, table, or junit."),
) -> None:
    """Run labelled cases and optional metric gates against the current verifier."""
    if format not in {"json", "table", "junit"}:
        typer.echo("Format must be json, table, or junit.", err=True)
        raise typer.Exit(2)
    try:
        suite_data = load_yaml(suite.read_text(encoding="utf-8"))
        result = evaluate_suite(suite_data)
        if gates:
            result["gates"] = evaluate_gates(result, load_yaml(gates.read_text(encoding="utf-8")))
        validate_evaluation_response(result)
    except (OSError, UnicodeError, ValueError, TypeError, yaml.YAMLError) as error:
        typer.echo(f"Unable to evaluate suite: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Evaluation failed due to an internal response contract error: {error}", err=True)
        raise typer.Exit(3) from error
    if format == "json":
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    elif format == "junit":
        typer.echo(to_junit(result))
    else:
        for case in result["cases"]:
            typer.echo(f"{case['status'].upper():7} {case['id']}")
        for gate in result.get("gates", []):
            typer.echo(f"{'PASS' if gate['passed'] else 'FAIL':7} {gate['gate']}: {gate['measured']}")
            if gate.get("reason"):
                typer.echo(f"        {gate['reason']}")
        typer.echo(f"Metrics: {json.dumps(result['metrics'])}")
    if any(case["status"] != "passed" for case in result["cases"]) or any(not gate["passed"] for gate in result.get("gates", [])):
        raise typer.Exit(10)


@app.command("eval-retrieval")
def evaluate_retrieval_command(
    snapshot: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    dataset: Path = typer.Option(..., "--dataset", exists=True, dir_okay=False, readable=True,
                                 help="JSON query set with adjudicated relevant clause IDs."),
    index_dir: Path = typer.Option(..., "--index-dir", exists=True, file_okay=False, readable=True),
    k: list[int] = typer.Option([5, 10, 20], "--k", min=1, max=1000,
                                help="Ranking cutoff; repeat to report multiple cutoffs."),
    model_dir: Path = typer.Option(None, "--model-dir", exists=True, file_okay=False, readable=True,
                                   help="Local Qwen3 Embedding artifact directory for dense indexes."),
    reranker_model_dir: Path = typer.Option(None, "--reranker-model-dir", exists=True, file_okay=False, readable=True,
                                            help="Optional local Qwen3 Reranker artifact for candidate ordering."),
) -> None:
    """Measure candidate retrieval against relevant clauses; this does not score answers."""
    try:
        snapshot_data = _read_json(snapshot)
        dataset_data = _read_json(dataset)
        if not isinstance(snapshot_data, dict):
            raise ValueError("Snapshot must be a JSON object.")
        result = evaluate_retrieval(snapshot_data, index_dir, dataset_data, k, model_dir, reranker_model_dir)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as error:
        typer.echo(f"Unable to evaluate retrieval: {error}", err=True)
        raise typer.Exit(2) from error
    except RuntimeError as error:
        typer.echo(f"Retrieval evaluation failed: {error}", err=True)
        raise typer.Exit(3) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command()
def validate(path: Path = typer.Argument(exists=True, dir_okay=False, readable=True)) -> None:
    """Validate a saved report against the version 2.0 contract."""
    try:
        report = _read_json(path)
    except (OSError, UnicodeError, ValueError) as error:
        typer.echo(f"Unable to read report: {error}", err=True)
        raise typer.Exit(2) from error
    schema = json.loads(files("grounded").joinpath("report.schema.json").read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(report), key=lambda item: list(map(str, item.absolute_path)))
    if errors:
        for issue in errors:
            location = ".".join(map(str, issue.absolute_path)) or "report"
            typer.echo(f"{location}: {issue.message}", err=True)
        raise typer.Exit(2)
    typer.echo("Report is valid against schema 2.0.")


if __name__ == "__main__":
    app()

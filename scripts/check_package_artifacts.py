"""Build package artifacts and verify their CLI contract, license, and SDK contents."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_FILES = {
    "grounded/cli-interface.json",
    "grounded/cli-interface.schema.json",
    "grounded/request.schema.json",
    "grounded/action-analysis-request.schema.json",
    "grounded/action-analysis-response.schema.json",
    "grounded/claim-diagnostic.schema.json",
    "grounded/policy-ir.schema.json",
    "grounded/policy-publication.schema.json",
    "grounded/policy-publication-v1.0.schema.json",
    "grounded/policy-publication-v1.1.schema.json",
    "grounded/policy-store-backup.schema.json",
    "grounded/policy-store-anchor.schema.json",
    "grounded/review-adjudication.schema.json",
    "grounded/review-dataset.schema.json",
    "grounded/policy-test-run.schema.json",
    "grounded/policy-tests-run-request.schema.json",
    "grounded/impact-review.schema.json",
    "grounded/impact-review-audit-page.schema.json",
    "grounded/client.py",
    "grounded/impact_contract.py",
    "grounded/impact_store.py",
    "grounded/impact_store_postgres.py",
    "grounded/request_ids.py",
    "grounded/request_auth.py",
    "grounded/batch_jobs.py",
    "grounded/telemetry.py",
    "grounded/retrieval_dense.py",
    "grounded_mcp/__init__.py",
    "grounded_mcp/server.py",
}
EXPECTED_SUMMARY = "Conservative policy checks for customer-support AI answers."
REPOSITORY_URL = "https://github.com/KanavjeetS/Grounded-or-Not"


def main() -> int:
    uv = shutil.which("uv")
    if uv is None:
        print("uv is required to build and inspect the project wheel.", file=sys.stderr)
        return 1
    with TemporaryDirectory(prefix="grounded-wheel-") as destination:
        result = subprocess.run(
            [uv, "build", "--sdist", "--wheel", "--out-dir", destination],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            print(result.stdout, end="", file=sys.stderr)
            print(result.stderr, end="", file=sys.stderr)
            return result.returncode
        wheels = list(Path(destination).glob("*.whl"))
        if len(wheels) != 1:
            print(f"Expected one wheel, found {len(wheels)}.", file=sys.stderr)
            return 1
        sdists = list(Path(destination).glob("*.tar.gz"))
        if len(sdists) != 1:
            print(f"Expected one source distribution, found {len(sdists)}.", file=sys.stderr)
            return 1
        try:
            with tarfile.open(sdists[0], "r:gz") as archive:
                license_members = [member for member in archive.getmembers()
                                   if member.isfile() and Path(member.name).name == "LICENSE"]
                if len(license_members) != 1:
                    raise ValueError("Source distribution must include exactly one LICENSE file.")
                license_stream = archive.extractfile(license_members[0])
                if license_stream is None or license_stream.read() != (ROOT / "LICENSE").read_bytes():
                    raise ValueError("Source distribution LICENSE differs from the repository license text.")
        except (OSError, tarfile.TarError, ValueError) as error:
            print(f"Source distribution license validation failed: {error}", file=sys.stderr)
            return 1
        with ZipFile(wheels[0]) as wheel:
            names = set(wheel.namelist())
            missing = sorted(REQUIRED_FILES - names)
            if missing:
                print(f"Wheel is missing required CLI artifacts: {', '.join(missing)}", file=sys.stderr)
                return 1
            contract_bytes = wheel.read("grounded/cli-interface.json")
            schema_bytes = wheel.read("grounded/cli-interface.schema.json")
            request_schema_bytes = wheel.read("grounded/request.schema.json")
            action_analysis_request_schema_bytes = wheel.read("grounded/action-analysis-request.schema.json")
            action_analysis_response_schema_bytes = wheel.read("grounded/action-analysis-response.schema.json")
            claim_diagnostic_schema_bytes = wheel.read("grounded/claim-diagnostic.schema.json")
            policy_ir_schema_bytes = wheel.read("grounded/policy-ir.schema.json")
            policy_publication_schema_bytes = wheel.read("grounded/policy-publication.schema.json")
            legacy_policy_publication_schema_bytes = wheel.read("grounded/policy-publication-v1.0.schema.json")
            legacy_v11_policy_publication_schema_bytes = wheel.read("grounded/policy-publication-v1.1.schema.json")
            policy_store_backup_schema_bytes = wheel.read("grounded/policy-store-backup.schema.json")
            policy_store_anchor_schema_bytes = wheel.read("grounded/policy-store-anchor.schema.json")
            review_adjudication_schema_bytes = wheel.read("grounded/review-adjudication.schema.json")
            review_dataset_schema_bytes = wheel.read("grounded/review-dataset.schema.json")
            policy_test_run_schema_bytes = wheel.read("grounded/policy-test-run.schema.json")
            policy_tests_run_request_schema_bytes = wheel.read("grounded/policy-tests-run-request.schema.json")
            impact_review_audit_page_schema_bytes = wheel.read("grounded/impact-review-audit-page.schema.json")
            metadata_paths = [name for name in names if name.endswith(".dist-info/METADATA")]
            if len(metadata_paths) != 1:
                print(f"Expected one wheel metadata file, found {len(metadata_paths)}.", file=sys.stderr)
                return 1
            metadata = wheel.read(metadata_paths[0]).decode("utf-8")
            license_paths = [name for name in names
                             if name.endswith(".dist-info/licenses/LICENSE")]
            if (len(license_paths) != 1 or
                    wheel.read(license_paths[0]) != (ROOT / "LICENSE").read_bytes()):
                print("Wheel must package the repository's Apache-2.0 license text.", file=sys.stderr)
                return 1
            entry_points_paths = [name for name in names if name.endswith(".dist-info/entry_points.txt")]
            if len(entry_points_paths) != 1:
                print(f"Expected one wheel entry-points file, found {len(entry_points_paths)}.", file=sys.stderr)
                return 1
            entry_points = wheel.read(entry_points_paths[0]).decode("utf-8")
            if "grounded-mcp = grounded_mcp.server:main" not in entry_points:
                print("Wheel does not expose the grounded-mcp console entry point.", file=sys.stderr)
                return 1
            sdk_dependency = any(
                line.startswith("Requires-Dist: httpx") and 'extra == "sdk"' in line
                for line in metadata.splitlines()
            )
            if "Provides-Extra: sdk" not in metadata or not sdk_dependency:
                print("Wheel does not declare the optional httpx dependency for its sdk extra.", file=sys.stderr)
                return 1

        installed_site = Path(destination) / "installed-site"
        installed_site.mkdir()
        with ZipFile(wheels[0]) as wheel:
            wheel.extractall(installed_site)
        probe = (
            "import sys; "
            "from typer.testing import CliRunner; from grounded.cli import app; "
            "from grounded.client import AsyncGroundedClient, GroundedClient; "
            "from grounded_mcp.server import create_server; "
            "from grounded.request_ids import RequestIDMiddleware; from grounded.request_auth import APIKeyAuthMiddleware; "
            "from grounded.telemetry import configure_telemetry; "
            "from grounded.impact_store_postgres import load_impact_reviews; "
            "result = CliRunner().invoke(app, ['interface']); "
            "print(result.stdout, end=''); "
            "print('\\nImported grounded from: ' + sys.modules['grounded'].__file__, file=sys.stderr); "
            "raise SystemExit(result.exit_code)"
        )
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(installed_site)
        result = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=destination,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        actual_contract = result.stdout.replace("\r\n", "\n").rstrip("\n").encode("utf-8")
        expected_contract = contract_bytes.replace(b"\r\n", b"\n").rstrip(b"\n")
        if result.returncode != 0 or actual_contract != expected_contract:
            print("The installed wheel's grounded interface command does not return its packaged contract.", file=sys.stderr)
            print(f"Exit code: {result.returncode}; output bytes: {len(result.stdout.encode('utf-8'))}; contract bytes: {len(contract_bytes)}.", file=sys.stderr)
            print(result.stderr, end="", file=sys.stderr)
            return 1

        tool_result = subprocess.run(
            [uv, "tool", "run", "--python", sys.executable, "--from", str(wheels[0]), "grounded", "interface"],
            cwd=destination,
            capture_output=True,
            text=True,
            check=False,
        )
        installed_contract = tool_result.stdout.replace("\r\n", "\n").rstrip("\n").encode("utf-8")
        if tool_result.returncode != 0 or installed_contract != expected_contract:
            print("The built wheel cannot run grounded interface in an isolated uv tool environment.", file=sys.stderr)
            print(f"Exit code: {tool_result.returncode}; output bytes: {len(tool_result.stdout.encode('utf-8'))}; contract bytes: {len(contract_bytes)}.", file=sys.stderr)
            print(tool_result.stderr, end="", file=sys.stderr)
            return 1

        review_probe = "\n".join((
            "import json",
            "from pathlib import Path",
            "from typer.testing import CliRunner",
            "from grounded.cli import app",
            "from grounded.review_agreement import adjudicate_reviews",
            "dataset_id = 'sha256:' + 'a' * 64",
            "claim_hash = 'b' * 64",
            "def labels(reviewer): return {'schema_version': '1.0', 'dataset_id': dataset_id, 'reviewer_id': reviewer, 'labels': [{'case_id': 'case-1', 'claim_id': 'claim-1', 'claim_sha256': claim_hash, 'label': 'SUPPORTED'}]}",
            "artifact = adjudicate_reviews(labels('reviewer-a'), labels('reviewer-b'), 'reviewer-c', [])",
            "path = Path('adjudicated.json'); path.write_text(json.dumps(artifact), encoding='utf-8')",
            "result = CliRunner().invoke(app, ['verify-adjudication', str(path)])",
            "assert result.exit_code == 0, result.output",
            "assert json.loads(result.stdout)['valid'] is True, result.stdout",
            "print('packaged adjudication verifier passed')",
        ))
        review_result = subprocess.run(
            [sys.executable, "-c", review_probe],
            cwd=destination,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if review_result.returncode != 0 or "packaged adjudication verifier passed" not in review_result.stdout:
            print("The installed wheel cannot produce and verify an adjudication artifact using its packaged schema.", file=sys.stderr)
            print(review_result.stdout, end="", file=sys.stderr)
            print(review_result.stderr, end="", file=sys.stderr)
            return 1

    required_metadata = (
        "License-Expression: Apache-2.0",
        "License-File: LICENSE",
        f"Summary: {EXPECTED_SUMMARY}",
        "Description-Content-Type: text/markdown",
        f"Project-URL: Repository, {REPOSITORY_URL}",
        "# Grounded or Not",
    )
    missing_metadata = [value for value in required_metadata if value not in metadata]
    if missing_metadata:
        print(f"Wheel metadata is missing expected content: {missing_metadata}", file=sys.stderr)
        return 1

    contract = json.loads(contract_bytes)
    schema = json.loads(schema_bytes)
    request_schema = json.loads(request_schema_bytes)
    action_analysis_request_schema = json.loads(action_analysis_request_schema_bytes)
    action_analysis_response_schema = json.loads(action_analysis_response_schema_bytes)
    claim_diagnostic_schema = json.loads(claim_diagnostic_schema_bytes)
    policy_ir_schema = json.loads(policy_ir_schema_bytes)
    policy_publication_schema = json.loads(policy_publication_schema_bytes)
    legacy_policy_publication_schema = json.loads(legacy_policy_publication_schema_bytes)
    legacy_v11_policy_publication_schema = json.loads(legacy_v11_policy_publication_schema_bytes)
    policy_store_backup_schema = json.loads(policy_store_backup_schema_bytes)
    policy_store_anchor_schema = json.loads(policy_store_anchor_schema_bytes)
    review_adjudication_schema = json.loads(review_adjudication_schema_bytes)
    review_dataset_schema = json.loads(review_dataset_schema_bytes)
    policy_test_run_schema = json.loads(policy_test_run_schema_bytes)
    policy_tests_run_request_schema = json.loads(policy_tests_run_request_schema_bytes)
    impact_review_audit_page_schema = json.loads(impact_review_audit_page_schema_bytes)
    Draft202012Validator.check_schema(schema)
    Draft202012Validator.check_schema(request_schema)
    Draft202012Validator.check_schema(action_analysis_request_schema)
    Draft202012Validator.check_schema(action_analysis_response_schema)
    Draft202012Validator.check_schema(claim_diagnostic_schema)
    Draft202012Validator.check_schema(policy_ir_schema)
    Draft202012Validator.check_schema(policy_publication_schema)
    Draft202012Validator.check_schema(legacy_policy_publication_schema)
    Draft202012Validator.check_schema(legacy_v11_policy_publication_schema)
    Draft202012Validator.check_schema(policy_store_backup_schema)
    Draft202012Validator.check_schema(policy_store_anchor_schema)
    Draft202012Validator.check_schema(review_adjudication_schema)
    Draft202012Validator.check_schema(review_dataset_schema)
    Draft202012Validator.check_schema(policy_test_run_schema)
    Draft202012Validator.check_schema(policy_tests_run_request_schema)
    Draft202012Validator.check_schema(impact_review_audit_page_schema)
    Draft202012Validator(schema).validate(contract)
    repository_contract = (ROOT / "schemas" / "cli-interface.json").read_bytes()
    repository_schema = (ROOT / "schemas" / "cli-interface.schema.json").read_bytes()
    repository_request_schema = (ROOT / "schemas" / "request.schema.json").read_bytes()
    repository_action_analysis_request_schema = (ROOT / "schemas" / "action-analysis-request.schema.json").read_bytes()
    repository_action_analysis_response_schema = (ROOT / "schemas" / "action-analysis-response.schema.json").read_bytes()
    repository_claim_diagnostic_schema = (ROOT / "schemas" / "claim-diagnostic.schema.json").read_bytes()
    repository_policy_ir_schema = (ROOT / "schemas" / "policy-ir.schema.json").read_bytes()
    repository_policy_publication_schema = (ROOT / "schemas" / "policy-publication.schema.json").read_bytes()
    repository_legacy_policy_publication_schema = (ROOT / "schemas" / "policy-publication-v1.0.schema.json").read_bytes()
    repository_legacy_v11_policy_publication_schema = (ROOT / "schemas" / "policy-publication-v1.1.schema.json").read_bytes()
    repository_policy_store_backup_schema = (ROOT / "schemas" / "policy-store-backup.schema.json").read_bytes()
    repository_policy_store_anchor_schema = (ROOT / "schemas" / "policy-store-anchor.schema.json").read_bytes()
    repository_review_adjudication_schema = (ROOT / "schemas" / "review-adjudication.schema.json").read_bytes()
    repository_review_dataset_schema = (ROOT / "schemas" / "review-dataset.schema.json").read_bytes()
    repository_policy_test_run_schema = (ROOT / "schemas" / "policy-test-run.schema.json").read_bytes()
    repository_policy_tests_run_request_schema = (ROOT / "schemas" / "policy-tests-run-request.schema.json").read_bytes()
    repository_impact_review_audit_page_schema = (ROOT / "schemas" / "impact-review-audit-page.schema.json").read_bytes()
    if contract_bytes != repository_contract or schema_bytes != repository_schema:
        print("The packaged CLI interface artifacts differ from the repository contracts.", file=sys.stderr)
        return 1
    packaged_request_schema = (ROOT / "packages" / "core" / "grounded" / "request.schema.json").read_bytes()
    packaged_action_analysis_request_schema = (ROOT / "packages" / "core" / "grounded" / "action-analysis-request.schema.json").read_bytes()
    packaged_action_analysis_response_schema = (ROOT / "packages" / "core" / "grounded" / "action-analysis-response.schema.json").read_bytes()
    packaged_claim_diagnostic_schema = (ROOT / "packages" / "core" / "grounded" / "claim-diagnostic.schema.json").read_bytes()
    if request_schema_bytes != repository_request_schema or request_schema_bytes != packaged_request_schema:
        print("The packaged request schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    if (action_analysis_request_schema_bytes != repository_action_analysis_request_schema
            or action_analysis_request_schema_bytes != packaged_action_analysis_request_schema):
        print("The packaged action-analysis request schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    if (action_analysis_response_schema_bytes != repository_action_analysis_response_schema
            or action_analysis_response_schema_bytes != packaged_action_analysis_response_schema):
        print("The packaged action-analysis response schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_policy_test_run_schema = (ROOT / "packages" / "core" / "grounded" / "policy-test-run.schema.json").read_bytes()
    if policy_test_run_schema_bytes != repository_policy_test_run_schema or policy_test_run_schema_bytes != packaged_policy_test_run_schema:
        print("The packaged policy test run schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_policy_tests_run_request_schema = (ROOT / "packages" / "core" / "grounded" / "policy-tests-run-request.schema.json").read_bytes()
    if (policy_tests_run_request_schema_bytes != repository_policy_tests_run_request_schema
            or policy_tests_run_request_schema_bytes != packaged_policy_tests_run_request_schema):
        print("The packaged policy test request schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_impact_review_audit_page_schema = (ROOT / "packages" / "core" / "grounded" / "impact-review-audit-page.schema.json").read_bytes()
    if (impact_review_audit_page_schema_bytes != repository_impact_review_audit_page_schema
            or impact_review_audit_page_schema_bytes != packaged_impact_review_audit_page_schema):
        print("The packaged impact-review audit page schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_policy_ir_schema = (ROOT / "packages" / "core" / "grounded" / "policy-ir.schema.json").read_bytes()
    if policy_ir_schema_bytes != repository_policy_ir_schema or policy_ir_schema_bytes != packaged_policy_ir_schema:
        print("The packaged Policy IR schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_policy_publication_schema = (ROOT / "packages" / "core" / "grounded" / "policy-publication.schema.json").read_bytes()
    if policy_publication_schema_bytes != repository_policy_publication_schema or policy_publication_schema_bytes != packaged_policy_publication_schema:
        print("The packaged policy publication schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_legacy_policy_publication_schema = (ROOT / "packages" / "core" / "grounded" / "policy-publication-v1.0.schema.json").read_bytes()
    if legacy_policy_publication_schema_bytes != repository_legacy_policy_publication_schema or legacy_policy_publication_schema_bytes != packaged_legacy_policy_publication_schema:
        print("The packaged legacy policy publication schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_legacy_v11_policy_publication_schema = (ROOT / "packages" / "core" / "grounded" / "policy-publication-v1.1.schema.json").read_bytes()
    if (legacy_v11_policy_publication_schema_bytes != repository_legacy_v11_policy_publication_schema
            or legacy_v11_policy_publication_schema_bytes != packaged_legacy_v11_policy_publication_schema):
        print("The packaged legacy v1.1 policy publication schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_policy_store_backup_schema = (ROOT / "packages" / "core" / "grounded" / "policy-store-backup.schema.json").read_bytes()
    if (policy_store_backup_schema_bytes != repository_policy_store_backup_schema
            or policy_store_backup_schema_bytes != packaged_policy_store_backup_schema):
        print("The packaged policy store backup schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_policy_store_anchor_schema = (ROOT / "packages" / "core" / "grounded" / "policy-store-anchor.schema.json").read_bytes()
    if (policy_store_anchor_schema_bytes != repository_policy_store_anchor_schema
            or policy_store_anchor_schema_bytes != packaged_policy_store_anchor_schema):
        print("The packaged policy store anchor schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_review_adjudication_schema = (ROOT / "packages" / "core" / "grounded" / "review-adjudication.schema.json").read_bytes()
    if (review_adjudication_schema_bytes != repository_review_adjudication_schema
            or review_adjudication_schema_bytes != packaged_review_adjudication_schema):
        print("The packaged review adjudication schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    packaged_review_dataset_schema = (ROOT / "packages" / "core" / "grounded" / "review-dataset.schema.json").read_bytes()
    if (review_dataset_schema_bytes != repository_review_dataset_schema
            or review_dataset_schema_bytes != packaged_review_dataset_schema):
        print("The packaged review dataset schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    if claim_diagnostic_schema_bytes != repository_claim_diagnostic_schema or claim_diagnostic_schema_bytes != packaged_claim_diagnostic_schema:
        print("The packaged claim diagnostic schema differs from the shared or core package contract.", file=sys.stderr)
        return 1
    print(f"{wheels[0].name} contains the CLI contract, policy artifacts, dense retrieval runtime, tenant-isolated impact review store, durable batch store, OAuth-protected MCP server, HTTP request IDs, opt-in telemetry hooks, and Python SDK.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

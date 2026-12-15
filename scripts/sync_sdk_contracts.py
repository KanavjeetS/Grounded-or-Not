from __future__ import annotations

import argparse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COPIES = {
    ROOT / "apps/dashboard/src/contracts/request.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/request.generated.ts",
    ROOT / "apps/dashboard/src/contracts/report.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/report.generated.ts",
    ROOT / "schemas/request.schema.json": ROOT / "packages/sdk-typescript/src/contracts/request.schema.json",
    ROOT / "schemas/report.schema.json": ROOT / "packages/sdk-typescript/src/contracts/report.schema.json",
    ROOT / "schemas/action-analysis-request.schema.json": ROOT / "packages/sdk-typescript/src/contracts/action-analysis-request.schema.json",
    ROOT / "schemas/action-analysis-response.schema.json": ROOT / "packages/sdk-typescript/src/contracts/action-analysis-response.schema.json",
    ROOT / "apps/dashboard/src/contracts/action-analysis-request.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/action-analysis-request.generated.ts",
    ROOT / "apps/dashboard/src/contracts/action-analysis-response.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/action-analysis-response.generated.ts",
    ROOT / "apps/dashboard/src/contracts/policy-test-run.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/policy-test-run.generated.ts",
    ROOT / "schemas/policy-test-run.schema.json": ROOT / "packages/sdk-typescript/src/contracts/policy-test-run.schema.json",
    ROOT / "apps/dashboard/src/contracts/policy-tests-run-request.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/policy-tests-run-request.generated.ts",
    ROOT / "schemas/policy-tests-run-request.schema.json": ROOT / "packages/sdk-typescript/src/contracts/policy-tests-run-request.schema.json",
    ROOT / "schemas/impact-review.schema.json": ROOT / "packages/sdk-typescript/src/contracts/impact-review.schema.json",
    ROOT / "apps/dashboard/src/contracts/impact-review.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/impact-review.generated.ts",
    ROOT / "schemas/evaluation-response.schema.json": ROOT / "packages/sdk-typescript/src/contracts/evaluation-response.schema.json",
    ROOT / "apps/dashboard/src/contracts/evaluation-response.generated.ts": ROOT / "packages/sdk-typescript/src/contracts/evaluation-response.generated.ts",
}
EXTRA_COPIES = {
    ROOT / "schemas/request.schema.json": ROOT / "packages/core/grounded/request.schema.json",
    ROOT / "schemas/report.schema.json": ROOT / "packages/core/grounded/report.schema.json",
    ROOT / "schemas/evaluation-response.schema.json": ROOT / "packages/core/grounded/evaluation-response.schema.json",
    ROOT / "schemas/impact-review.schema.json": ROOT / "packages/core/grounded/impact-review.schema.json",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync the TypeScript SDK with shared API contracts.")
    parser.add_argument("--check", action="store_true", help="Fail if generated SDK contract files are stale.")
    arguments = parser.parse_args()
    stale: list[Path] = []
    for source, destination in [*COPIES.items(), *EXTRA_COPIES.items()]:
        expected = source.read_bytes()
        if arguments.check:
            if not destination.exists() or destination.read_bytes() != expected:
                stale.append(destination.relative_to(ROOT))
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(expected)
    if stale:
        print("Stale TypeScript SDK contracts:")
        for path in stale:
            print(f"  {path}")
        print("Run `python scripts/sync_sdk_contracts.py` and commit the generated updates.")
        return 1
    if arguments.check:
        print("TypeScript SDK contracts match the shared schemas.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

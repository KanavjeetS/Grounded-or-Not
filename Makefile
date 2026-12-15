.PHONY: test test-python test-dashboard test-sdk

test: test-python test-dashboard test-sdk

test-python:
	uv run --locked --extra dev --extra server pip-audit --progress-spinner off --skip-editable
	uv run --locked --extra dev --extra server ruff check .
	uv run --locked --extra dev --extra server mypy --strict packages/core/grounded apps/mcp_server/grounded_mcp
	uv run --locked --extra dev --extra server python scripts/generate_cli_contract.py --check
	uv run --locked --extra dev --extra server python scripts/check_package_artifacts.py
	uv run --locked --extra dev --extra server python -m pytest --basetemp .pytest-temp

test-dashboard:
	cd apps/dashboard && npm ci && npm audit --audit-level=high && npm run check:contracts && npm run build && npx playwright install chromium && npm run test:e2e

test-sdk:
	python scripts/sync_sdk_contracts.py --check
	cd packages/sdk-typescript && npm ci && npm audit --audit-level=high && npm test && npm run pack:check

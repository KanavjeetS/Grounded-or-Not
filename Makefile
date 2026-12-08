.PHONY: test test-python test-dashboard

test: test-python test-dashboard

test-python:
	uv run --locked --extra dev --extra server ruff check .
	uv run --locked --extra dev --extra server python -m pytest

test-dashboard:
	cd apps/dashboard && npm ci && npm run check:report-types && npm run build && npx playwright install chromium && npm run test:e2e

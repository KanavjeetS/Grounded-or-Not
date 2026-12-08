.PHONY: test test-python test-dashboard

test: test-python test-dashboard

test-python:
	python -m pytest

test-dashboard:
	cd apps/dashboard && npm ci && npm run build && npx playwright install chromium && npm run test:e2e

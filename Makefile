.PHONY: test test-python test-dashboard

test: test-python test-dashboard

test-python:
	uv run --locked --extra dev --extra server pip-audit --progress-spinner off --skip-editable
	uv run --locked --extra dev --extra server ruff check .
	uv run --locked --extra dev --extra server mypy --strict packages/core/grounded/contracts.py packages/core/grounded/ci_output.py packages/core/grounded/aggregation.py packages/core/grounded/replay.py packages/core/grounded/normalization.py packages/core/grounded/segmentation.py packages/core/grounded/policy_diff.py packages/core/grounded/api.py packages/core/grounded/evidence.py packages/core/grounded/slot_validation.py packages/core/grounded/crossrefs.py packages/core/grounded/review_agreement.py packages/core/grounded/symbolic.py packages/core/grounded/rule_analysis.py packages/core/grounded/action_reasoning.py packages/core/grounded/claim_reasoning.py packages/core/grounded/verifier.py packages/core/grounded/policy.py packages/core/grounded/cli.py packages/core/grounded/snapshot_review.py packages/core/grounded/model_review.py packages/core/grounded/retrieval.py packages/core/grounded/docx_ingest.py packages/core/grounded/html_ingest.py packages/core/grounded/grounding_diagnostic.py packages/core/grounded/ensemble_diagnostic.py packages/core/grounded/factcg.py packages/core/grounded/modernbert.py packages/core/grounded/evaluation.py
	uv run --locked --extra dev --extra server python -m pytest

test-dashboard:
	cd apps/dashboard && npm ci && npm audit --audit-level=high && npm run check:contracts && npm run build && npx playwright install chromium && npm run test:e2e

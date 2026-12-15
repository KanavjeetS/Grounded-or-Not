"""Validation for persisted and imported candidate impact-review artifacts."""

from functools import lru_cache
from importlib.resources import files
import json
from typing import Any

from jsonschema import Draft202012Validator


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("impact-review.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_impact_review(review: object, *, index: int = 0) -> dict[str, Any]:
    """Validate the shared schema plus per-review claim identity uniqueness."""
    if not isinstance(review, dict):
        raise ValueError(f"Impact review {index} must be a JSON object.")
    errors = sorted(_validator().iter_errors(review), key=lambda error: list(error.absolute_path))
    if errors:
        error = errors[0]
        location = ".".join(str(part) for part in error.absolute_path) or "root"
        raise ValueError(f"Impact review {index} is malformed at {location}: {error.message}")
    dependencies = review["dependencies"]
    records = dependencies["claims"]
    claim_ids = [record["claim_id"] for record in records]
    if len(claim_ids) != len(set(claim_ids)):
        raise ValueError(f"Impact review {index} contains duplicate claim IDs.")
    return review

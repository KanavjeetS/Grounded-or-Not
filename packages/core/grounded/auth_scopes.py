"""Supported least-privilege API authorization scopes."""

ALLOWED_API_SCOPES = frozenset({
    "api:admin", "api:discover", "evaluation:run", "policy:activate", "policy:install", "policy:prepare",
    "policy:retention",
    "policy:restore",
    "policy:publish", "policy:read", "review:adjudicate", "review:read", "verification:run",
})

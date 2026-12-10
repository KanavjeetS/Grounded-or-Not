# Local parser artifacts

The optional Tier A path uses the pinned English spaCy dependency parser in [tier-a.json](tier-a.json). Install it with `uv sync --extra decomposer`, then pass `--tier-a-decomposer` to `grounded check` or `grounded serve`. The package and model are installed from the pinned lock; runtime does not download model files. The dashboard uses the same core path when its local API is started with that flag.

The parser only proposes separate candidates for a narrow case: one English sentence with two explicit-subject clauses joined by `and` or `but`, no detected conditional phrase, and no detected context reference. Unsupported, shared-subject, ambiguous, or invalid parses keep the existing sentence or list candidate. For accepted splits it may emit exact-span grammatical subject, predicate, and direct-object proposals. These are not semantic actor/action/object bindings. Every parser result is checked by the source-span guard, recorded in report provenance, and remains provisional; no parser result can authorize a verdict.

The model is MIT licensed and its official model documentation says it is trained on written web text. Treat it as an initial deterministic-parser baseline, not as a domain-validated policy claim extractor. Measure clause-splitting precision and recall on the reviewed project corpus before relying on it in production.

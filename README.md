# Grounded or Not

Grounded or Not is a policy verification project for customer support AI. This repository contains an early CLI, local API, dashboard, draft-policy tools, and experimental model diagnostics. The live verifier routes factual claims to review; only exact standalone greetings, empathy, and procedural phrases from a small allowlist are currently marked non-checkworthy. The production roadmap and release gates are in [BUILD_PLAN.md](BUILD_PLAN.md).

## Review the project in five minutes

1. Open the [synthetic sample report](packages/core/grounded/sample_report.json) to see the structured output.
2. Read the [labeled refund cases](eval/suites/refunds-canonical.yaml). They cover an invented shipping benefit, a dropped condition, and an incorrect deadline.
3. Compare the labeled expectations to the verifier's actual verdicts. The current pipeline abstains on candidate claims and routes to human review. A failing synthetic gate is a visible limitation, not a production accuracy result.

**Try the local CLI** with Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv sync --locked
uv run --locked grounded sample
uv run --locked grounded validate packages/core/grounded/sample_report.json
uv run --locked grounded eval eval/suites/refunds-canonical.yaml --format table
```

The evaluation command can exit nonzero when a labeled case fails. Read the output to inspect the gap instead of treating the suite as a passing benchmark. Use synthetic policy and customer data when testing the local dashboard.

## Run the project checks

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22.19 or later. Run `uv sync --extra dev --extra server` to install the Python 3.12 environment from `uv.lock`. From the repository root, run `make test` to execute the Python suite, install the locked dashboard dependencies, check generated request/report types, build the dashboard, install Playwright Chromium, and run its browser tests. On Windows PowerShell, use `./scripts/test.ps1` for the same checks; `./scripts/test.ps1 -PythonOnly` is the Windows CI entry point because browser checks run in the separate dashboard CI job. Node.js 22.19+ and GNU Make are needed for `make test`; the PowerShell script needs Python 3.12, Node.js, and the project dependencies.

The versioned machine-readable CLI surface is generated from the registered Typer commands into [`schemas/cli-interface.json`](schemas/cli-interface.json), validated against [`schemas/cli-interface.schema.json`](schemas/cli-interface.schema.json), and checked in CI. The contract is also shipped in the Python package and can be printed by running `uv run --locked grounded interface`. It includes global options, command parameter types, defaults, allowed values, numeric bounds, path constraints, and exit codes. Run `uv run --locked grounded --version` to print the installed CLI version. After changing CLI commands or options, run `uv run --locked --extra dev --extra server python scripts/generate_cli_contract.py` and commit the updated contract. Use `--check` to detect drift without writing the file.

The shared verification request schema is shipped with the Python package and generates the dashboard request types. CLI commands that read user-provided JSON, dashboard JSON inputs, and raw API request bodies reject duplicate object keys and non-standard numeric values such as `NaN` or `Infinity`; malformed CLI input exits with code 2 and malformed API bodies return 422.

Evaluation suites and gate files use a safe YAML loader in both the CLI and local API. Duplicate explicit keys are rejected at every mapping depth, while YAML merge keys remain supported.

## Run the sample

Install Python 3.12 and Node.js 22.19+, then run:

```powershell
uv sync
.\.venv\Scripts\grounded sample
.\.venv\Scripts\grounded validate packages/core/grounded/sample_report.json
cd apps/dashboard
npm ci
npm run dev
```

To run the dashboard browser regression suite, use `npx playwright install chromium` once in `apps/dashboard`, then run `npm run test:e2e`. The suite starts the local FastAPI and Vite servers, uses synthetic PDF and mocked responses for isolated UI cases, and runs the refund counterexample flow against the real API.

The initial dashboard report uses fictional policy text and is fixed. To submit your own text to the development pipeline, start the API from the repository root in one terminal:

```powershell
uv run --locked --extra server grounded serve --host 127.0.0.1 --port 18091
```

In a second terminal, run `cd apps/dashboard` and `npm run dev`. Vite proxies requests to the local API at port 18091. This development service has no authentication. For the CLI, run `grounded check --policy policy.txt --answer answer.txt --question question.txt`. The question is optional, and `--format table` provides a concise display. The CLI also accepts `--context customer.json` and `--conversation conversation.json`. Conversation turns use the shared request contract: each turn has a `role` (`user` or `assistant`) and string `content`; malformed turns return exit 2. These values are included in the report identity but are not yet used to decide a verdict. By default, `grounded check` returns verdict-specific exit codes: 0 for grounded, 10 for partially grounded, 20 for policy violation, and 30 for needs review. `--fail-on violation` gates only policy violations; `--fail-on partial` gates partial and violating answers; `--fail-on review` gates every non-grounded result. A gate affects the process exit code, not the report verdict. Invalid CLI input returns 2 and runtime/dependency failures return 3. A provisional rule-based sentence segmenter emits source-spanned claim candidates and falls back to the full answer for possible cross-sentence dependencies or a failed source-coverage guard. The guard verifies that all non-whitespace answer text and recognized critical slot spans remain covered by claim spans. The shared report validator rederives duration, date, surface-marker, and normalized money slots from each exact claim source and rejects incomplete or inconsistent supplied slot arrays. Money normalization preserves the literal decimal value and leaves ambiguous currency symbols unresolved. Full-year ISO and month-name dates normalize to ISO calendar dates; ambiguous numeric and relative dates remain unresolved. These checks do not resolve references, prove condition preservation, or perform atomic decomposition. Only exact standalone greetings, empathy, and procedural phrases in a small allowlist receive `NOT_CHECKWORTHY`. A provisional classifier labels questions, explicit leading instructions, hedge markers, and factual candidates for review without changing verdicts; all other candidates receive `ABSTAIN`, factual answers need review, risk is unscored, and reports are marked degraded.

For CI, `grounded check` supports `--format json` (the default), `table`, `junit`, and `sarif`. JUnit contains one test for the answer. SARIF includes findings and, where the claim span is verified, Unicode-code-point locations in the answer file; abstentions are marked for review. JUnit and SARIF messages do not embed the policy or answer text, but SARIF includes the answer file path.

By default the exit codes for `GROUNDED`, `PARTIALLY_GROUNDED`, `POLICY_VIOLATION`, and `NEEDS_REVIEW` are respectively 0, 10, 20, and 30. Invalid input exits 2. `--fail-on` changes only the CI exit policy and JUnit test status, not the report verdict:

| Option | Verdicts that produce a nonzero exit |
| --- | --- |
| `--fail-on violation` | `POLICY_VIOLATION` |
| `--fail-on partial` | `PARTIALLY_GROUNDED`, `POLICY_VIOLATION` |
| `--fail-on review` | `PARTIALLY_GROUNDED`, `POLICY_VIOLATION`, `NEEDS_REVIEW` |

The `violation` and `partial` policies therefore allow a `NEEDS_REVIEW` result to pass; use the default or `--fail-on review` when review should fail the CI gate. For example, `grounded check --policy policy.txt --answer answer.txt --format junit --fail-on review` emits a JUnit report and exits 30 with the current pipeline.

For review, checks expose every nonempty plain-text policy paragraph when there are at most 200. These unranked candidates include exact Unicode code-point offsets into the supplied policy, and are not verified evidence. If the limit is exceeded the report marks retrieval `limit_exceeded` and returns no partial candidate set. The separate snapshot index and rule-closure tools provide additional draft-policy exploration.

Reports from the current pipeline include a SHA-256 hash over [RFC 8785 canonical JSON](https://www.rfc-editor.org/rfc/rfc8785), excluding top-level `timing` and `timings` and `provenance.trace_id` and `provenance.report_hash`. A hash detects content changes; it is not a signature. To replay locally, save the report JSON and an explicit request JSON containing `answer`, `policy`, and any original `question`, `customer_context`, and `conversation`, then run `grounded replay report.json --request request.json`. Replay exits 0 on a match, 10 on a mismatch, 2 for invalid input, and 3 if the report's pipeline version is unavailable. The dashboard can replay its latest check using the inputs retained in that browser session. Inputs are not archived by the application; protect any files containing private policies or transcripts. This is a same-installation comparison of the current degraded pipeline, not the PRD's historical-artifact or two-replica replay guarantee.

The shared answer aggregator has a provisional conservative precedence: any contradiction produces `POLICY_VIOLATION`; otherwise any abstention produces `NEEDS_REVIEW`; otherwise omissions, unsupported or off-topic claims, or missing required facts produce `PARTIALLY_GROUNDED`; supported and non-checkworthy claims produce `GROUNDED`. An empty claim list requires review. Until a reviewed materiality policy exists, it treats all contradictions and missing facts as material, including claims with unknown materiality. Results containing only exact-allowlist non-claim phrases are grounded under the PRD's all-checkworthy-claims condition. Risk scores remain unset until a weighting policy is established. Factual claims still abstain, so the verifier does not make automatic factual verdicts.

Reports extract explicit day and week durations into claim slots, including numeric ranges, comparators, calendar or business-day units, explicit anchors, and half-open Unicode code-point spans. They also preserve source-spanned modality, negation, quantifier, quantity, money, and date markers. Claim `text` can hold normalized wording while optional `source_text` retains the exact answer wording selected by `answer_span`; the CLI and dashboard show both when they differ. Python and dashboard report validation check that answer, duration, anchor, and marker spans select the exact referenced text; slot spans are absolute offsets into the answer. Marker extraction preserves surface text only: it does not infer scope or polarity, normalize monetary values, or resolve dates against `as_of`. Fractional durations and ambiguous anchors remain unresolved. These slots describe the text and do not assert that the duration applies or agrees with the policy. Claim materiality is unclassified until its classifier is available.

For caller-bound duration predicates, run `grounded compare-duration --claim examples/refunds/duration-claim-30.json --policy examples/refunds/duration-policy-14.json`, or use **Compare duration predicates** in the dashboard. Predicates can use a value and comparator or a closed `range` with a null comparator; for example, compare `examples/refunds/duration-claim-range-5-30.json` against `examples/refunds/duration-policy-14.json` to inspect the first day outside the policy bound. The API OpenAPI contract defines both predicate forms and the versioned comparison results. The comparison checks set containment over nonnegative whole days and returns a counterexample where one exists. A scalar predicate missing its comparator, or either predicate missing its anchor, is incomplete; a different variable, calendar basis, or anchor is incomparable. It does not infer the text-to-rule binding or evaluate a full claim, and does not convert business days to calendar days.

## Draft policy snapshots

Run `grounded compile ./policies --out snapshot.json --no-rules` to create a draft from UTF-8 `.txt`, `.pdf`, `.docx`, `.html`, and `.htm` files. Store the output outside the policy folder. Plain-text paragraphs retain zero-based, half-open Unicode code-point spans in the source text. PDF clauses contain page numbers and offsets into extracted text, along with a hash of the original PDF bytes. The default `pypdf` parser handles text-based PDFs. For local OCR, reading order, headings, lists, and table-structure extraction, install the optional extra from the repository root with `uv sync --extra ingest`, then run `grounded compile ./policies --pdf-parser docling --pdf-fallback granite_docling --out snapshot.json --no-rules`. The Granite-Docling pass runs locally for PDFs with pages lacking embedded text or tables meeting the heuristic (at least 8 rows, at least 4 columns, or merged cells). Its model revision is pinned in the snapshot; model and OCR artifacts may need to be downloaded or pre-fetched before an offline run. Pass `--docling-artifacts ./docling-models` to use a local artifact directory. Remote Docling services stay disabled. The dashboard highlights matched Docling element boxes when opening cited PDF evidence; elements that cannot be mapped exactly keep page-only provenance. Fallback triggers are heuristic and extraction confidence is not calibrated, so inspect source pages, extracted clauses, and regions before relying on a draft. In the dashboard's evidence views, select **View source page**, then choose the original PDF; the browser compares its SHA-256 hash with the snapshot before rendering the cited page locally. Compilation rejects encrypted PDFs and pages without extracted text, including blank pages, so missing pages are not silently accepted. It also rejects unsupported file types and existing output files. The snapshot has no rules or approvals. Its content hash checks accidental changes and is not a signature.

To prefetch the standard Docling PDF models and the pinned Granite-Docling weights before moving to an offline host, run these from the repository root after installing the `ingest` extra:

```powershell
uv run --locked --extra ingest docling-tools models download --output-dir ./docling-models
uv run --locked --extra ingest hf download ibm-granite/granite-docling-258M --revision cfc93c2fafd4b19bc7ea2f4206d4579d0ab9de6a --local-dir ./docling-models/ibm-granite--granite-docling-258M
```

Docling resolves the pinned Granite repository from its `repo-id` subfolder under the artifact directory. See the [Docling offline model guide](https://docling-project.github.io/docling/usage/advanced_options/) and the [Hugging Face `hf download` options](https://huggingface.co/docs/huggingface_hub/en/package_reference/cli).

DOCX extraction retains body paragraphs and nested table-cell paragraphs in document order, then appends unique header/footer parts and referenced numbered footnote paragraphs with a hash of the original file and zero-based structural paths. A body path starts with its top-level block index; each table adds row, column, and inner-block indexes, repeating for nested tables. Header/footer paths start with the body-block count sentinel and reserved zero, followed by the section/story slot and inner block path. Footnote paths start with the body-block count sentinel, then the Word footnote ID, a reserved zero, and its paragraph index. Offsets refer to the extracted text, not DOCX bytes. Merged or omitted table cells, comments, tracked revisions, text boxes, and drawings are rejected for manual review rather than silently omitted. Page numbers and a DOCX visual viewer are not available.

HTML extraction retains semantic headings, paragraphs, list items, table cells, and other text blocks in DOM order. Each block has a structural path of zero-based element-child indexes and half-open offsets into the normalized extracted text; the snapshot records the original file hash. Script, style, template, SVG, MathML, canvas, and explicitly hidden subtrees are omitted. CSS layout, external resources, script-generated text, and browser rendering are not evaluated, so inspect the original page before relying on a draft. The dashboard shows the structural path but does not render or highlight the source HTML.

Provide ownership, effective dates, and precedence with `grounded compile ./policies --metadata policy-metadata.json --out snapshot.json --no-rules`. The manifest must list every source using its relative POSIX path and supplies `owner`, an effective interval `[from, to)` (`to` may be `null`), and a nonnegative integer `precedence`. For overlapping rules, precedence is resolved in order: explicit override, narrower `applies_to` segment, higher document rank, then later effective date. Conditions do not create segment precedence. For example:

```json
{
  "schema_version": "0.1",
  "documents": {
    "refunds.html": {
      "owner": "Returns policy team",
      "effective": {"from": "2026-01-01", "to": null},
      "precedence": 10
    }
  }
}
```

See [the metadata schema](schemas/policy-metadata.schema.json) for the exact contract. A manifest with unknown or missing paths, invalid dates, or an empty interval is rejected. Without a manifest, compilation succeeds as a draft and records that ownership, dates, and precedence are unknown. Metadata is retained and integrity-checked in the snapshot, and metadata-only changes appear in `grounded diff`. Structured analysis requires `--as-of` when cited documents carry effective dates. It excludes inactive sources and refuses to decide when a rule cites sources that disagree on activity or rank. For overlapping permission and prohibition rules, explicit overrides win first, followed by narrower `applies_to` segments, higher document rank, and later effective date. Conditions do not create segment precedence. Remaining ties and cyclic overrides remain ambiguous. These resolutions apply to the draft action diagnostic; they do not amount to natural-language answer verification, policy certification, or publication.

The draft compiler proposes boundaries at blank paragraphs and at line-start numbered headings such as `4.2` or `Section 4.2`, including headings separated by a single newline. This is a heuristic, not a verified clause tree: inspect boundaries and attached conditions before using the draft. Snapshots identify the compiler used; older snapshots remain readable and are not rewritten.

The draft Policy IR schema is in `schemas/policy-ir.schema.json`. Run `grounded validate-rules rules.json --snapshot snapshot.json` to check proposed rule types, ontology values, links, source spans, and active precedence against a snapshot. Pass `--as-of YYYY-MM-DD` when cited source documents or rules have effective dates. The command rejects unresolved active overlaps and override cycles. Passing validation does not establish that a rule faithfully represents its source; human review and publication are still required.

Run `grounded analyze-rules rules.json --snapshot snapshot.json --context customer.json --as-of 2026-12-06` to analyze proposed rules using Z3. Context is an optional JSON object keyed by ontology variable. Supply `--as-of` whenever rules or their source documents have effective dates. The result reports whether each rule is applicable, inapplicable, possible with missing context, unsatisfiable, outside its effective period, or unknown. It also lists overlapping permissions and prohibitions for the same action, their explicit exception or override links, and whether explicit override, `applies_to` segment specificity, document rank, or later effective date resolves the overlap. Conditions do not establish segment precedence. Unresolved ties and override cycles remain review cases. The analysis uses a bounded solver resource limit and reports unknown when it cannot decide. It does not certify a policy, and its output is not an answer verdict.

The synthetic refund example exercises this workflow from the repository root:

```powershell
grounded compile examples/refunds/policies --out refund-snapshot.json --no-rules
grounded diff refund-snapshot.json refund-snapshot.json --format table
grounded validate-rules examples/refunds/rules.json --snapshot refund-snapshot.json
grounded analyze-rules examples/refunds/rules.json --snapshot refund-snapshot.json --context examples/refunds/clearance-context.json
grounded analyze-action examples/refunds/rules.json --snapshot refund-snapshot.json --subject customer --action receive_refund --object item --context examples/refunds/clearance-context.json
grounded analyze-action examples/refunds/rules.json --snapshot refund-snapshot.json --subject customer --action receive_refund --object item --context examples/refunds/eligible-context.json --assumptions examples/refunds/claim-30-days.json
grounded diagnose-claim examples/refunds/rules.json --snapshot refund-snapshot.json --claim examples/refunds/structured-claim-30.json --registry examples/refunds/required-facts.json --context examples/refunds/eligible-context.json
grounded inspect-evidence examples/refunds/rules.json --snapshot refund-snapshot.json --action receive_refund
grounded index refund-snapshot.json --out refund-index
grounded search --snapshot refund-snapshot.json --index refund-index --query "unused packaging" --rules examples/refunds/rules.json
```

`inspect-evidence` returns source clauses associated with an action or with one or more `--clause` IDs. It adds rules for reached actions and follows exception and override links in stable order. It also proposes same-document links for explicit singular numbered references such as `Section 4.3` or `§ 4.3`, when exactly one paragraph starts with that number. Missing and ambiguous targets are reported; model scoring is skipped when those issues occur. These links are unreviewed suggestions from a limited pattern matcher: it does not resolve plural references, unnumbered headings, definitions, or cross-document references, and it cannot establish completeness. The default traversal depth is two across rule links and references; `truncated` means reachable links remain beyond that depth.

With the local API and dashboard running, the **Inspect linked evidence** panel accepts the same snapshot and rule JSON files. Enter an action or seed clause to see the linked text and its source offsets.

The optional local index supports Qdrant Edge BM25 and a CPU developer path using SQLite FTS5. Select the backend when creating a new index with `grounded index snapshot.json --out index-dir --engine sqlite` or `--engine qdrant-edge` (the default). SQLite FTS5 is included in the standard Python runtime on supported builds and adds no Python dependency. The manifest records the SQLite runtime version and index fingerprint, so searches reject changed database files and indexes built by a different SQLite runtime. Index creation stores policy text locally, so choose a location with appropriate access controls. If index creation fails, an incomplete directory may remain and must be removed before retrying. Search checks the snapshot ID and indexed clauses. It returns lexical candidates ordered by relevance and clause ID, and when rules are supplied, includes linked exception and override clauses. Index access is serialized across local processes. In the dashboard, select **Search a local lexical index** and enter that directory's path on the machine running the local API. Candidate search currently has no dense embedding, neural reranker, or approved policy semantics, and cannot determine an answer verdict. [Qdrant Edge BM25](https://qdrant.tech/documentation/edge/edge-bm25/) · [SQLite FTS5](https://www.sqlite.org/fts5.html)

`analyze-action` uses Z3 to explore whether a structured subject, action, and object are permitted under the supplied customer context. The **Analyze an action** dashboard panel uses the same analysis. The result includes source spans and illustrative allowed or denied scenarios. Missing context remains open, and numeric variables can declare explicit inclusive `minimum` and `maximum` ontology bounds. The diagnostic uses the supplied draft rules under a closed-world permission model. Overlapping permissions and prohibitions use this precedence order: explicit `overridden_by` relations, narrower `applies_to` segment, higher document rank, then later effective date. Conditions do not create segment precedence. Exception edges compose recursively when they connect opposite rule kinds in the same action scope; cycles and trees deeper than 32 are unsupported. Unresolved conflicts and override cycles remain ambiguous. Cross-action overrides and rejected rules require review and return an unsupported status. Claim diagnosis currently abstains on nested exception trees until their must-mention facts are mapped. Human approval and natural-language answer verification remain separate pending stages.

An optional `--assumptions` JSON array constrains the scenario with typed Policy IR predicates. The second example asks whether eligible regular items can be returned at any point within 30 days. The solver finds allowed and denied scenarios, including a denied day after the 14-day limit. Contradictory context and assumptions produce `INCONSISTENT_ASSUMPTIONS`. These constraints are supplied by the caller; they are not automatically linked to natural-language claims.

`diagnose-claim` accepts a structured permission claim and a caller-supplied required-facts registry. Registry condition references identify active permission rules and zero-based condition indexes; `exception_ids` identifies linked exceptions that must be mentioned. An optional `segments` array identifies required segment variables by `rule_id` and `variable`, referencing a permission's `applies_to` entry. It compares the claim against the supplied rules, then checks whether adding required facts changes the result. Unspecified non-required exceptions can receive a favorable default, which is listed in the analysis. The example finds a counterexample to the 30-day claim. The dashboard offers the same diagnostic in **Analyze an action**. Results are candidates scoped to the supplied draft rules and registry: neither source coverage, registry completeness, nor a natural-language mapping has been verified. This diagnostic does not enable production answer verification.

`grounded review-snapshot --snapshot SNAPSHOT.json --rules RULES.json --answer answer.txt` inspects evidence for provisional claims using a supplied draft snapshot and proposed rules. For up to 200 clauses, it includes all clauses; larger snapshots require `--index INDEX_DIR` and use lexical retrieval followed by linked-rule closure. Closure includes every supplied rule for each reached action, including actions reached through exception or override links. Same-action expansion does not consume the link-depth limit; unvisited links beyond that limit mark the closure truncated. An optional `--action ACTION` adds all supplied rules for that caller-selected action. The dashboard offers this in **Inspect evidence for the answer** after loading a snapshot and rules. When configured, `--support-model FACTCG_DIR --nli-model NLI_DIR` or the dashboard checkbox adds experimental model signals over the retrieved closure and a mapping back to source spans. Model scoring is skipped if retrieval or closure was truncated, and requests beyond eight claims are marked skipped. These are draft evidence candidates with unverified claim/action binding and policy coverage; the response remains `NEEDS_REVIEW` and exits 30.

For a structured solver candidate in the same review, add `--bindings examples/refunds/answer-30-bindings.json --context examples/refunds/eligible-context.json` with `--answer examples/refunds/answer-30-days.txt` and the refund snapshot and rules. Each binding identifies a provisional `claim_id`, its exact current `text`, a structured permission `claim`, and a caller-supplied required-facts `registry`; stale or duplicate bindings are rejected. Dated rules also require `--as-of YYYY-MM-DD`. The dashboard accepts the same binding array, context and date in the snapshot review panel. The structured candidate and any model observations are shown independently: neither the text-to-structure binding nor registry coverage has been approved, and the signals are not reconciled into a production verdict.

To see the clearance counterexample for the 30-day answer, compile the refund fixture and review it against the clearance customer facts:

```powershell
grounded compile examples/refunds/policies --out refund-snapshot.json --no-rules
grounded review-snapshot --snapshot refund-snapshot.json --rules examples/refunds/rules.json --answer examples/refunds/answer-30-days.txt --action receive_refund --bindings examples/refunds/answer-30-bindings.json --context examples/refunds/clearance-context.json
```

The review includes clauses 4.2 and 4.3 and a denied scenario blocked by rule `refunds/R-4.3`. Its structured subdiagnostic is `CONTRADICTED`; the outer answer verdict remains `NEEDS_REVIEW` because the policy is still a draft and the natural-language claim binding is caller-supplied and unverified. Load the same snapshot, rules, answer, binding and clearance context in the dashboard's **Inspect evidence for the answer** panel to inspect the same diagnostic and source clauses. This demonstrates the current rule-analysis path, not an automatically approved `POLICY_VIOLATION` decision.

`grounded diff BEFORE AFTER` and the dashboard's **Compare snapshots** view compare validated draft snapshots. Documents are classified by extracted-text hash and, for binary or markup sources, original file hash, so a source byte change is reported even when its extracted text is identical. Clauses are matched by exact text and occurrence within the same document, with page references or structural paths retained where available. Edited text is shown as an addition and a removal, and duplicate occurrences are paired in source order. This is a text and file-identity comparison, not semantic change detection or downstream impact analysis.

Optionally supply `--before-rules BEFORE_RULES.json --after-rules AFTER_RULES.json`, or load both files in the dashboard, to compare proposed rule sets as well. Each set is validated against its respective snapshot. Rules are matched by ID and ontology entries by variable name; changed fields and full before/after values are reported. Structural changes include review metadata, source references, and array ordering, and do not establish a semantic change or policy approval.

For alternative eligibility paths, the registry may include `alternatives`, a nonempty array of groups. Each group contains `conditions` and `segments` arrays with the same reference formats as the top-level registry, and must contain at least one reference. All references within a group are required together, while satisfying any one group satisfies the alternatives requirement. Top-level references remain required in every path; exception IDs are currently top-level only. The conditioned analysis reports the resolved alternative predicates used by the solver.

## Evaluate the verifier

Run the synthetic canonical cases with `grounded eval eval/suites/refunds-canonical.yaml --format table`. Use `--format json` for machine-readable case outcomes and the confusion matrix, or `--format junit` for CI. The command exits with 10 when a case fails or is skipped, and 2 for an invalid suite or configuration. The replay case is skipped until a two-replica replay harness exists.

Label each evaluated case with `material_violation: true` or `false` independently of `expected_answer`; a material omission may have a partially grounded answer label. Optionally add a `domain` string to report per-domain counts and rates. Older suites without labels use the expected policy-violation verdict as a provisional fallback, and report label coverage. Unsafe-pass gates and `min_material_violation_answers` require explicit labels for every evaluated case; all configured gates fail if any case is skipped. Gates can include `min_automatic_coverage`, `max_unsafe_pass_upper_95`, and an integer `min_material_violation_answers` such as 300. A confidence bound requires independent, representative samples; the synthetic suite cannot establish production quality.

For reviewer agreement, have two reviewers independently label the same fixed claim dataset, then run `grounded compare-reviews reviewer-a.json reviewer-b.json` or use **Compare reviewer labels** in the dashboard. Each file has this shape (the hashes below are illustrative):

```json
{
  "schema_version": "1.0",
  "dataset_id": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "reviewer_id": "reviewer-a",
  "labels": [{
    "case_id": "case-001",
    "claim_id": "c1",
    "claim_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "label": "SUPPORTED"
  }]
}
```

Use the SHA-256 of the exact frozen dataset file bytes for `dataset_id` and of the exact UTF-8 claim text for `claim_sha256`; both reviewers must use the same inputs and unique reviewer IDs. The tool checks matching supplied hashes and IDs, reports unmatched claims and disagreements, and computes nominal Cohen's κ over paired claims. κ is undefined when there are no pairs or chance agreement is 1. It does not verify the hashes against source data, reviewer identity, blinding, independent work, or adjudicated correctness. Hashes and identifiers can still be sensitive; protect label files and use non-identifying IDs.

For an opt-in model smoke benchmark, install `pip install -e ".[benchmark]"` and obtain the [MIT-licensed FactCG checkpoint](https://huggingface.co/yaxili96/FactCG-DeBERTa-v3-Large) at revision `0430e3509dbd28d2dff7a117c0eae25359ff3e80` in a local directory. For example, use `huggingface-cli download yaxili96/FactCG-DeBERTa-v3-Large --revision 0430e3509dbd28d2dff7a117c0eae25359ff3e80 --include config.json tokenizer.json tokenizer_config.json special_tokens_map.json added_tokens.json spm.model model.safetensors --local-dir MODEL_DIR`. Then run `grounded benchmark-factcg eval/suites/factcg-synthetic.yaml --model-dir MODEL_DIR`. Inference is local-only, uses one CPU thread and the upstream prompt and support-class score, and validates SHA-256 hashes for the checkpoint and tokenizer files. Runtime metadata includes a deterministic SHA-256 fingerprint of the pinned filename-to-hash manifest. Inputs beyond 512 tokens are rejected instead of silently truncated. The default 0.5 cutoff is an uncalibrated benchmark setting; this synthetic smoke suite is not release evidence and scores are not used to assign production verdicts. The model files are external to Git and require approximately 1.8 GB of storage.

To inspect a single pair, use `grounded score-support --evidence evidence.txt --claim claim.txt --model-dir MODEL_DIR`. For the dashboard, install both extras with `pip install -e ".[server,benchmark]"`, set `GROUNDED_FACTCG_MODEL_DIR` to the local model directory before starting the API, then open **Inspect a support score**. For example, in PowerShell set `$env:GROUNDED_FACTCG_MODEL_DIR = "C:\path\to\MODEL_DIR"` in the API terminal. The API reads this setting at startup, loads the model on the first diagnostic request, and serializes inference within each process. The endpoint accepts evidence and claim text, not a client-supplied model path. A raw, uncalibrated support score is not a claim verdict, and this experiment does not change the `check` report.

For long evidence, add `--chunked` or select **Score long evidence in chunks**. The diagnostic builds up to 32 bounded, non-overlapping windows using paragraph boundaries and splits oversized paragraphs when needed. It reports every chunk's half-open Unicode code-point offsets and score, with the maximum as the aggregate and the earliest chunk winning ties. The full claim must fit in each window; inputs exceeding the limits are rejected. Chunking can separate an exception or other context from the highest-scoring window, so the maximum is an experimental signal and does not establish policy support.

An independent three-way NLI smoke benchmark uses the [Apache-2.0 ModernBERT NLI checkpoint](https://huggingface.co/tasksource/ModernBERT-large-nli) at revision `ca476cb923a8637073d4ceb0f19f7fc236e260d4`. Install `pip install -e ".[benchmark-nli]"` in a separate environment from the FactCG benchmark because the experiments currently pin different Transformers versions. Download `config.json`, `tokenizer.json`, `tokenizer_config.json`, `special_tokens_map.json`, and `model.safetensors` from that revision into a local directory, then run `grounded benchmark-nli eval/suites/nli-synthetic.yaml --model-dir MODEL_DIR`. All model files are hash checked and inference is offline, with one CPU thread and no silent truncation. Runtime metadata includes a deterministic SHA-256 fingerprint of the pinned filename-to-hash manifest. The output reports raw three-way scores and an uncalibrated argmax only for the benchmark; it is not connected to claim verdicts or evidence of production accuracy.

For experiments requiring both adapters in one environment, `pip install -e ".[benchmark-combined]"` pins the newer NLI runtime and includes FactCG's tokenizer dependency. A small local compatibility run produced the same FactCG smoke-test classifications but slightly different raw scores from the older runtime. Runtime versions therefore remain part of the experiment identity and are not interchangeable for replay or threshold calibration.

To view both signals for a selected pair, run `grounded score-ensemble --evidence evidence.txt --claim claim.txt --support-model FACTCG_DIR --nli-model NLI_DIR`. For the dashboard, install `pip install -e ".[server,benchmark-combined]"` and set both `GROUNDED_FACTCG_MODEL_DIR` and `GROUNDED_NLI_MODEL_DIR` in the API process before startup, then select **Include three-way NLI scores** in the support-score panel. Both models are loaded lazily, require their pinned local files, and each retains an in-process model instance. The NLI model scores the entire selected evidence and claim without truncation and rejects input beyond its 2,048-token limit; optional support chunking does not change that NLI limit. The output contains independent, uncalibrated scores, not an aggregate verdict. Evidence selection, policy coverage, calibration, and model disagreement still require the planned verification pipeline.

To inspect model signals alongside provisional claims in an answer, select **Include experimental model observations** in the Playground or run `grounded review-models --policy policy.txt --answer answer.txt --support-model FACTCG_DIR --nli-model NLI_DIR`. The response wraps the ordinary review report and a separate analysis that scores at most eight provisional claims against the entire supplied policy, using chunked support and whole-policy NLI. Unavailable, oversized, and skipped cases are identified per claim. These observations are uncalibrated and do not change `ABSTAIN`, `NEEDS_REVIEW`, the report hash, or replay; the model observations themselves are not covered by that replay. The CLI exits 30 because the report still requires review.

Optional `--gates gates.yaml` accepts `min_answer_accuracy`, `max_abstention_rate`, `max_unsafe_pass_rate`, and `max_unsafe_pass_upper_95` as fractions between 0 and 1. A gate with no measurable denominator fails. The unsafe-pass rate uses cases labelled `POLICY_VIOLATION` as its denominator. Its one-sided exact 95% upper bound assumes independent, representative samples. The synthetic suite is a regression fixture and does not provide the adjudicated real-answer dataset required for release. The dashboard's evaluation panel accepts the same suite and gate files.

The versioned request and report contracts are in `schemas/`. The report schema is also packaged with the CLI. Run `python -m pip install -e ".[dev,server]"` followed by `python -m pytest tests` to check the pipeline and contracts.

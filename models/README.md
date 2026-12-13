# Local parser artifacts

## License inventory

The repository's Apache-2.0 license applies to project code. It does not relicense model weights, tokenizers, training data, or third-party software. The following inventory records known upstream license declarations and revisions or artifact pins; check each upstream card and any applicable terms again before redistributing artifacts or offering a hosted service.

| Artifact | Pinned revision | Upstream license | Project use | Source |
| --- | --- | --- | --- | --- |
| spaCy `en_core_web_sm` 3.8.0 | Wheel SHA-256 recorded in [tier-a.json](tier-a.json) | MIT | Optional English dependency parser | [Model release](https://github.com/explosion/spacy-models/releases/tag/en_core_web_sm-3.8.0) |
| `yaxili96/FactCG-DeBERTa-v3-Large` | `0430e3509dbd28d2dff7a117c0eae25359ff3e80` | MIT | Optional local support-scoring benchmark | [Model card](https://huggingface.co/yaxili96/FactCG-DeBERTa-v3-Large/tree/0430e3509dbd28d2dff7a117c0eae25359ff3e80) |
| `tasksource/ModernBERT-large-nli` | `ca476cb923a8637073d4ceb0f19f7fc236e260d4` | Apache-2.0 | Optional local three-way NLI benchmark | [Model card](https://huggingface.co/tasksource/ModernBERT-large-nli/tree/ca476cb923a8637073d4ceb0f19f7fc236e260d4) |
| `Qwen/Qwen3-Embedding-0.6B` | `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3` | Apache-2.0 | Optional dense retrieval | [Model card](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B/tree/97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3) |
| `Qwen/Qwen3-Reranker-0.6B` | `e61197ed45024b0ed8a2d74b80b4d909f1255473` | Apache-2.0 | Optional retrieval candidate ordering | [Model card](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B/tree/e61197ed45024b0ed8a2d74b80b4d909f1255473) |
| `ibm-granite/granite-docling-258M` | `cfc93c2fafd4b19bc7ea2f4206d4579d0ab9de6a` | Apache-2.0 | Optional Docling fallback for selected PDF pages | [Model card](https://huggingface.co/ibm-granite/granite-docling-258M/tree/cfc93c2fafd4b19bc7ea2f4206d4579d0ab9de6a) |

## Docling parser artifacts

The pinned Docling package (`docling==2.157.0`) is MIT-licensed ([project license](https://github.com/docling-project/docling/blob/main/LICENSE)). In this project, the PDF pipeline explicitly enables OCR and table structure and uses Docling layout detection. Its dependency defaults resolve these additional artifacts:

| Artifact | Revision or selector | Upstream license declaration | Project use and remaining checks | Source |
| --- | --- | --- | --- | --- |
| `docling-project/docling-layout-heron` | `main` (moving; not pinned by this repository) | Apache-2.0 | Default layout analysis; capture and pin the deployed commit and hashes | [Model card](https://huggingface.co/docling-project/docling-layout-heron) |
| TableFormer in `docling-project/docling-models` | `v2.3.0` (Docling source pin) | Hugging Face lists CDLA-Permissive-2.0 and Apache-2.0 for the repository; confirm which terms apply to the selected model files | Table structure; record the selected file hashes and review the full license notices | [Model repository](https://huggingface.co/docling-project/docling-models/tree/v2.3.0) |
| RapidOCR OCR weights | `rapidocr==3.10.1`; model registry defaults use versioned sources, while selected models depend on runtime engine and language | RapidOCR declares registered PaddleOCR-derived model weights Apache-2.0 | OCR is enabled with Docling's automatic engine selection; capture the actual engine, model file hashes, and dictionary/font notices for each deployment | [RapidOCR model license notice](https://github.com/RapidAI/RapidOCR/blob/main/python/MODEL_LICENSES.md), [model registry](https://github.com/RapidAI/RapidOCR/blob/main/python/rapidocr/default_models.yaml) |
| `docling-project/CodeFormulaV2` | `main` (moving) | CDLA-Permissive-2.0 | Code and formula enrichment is disabled by the current project pipeline; do not prefetch or redistribute without recording a commit and review | [Model card](https://huggingface.co/docling-project/CodeFormulaV2) |

Docling v2.157's default `docling-tools models download` command also prefetches a picture classifier and a form-field classifier ([pinned source](https://github.com/docling-project/docling/blob/v2.157.0/docling/cli/models.py#L133-L140)). Picture classification and form-field extraction are disabled by this project's current PDF options; the form-field model's license and the exact picture-classifier revision still need review before those features or the full default cache are enabled or redistributed. The OCR auto selector can choose different engines across hosts, so installed Python package versions alone do not identify the OCR artifacts in use. Capture artifact commit/release identifiers and hashes from the deployed cache, then complete the remaining license and attribution review before redistributing a Docling cache or making a commercial deployment decision. Model-card license declarations do not establish the licenses or provenance of every training dataset. Dataset provenance and terms for all selected models remain a separate review item.

These are upstream declarations, not legal advice or a substitute for reviewing the full terms. Avoid bundling model artifacts in source distributions or containers unless the model's license, attribution, and redistribution conditions have been checked.

The optional Tier A path uses the pinned English spaCy dependency parser in [tier-a.json](tier-a.json). Install it with `uv sync --extra decomposer`, then pass `--tier-a-decomposer` to `grounded check` or `grounded serve`. The package and model are installed from the pinned lock; runtime does not download model files. The dashboard uses the same core path when its local API is started with that flag.

The parser only proposes separate candidates for a narrow case: one English sentence with two explicit-subject clauses joined by `and` or `but`, no detected conditional phrase, and no detected context reference. Unsupported, shared-subject, ambiguous, or invalid parses keep the existing sentence or list candidate. For accepted splits it may emit exact-span grammatical subject, predicate, and direct-object proposals. These are not semantic actor/action/object bindings. Every parser result is checked by the source-span guard, recorded in report provenance, and remains provisional; no parser result can authorize a verdict.

The model is MIT licensed and its official model documentation says it is trained on written web text. Treat it as an initial deterministic-parser baseline, not as a domain-validated policy claim extractor. Measure clause-splitting precision and recall on the reviewed project corpus before relying on it in production.

## Candidate reranking

The optional [Qwen3 Reranker manifest](retrieval-qwen3-reranker.json) pins the Apache-2.0 `Qwen/Qwen3-Reranker-0.6B` artifact. Download it at the recorded revision with `hf download Qwen/Qwen3-Reranker-0.6B --revision e61197ed45024b0ed8a2d74b80b4d909f1255473 --local-dir MODEL_DIR`, then copy the manifest to `MODEL_DIR/grounded-model.json`. Runtime verifies the pinned weight and tokenizer SHA-256 values and fingerprints all local files. Search and retrieval evaluation can rerank at most 100 already retrieved clause candidates using the upstream yes/no next-token probability. This is only candidate ordering; scores are not calibrated and never determine claim verdicts. The model loads on CPU in offline mode and needs roughly 1.2 GB of artifact storage plus runtime memory. Keep it optional until representative, adjudicated query-to-clause labels show the effect on recall and ranking metrics.

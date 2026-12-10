"""Optional, local dependency-parser path for clear coordinated clauses."""

from functools import lru_cache
from hashlib import sha256
from importlib import metadata
from pathlib import Path
from typing import Any

from grounded.conditions import extract_condition_spans
from grounded.decomposition_guards import extract_context_references
from grounded.segmentation import segment_answer


@lru_cache(maxsize=1)
def load_tier_a_parser() -> tuple[Any, str]:
    """Load the locked English parser and fingerprint its installed artifact."""
    try:
        import spacy
    except ImportError as error:
        raise RuntimeError(
            "Tier A decomposition requires the optional parser dependencies. Install with `uv sync --extra decomposer`."
        ) from error

    try:
        nlp = spacy.load(
            "en_core_web_sm",
            disable=["ner"],
        )
        model_version = str(nlp.meta["version"])
        spacy_version = metadata.version("spacy")
        distribution = metadata.distribution("en-core-web-sm")
        files = distribution.files
    except (ImportError, KeyError, OSError, metadata.PackageNotFoundError) as error:
        raise RuntimeError(
            "Tier A parser artifacts are unavailable or incomplete. Install with `uv sync --extra decomposer`."
        ) from error
    if model_version != "3.8.0" or not spacy_version.startswith("3.8."):
        raise RuntimeError(
            f"Unsupported Tier A parser versions: en_core_web_sm={model_version}, spaCy={spacy_version}."
        )
    if not nlp.has_pipe("parser") or files is None:
        raise RuntimeError("Tier A parser package does not contain the expected dependency parser artifact.")

    digest = sha256()
    for entry in sorted(files, key=str):
        path = Path(str(distribution.locate_file(entry)))
        if not path.is_file():
            raise RuntimeError(f"Tier A parser artifact file is missing: {entry}.")
        digest.update(str(entry).replace("\\", "/").encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    identity = f"en_core_web_sm@{model_version};spacy@{spacy_version};sha256:{digest.hexdigest()}"
    return nlp, identity


def decompose_clear_coordination(answer: str, nlp: Any) -> dict[str, Any] | None:
    """Split one clear, source-preserving independent-clause coordination."""
    baseline = segment_answer(answer)
    if (baseline["method"] != "full_answer_fallback"
            or baseline["reason"] != "No independent sentence boundary was selected."):
        return None
    if extract_context_references(answer) or extract_condition_spans(answer):
        return None
    try:
        document = nlp(answer)
        sentences = list(document.sents)
    except (ValueError, RuntimeError, OSError):
        return None
    if document.text != answer or len(sentences) != 1:
        return None

    coordinations = [
        token for token in document
        if token.dep_ == "conj" and token.pos_ in {"ADJ", "AUX", "VERB"}
    ]
    if len(coordinations) != 1:
        return None
    conjunct = coordinations[0]
    host = conjunct.head
    subject_dependencies = {"nsubj", "nsubjpass", "csubj", "csubjpass"}
    if not any(child.dep_ in subject_dependencies for child in host.children):
        return None
    if not any(child.dep_ in subject_dependencies for child in conjunct.children):
        return None

    connectors = [
        token for token in document
        if token.dep_ == "cc" and token.text.casefold() in {"and", "but"}
        and token.head.i in {host.i, conjunct.i}
        and min(host.i, conjunct.i) < token.i < max(host.i, conjunct.i)
    ]
    if len(connectors) != 1:
        return None
    connector = connectors[0]
    if connector.idx <= 0 or connector.idx >= len(answer):
        return None

    first_end = connector.idx
    while first_end > 0 and answer[first_end - 1].isspace():
        first_end -= 1
    if first_end <= 0 or not answer[connector.idx:].strip():
        return None
    spans = [[0, first_end], [connector.idx, len(answer)]]
    return {
        "method": "dependency_parser_candidates",
        "reason": "A pinned local dependency parser found two explicit-subject clauses joined by and/but; semantics remain unverified.",
        "spans": spans,
    }

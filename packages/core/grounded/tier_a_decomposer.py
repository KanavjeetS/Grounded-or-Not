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
    first_subjects = [child for child in host.children if child.dep_ in subject_dependencies]
    second_subjects = [child for child in conjunct.children if child.dep_ in subject_dependencies]
    if len(first_subjects) != 1 or len(second_subjects) > 1:
        return None

    shared_subject_text: str | None = None
    shared_auxiliary_text: str | None = None
    if not second_subjects:
        # A coordinated verb may inherit its subject and one affirmative modal
        # from the host. Other inherited auxiliaries and negation can change
        # the second predicate's meaning or inflection.
        if (conjunct.pos_ != "VERB"
                or first_subjects[0].dep_ not in {"nsubj", "nsubjpass"}
                or first_subjects[0].pos_ not in {"NOUN", "PROPN"}
                or any(child.dep_ in {"auxpass", "neg"} for child in host.children)
                or any(child.dep_ in {"aux", "auxpass", "neg"} for child in conjunct.children)):
            return None
        host_auxiliaries = [child for child in host.children if child.dep_ == "aux"]
        if host_auxiliaries:
            if len(host_auxiliaries) != 1 or host_auxiliaries[0].lemma_.casefold() not in {
                "can", "may", "must", "shall", "should", "will",
            }:
                return None
            shared_auxiliary_text = answer[
                host_auxiliaries[0].idx:host_auxiliaries[0].idx + len(host_auxiliaries[0].text)
            ]
        subject_span = _token_span(list(first_subjects[0].subtree))
        if subject_span is None or subject_span[0] >= host.idx or subject_span[1] > host.idx:
            return None
        shared_subject_text = answer[subject_span[0]:subject_span[1]]
        if (not shared_subject_text.strip()
                or extract_context_references(shared_subject_text)
                or any(token.dep_ == "conj" for token in first_subjects[0].subtree)):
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
    role_slots = [
        _syntactic_roles(answer, host, first_subjects[0], 0, first_end),
        _syntactic_roles(answer, conjunct, second_subjects[0] if second_subjects else None,
                         connector.idx, len(answer)),
    ]
    reason = (
        "A pinned local dependency parser carried a shared noun subject and affirmative modal into the second normalized candidate; semantics remain unverified."
        if shared_auxiliary_text is not None else
        "A pinned local dependency parser carried a shared noun subject into the second normalized candidate; semantics remain unverified."
        if shared_subject_text is not None else
        "A pinned local dependency parser found two coordinated predicates; semantics remain unverified."
    )
    result = {
        "method": "dependency_parser_candidates",
        "reason": reason,
        "spans": spans,
        "syntactic_slots": role_slots,
    }
    if shared_subject_text is not None:
        result["shared_subject_text"] = shared_subject_text
    if shared_auxiliary_text is not None:
        result["shared_auxiliary_text"] = shared_auxiliary_text
    return result


def _syntactic_roles(answer: str, predicate: Any, subject: Any | None, start: int, end: int) -> list[dict[str, Any]]:
    """Return exact spans for simple grammatical subject, predicate and direct object roles."""
    roles: list[dict[str, Any]] = []
    if subject is not None:
        subject_tokens = list(subject.subtree)
        if any(token.dep_ == "conj" for token in subject_tokens):
            return roles
        subject_span = _token_span(subject_tokens)
        if subject_span is None or subject_span[0] < start or subject_span[1] > end:
            return roles
        roles.append(_role(answer, "subject", subject_span))

    predicate_tokens = [predicate]
    predicate_tokens.extend(
        child for child in predicate.children
        if child.dep_ in {"aux", "auxpass", "neg", "prt"}
    )
    if predicate.pos_ == "AUX":
        predicate_tokens.extend(
            child for child in predicate.children if child.dep_ in {"acomp", "attr"}
        )
    predicate_span = _token_span(predicate_tokens)
    if predicate_span is not None and start <= predicate_span[0] < predicate_span[1] <= end:
        roles.append(_role(answer, "predicate", predicate_span))

    objects = [child for child in predicate.children if child.dep_ in {"dobj", "obj"}]
    if len(objects) == 1:
        object_span = _token_span(list(objects[0].subtree))
        if object_span is not None and start <= object_span[0] < object_span[1] <= end:
            roles.append(_role(answer, "object", object_span))
    return roles


def _token_span(tokens: list[Any]) -> tuple[int, int] | None:
    if not tokens:
        return None
    return min(token.idx for token in tokens), max(token.idx + len(token.text) for token in tokens)


def _role(answer: str, name: str, span: tuple[int, int]) -> dict[str, Any]:
    role_start, role_end = span
    return {
        "role": name,
        "text": answer[role_start:role_end],
        "span": [role_start, role_end],
    }

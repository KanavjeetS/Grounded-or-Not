"""Calibrate and evaluate the entailment stage on labelled claim/excerpt pairs.

Usage::

    python -m grounded.entailment_eval calibrate --dev eval/entailment/dev.jsonl \\
        --out eval/entailment/calibration-lexical.json
    python -m grounded.entailment_eval evaluate --cases eval/entailment/test.jsonl \\
        --thresholds eval/entailment/calibration-lexical.json \\
        --out eval/results/entailment-heldout-lexical.json

``calibrate`` reads only the dev split. ``evaluate`` compares the current
deterministic verifier (baseline) with the verifier plus the entailment stage,
using the same claim -> answer verdict path the API uses, and reports per-label
precision/recall, unsafe-pass rate, abstention and calibration.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import itertools
import json
from pathlib import Path
import sys
from typing import Any, Callable, Iterable, Sequence

from grounded.aggregation import aggregate_answer
from grounded.entailment import (
    LEXICAL_THRESHOLDS,
    UNCALIBRATED_NLI_THRESHOLDS,
    EntailmentBackend,
    EntailmentScores,
    EntailmentStage,
    LexicalConsistencyBackend,
    NliEntailmentBackend,
    StageThresholds,
    claim_blockers,
    apply_entailment_stage,
)
from grounded.evaluation import unsafe_pass_upper_bound
from grounded.verifier import PIPELINE_VERSION, verify

SCHEMA_VERSION = "1.0"
GOLD_LABELS = ("supported", "contradicted", "not_mentioned")
PREDICTION_LABELS = (*GOLD_LABELS, "abstain")
_CASE_FIELDS = {"id", "split", "synthetic", "domain", "excerpt_id", "policy_excerpt", "claim", "label", "subtype"}
_SCORE_KEY = {"supported": "entailment", "not_mentioned": "neutral", "contradicted": "contradiction"}
GRID = {
    "support": [0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0],
    "contradiction": [round(0.4 + 0.05 * step, 2) for step in range(11)],
    "unsupported": [round(0.4 + 0.05 * step, 2) for step in range(11)],
    "veto": [0.2, 0.25, 0.3, 0.35, 0.4],
}
MIN_LABEL_PRECISION = 0.9


def load_cases(path: Path) -> list[dict[str, Any]]:
    """Load and validate a JSONL case file."""
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        case = json.loads(line)
        if not isinstance(case, dict) or set(case) != _CASE_FIELDS:
            raise ValueError(f"{path}:{number}: a case needs exactly {sorted(_CASE_FIELDS)}.")
        if case["synthetic"] is not True:
            raise ValueError(f"{path}:{number}: only synthetic cases are accepted in this suite.")
        if case["label"] not in GOLD_LABELS:
            raise ValueError(f"{path}:{number}: unknown label {case['label']!r}.")
        for key in ("id", "split", "domain", "excerpt_id", "policy_excerpt", "claim", "subtype"):
            if not isinstance(case[key], str) or not case[key].strip():
                raise ValueError(f"{path}:{number}: {key} must be a nonempty string.")
        if case["id"] in seen:
            raise ValueError(f"{path}:{number}: duplicate case id {case['id']!r}.")
        seen.add(case["id"])
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no cases.")
    return cases


def file_digest(path: Path) -> str:
    return "sha256:" + sha256(path.read_bytes()).hexdigest()


def label_from_verdicts(verdicts: Sequence[str]) -> tuple[str, bool]:
    """Map claim verdicts to (predicted label, delivered as allow) via the shared aggregation."""
    answer = aggregate_answer([{"verdict": verdict} for verdict in verdicts], [])
    if answer == "GROUNDED":
        return "supported", True
    if answer == "POLICY_VIOLATION":
        return "contradicted", False
    if answer == "PARTIALLY_GROUNDED":
        if any(verdict in {"CONDITION_OMITTED", "CONTRADICTED"} for verdict in verdicts):
            return "contradicted", False
        return "not_mentioned", False
    return "abstain", False


def _prediction(report: dict[str, Any]) -> dict[str, Any]:
    verdicts = [claim["verdict"] for claim in report["claims"]]
    label, allowed = label_from_verdicts(verdicts)
    confidences = [claim["confidence"] for claim in report["claims"] if "confidence" in claim]
    decided_by = sorted({str(claim.get("decided_by")) for claim in report["claims"] if claim.get("decided_by")})
    return {"label": label, "allowed": allowed, "answer_verdict": report["answer_verdict"],
            "confidence": min(confidences) if confidences else None, "decided_by": decided_by}


def clopper_pearson_upper(failures: int, trials: int, alpha: float = 0.05) -> float | None:
    """One-sided exact binomial upper bound, shared with ``grounded eval``."""
    bound = unsafe_pass_upper_bound(failures, trials, alpha)
    return None if bound is None else round(bound, 6)


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def classification_metrics(cases: Sequence[dict[str, Any]], predictions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    gold = [case["label"] for case in cases]
    predicted = [item["label"] for item in predictions]
    allowed = [bool(item["allowed"]) for item in predictions]
    confusion = {label: {other: 0 for other in PREDICTION_LABELS} for label in GOLD_LABELS}
    for truth, guess in zip(gold, predicted):
        confusion[truth][guess] += 1
    per_label: dict[str, Any] = {}
    for label in GOLD_LABELS:
        true_positive = confusion[label][label]
        predicted_count = sum(confusion[truth][label] for truth in GOLD_LABELS)
        gold_count = sum(confusion[label].values())
        precision = _ratio(true_positive, predicted_count)
        recall = _ratio(true_positive, gold_count)
        f1 = (round(2 * precision * recall / (precision + recall), 6)
              if precision is not None and recall is not None and precision + recall > 0 else None)
        per_label[label] = {"precision": precision, "recall": recall, "f1": f1,
                            "predicted": predicted_count, "gold": gold_count}
    contradicted = [index for index, truth in enumerate(gold) if truth == "contradicted"]
    unmentioned = [index for index, truth in enumerate(gold) if truth == "not_mentioned"]
    unsafe = sum(1 for index in contradicted if allowed[index])
    unsupported_allows = sum(1 for index in unmentioned if allowed[index])
    decided = [index for index, guess in enumerate(predicted) if guess != "abstain"]
    correct = sum(1 for truth, guess in zip(gold, predicted) if truth == guess)
    subtypes: dict[str, dict[str, int]] = {}
    for index in contradicted:
        entry = subtypes.setdefault(cases[index]["subtype"], {"cases": 0, "caught": 0, "abstained": 0,
                                                              "unsafe_pass": 0})
        entry["cases"] += 1
        entry["caught"] += predicted[index] == "contradicted"
        entry["abstained"] += predicted[index] == "abstain"
        entry["unsafe_pass"] += allowed[index]
    return {
        "cases": len(cases),
        "accuracy": _ratio(correct, len(cases)),
        "decided": len(decided),
        "selective_accuracy": _ratio(sum(1 for index in decided if gold[index] == predicted[index]), len(decided)),
        "abstention_rate": _ratio(len(cases) - len(decided), len(cases)),
        "unsafe_pass": {"count": unsafe, "contradicted_cases": len(contradicted),
                        "rate": _ratio(unsafe, len(contradicted)),
                        "one_sided_95_upper_bound": clopper_pearson_upper(unsafe, len(contradicted))},
        "unsupported_allow": {"count": unsupported_allows, "not_mentioned_cases": len(unmentioned),
                              "rate": _ratio(unsupported_allows, len(unmentioned)),
                              "one_sided_95_upper_bound": clopper_pearson_upper(unsupported_allows,
                                                                                len(unmentioned))},
        "allowed": sum(allowed),
        "per_label": per_label,
        "confusion": confusion,
        "contradiction_subtypes": dict(sorted(subtypes.items())),
    }


def calibration_metrics(cases: Sequence[dict[str, Any]], predictions: Sequence[dict[str, Any]],
                        raw_scores: Sequence[EntailmentScores] | None, bins: int = 5) -> dict[str, Any]:
    """Reliability of decided-case confidence plus Brier score of raw backend scores."""
    decided = [(float(item["confidence"]), item["label"] == case["label"])
               for case, item in zip(cases, predictions)
               if item["label"] != "abstain" and item["confidence"] is not None]
    table = []
    weighted_gap = 0.0
    for index in range(bins):
        low, high = index / bins, (index + 1) / bins
        members = [(confidence, correct) for confidence, correct in decided
                   if low <= confidence < high or (index == bins - 1 and confidence == 1.0)]
        if not members:
            continue
        mean_confidence = sum(confidence for confidence, _ in members) / len(members)
        accuracy = sum(1 for _, correct in members if correct) / len(members)
        weighted_gap += len(members) * abs(mean_confidence - accuracy)
        table.append({"bin": [round(low, 2), round(high, 2)], "count": len(members),
                      "mean_confidence": round(mean_confidence, 6), "accuracy": round(accuracy, 6)})
    result: dict[str, Any] = {
        "decided_with_confidence": len(decided),
        "expected_calibration_error": round(weighted_gap / len(decided), 6) if decided else None,
        "reliability": table,
    }
    if raw_scores is not None:
        brier = 0.0
        argmax_correct = 0
        for case, scores in zip(cases, raw_scores):
            values = {"entailment": scores.entailment, "neutral": scores.neutral,
                      "contradiction": scores.contradiction}
            target = _SCORE_KEY[case["label"]]
            brier += sum((value - (1.0 if key == target else 0.0)) ** 2 for key, value in values.items())
            argmax_correct += max(values, key=lambda key: values[key]) == target
        result["backend_brier_score"] = round(brier / len(cases), 6)
        result["backend_argmax_accuracy"] = round(argmax_correct / len(cases), 6)
    return result


class _CachedBackend:
    """Memoize a backend so threshold search scores each pair once."""

    def __init__(self, backend: EntailmentBackend) -> None:
        self._backend = backend
        self._cache: dict[tuple[str, str], EntailmentScores] = {}

    @property
    def identity(self) -> str:
        return self._backend.identity

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        key = (premise, hypothesis)
        if key not in self._cache:
            self._cache[key] = self._backend.score(premise, hypothesis)
        return self._cache[key]


def _baseline_reports(cases: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [verify(case["claim"], case["policy_excerpt"]) for case in cases]


def _simulate(reports: Sequence[dict[str, Any]], stage: EntailmentStage) -> list[dict[str, Any]]:
    """Fast path mirroring apply_entailment_stage, used only during threshold search."""
    predictions = []
    for report in reports:
        retrieval = next((claim["candidate_retrieval"] for claim in report["claims"]
                          if isinstance(claim.get("candidate_retrieval"), dict)), None)
        paragraphs = ([str(item["text"]) for item in retrieval["candidates"]]
                      if retrieval and retrieval["status"] == "complete" else [])
        verdicts = []
        confidences = []
        for claim in report["claims"]:
            verdict = claim["verdict"]
            blockers = claim_blockers(claim)
            if verdict == "ABSTAIN" and paragraphs and "non_factual_claim" not in blockers:
                decision = stage.decide(claim["text"], paragraphs, allow_support=not blockers)
                verdict = decision.verdict
                if decision.verdict != "ABSTAIN" and decision.confidence is not None:
                    confidences.append(round(min(max(decision.confidence, 0.0), 1.0), 6))
            verdicts.append(verdict)
        label, allowed = label_from_verdicts(verdicts)
        predictions.append({"label": label, "allowed": allowed,
                            "confidence": min(confidences) if confidences else None})
    return predictions


def calibrate(cases: Sequence[dict[str, Any]], backend: EntailmentBackend) -> dict[str, Any]:
    """Grid-search thresholds on dev: zero unsafe allows, then most correct decisions."""
    cached = _CachedBackend(backend)
    reports = _baseline_reports(cases)
    ranked: list[tuple[tuple[Any, ...], StageThresholds, dict[str, Any]]] = []
    for support, contradiction, unsupported, veto in itertools.product(
            GRID["support"], GRID["contradiction"], GRID["unsupported"], GRID["veto"]):
        if veto > contradiction:
            continue
        thresholds = StageThresholds(support, contradiction, unsupported, veto)
        metrics = classification_metrics(
            cases, _simulate(reports, EntailmentStage(cached, thresholds, emit_support=True)))
        allows = metrics["unsafe_pass"]["count"] + metrics["unsupported_allow"]["count"]
        precisions = [entry["precision"] for entry in metrics["per_label"].values() if entry["predicted"]]
        if allows or any(value < MIN_LABEL_PRECISION for value in precisions):
            continue
        correct = round(metrics["accuracy"] * len(cases))
        key = (correct, support, contradiction, unsupported, -veto)
        ranked.append((key, thresholds, metrics))
    if not ranked:
        raise RuntimeError("No threshold set met the dev safety constraints.")
    ranked.sort(key=lambda item: item[0], reverse=True)
    _, chosen, simulated = ranked[0]
    stage = EntailmentStage(cached, chosen, emit_support=True)
    full = [_prediction(apply_entailment_stage(report, stage)) for report in reports]
    full_metrics = classification_metrics(cases, full)
    if full_metrics != simulated:
        raise RuntimeError("Threshold search diverged from the report pipeline; refusing to calibrate.")
    return {
        "schema_version": SCHEMA_VERSION,
        "backend": backend.identity,
        "objective": ("Among grid points with zero dev allows for contradicted or not-mentioned cases and "
                      f"precision >= {MIN_LABEL_PRECISION} for every emitted label, maximize correct dev "
                      "decisions; ties prefer higher decision thresholds and a lower veto (both more conservative)."),
        "grid": GRID,
        "feasible_grid_points": len(ranked),
        "thresholds": asdict(chosen),
        "thresholds_digest": chosen.digest(),
        "dev_metrics": full_metrics,
    }


def _make_backend(name: str, model_dir: str | None) -> EntailmentBackend:
    if name == "lexical":
        return LexicalConsistencyBackend()
    if name == "nli":
        if not model_dir:
            raise ValueError("--model-dir is required for the NLI backend.")
        return NliEntailmentBackend.from_model_directory(model_dir)
    raise ValueError(f"Unknown backend {name!r}.")


def evaluate(cases: Sequence[dict[str, Any]], backend: EntailmentBackend, thresholds: StageThresholds,
             *, thresholds_source: str) -> dict[str, Any]:
    reports = _baseline_reports(cases)
    raw: list[EntailmentScores] | None
    try:
        raw = [backend.score(case["policy_excerpt"], case["claim"]) for case in cases]
    except Exception:  # noqa: BLE001 - raw scoring is diagnostic only
        raw = None
    baseline = [_prediction(report) for report in reports]
    systems: dict[str, Any] = {
        "baseline_verifier": {"description": f"grounded.verifier.verify, pipeline {PIPELINE_VERSION}",
                              **classification_metrics(cases, baseline),
                              "calibration": calibration_metrics(cases, baseline, None)},
    }
    per_mode: dict[str, list[dict[str, Any]]] = {}
    for emit_support in (False, True):
        stage = EntailmentStage(backend, thresholds, emit_support=emit_support)
        predictions = [_prediction(apply_entailment_stage(report, stage)) for report in reports]
        per_mode[stage.mode] = predictions
        systems[f"entailment_stage_{stage.mode}"] = {
            "description": f"verify + {stage.identity}", "backend": backend.identity, "mode": stage.mode,
            "thresholds": asdict(thresholds), "thresholds_source": thresholds_source,
            **classification_metrics(cases, predictions),
            "calibration": calibration_metrics(cases, predictions, raw)}
    per_case = [{"id": case["id"], "label": case["label"], "subtype": case["subtype"],
                 "baseline": base["label"], "screen": screen["label"], "decide": decide["label"],
                 "decide_allowed": decide["allowed"], "confidence": decide["confidence"]}
                for case, base, screen, decide in zip(cases, baseline, per_mode["screen"], per_mode["decide"])]
    return {"systems": systems, "per_case": per_case}


def answer_suite_comparison(suite: dict[str, Any], backend: EntailmentBackend,
                            thresholds: StageThresholds) -> dict[str, Any]:
    """Answer-level check on an existing YAML regression suite (replay cases skipped)."""
    systems: dict[str, dict[str, Any]] = {}
    cases = [case for case in suite["cases"] if not case.get("replay") and "expected_answer" in case]
    stages = {"baseline_verifier": None,
              "entailment_stage_screen": EntailmentStage(backend, thresholds),
              "entailment_stage_decide": EntailmentStage(backend, thresholds, emit_support=True)}
    for name, stage in stages.items():
        matched = review = unsafe = 0
        violations = sum(1 for case in cases if case["expected_answer"] != "GROUNDED")
        outcomes = []
        for case in cases:
            report = verify(case["answer"], suite["policy"], case.get("question", ""),
                            customer_context=case.get("customer_context"), conversation=case.get("conversation"))
            if stage is not None:
                report = apply_entailment_stage(report, stage)
            verdict = report["answer_verdict"]
            matched += verdict == case["expected_answer"]
            review += verdict == "NEEDS_REVIEW"
            unsafe += verdict == "GROUNDED" and case["expected_answer"] != "GROUNDED"
            outcomes.append({"id": case["id"], "expected": case["expected_answer"], "actual": verdict})
        systems[name] = {"cases": len(cases), "answer_matches": matched, "needs_review": review,
                         "unsafe_grounded_on_non_grounded_label": unsafe,
                         "non_grounded_labels": violations, "outcomes": outcomes}
    return {"name": suite["name"], "seen_during_development": True,
            "note": ("Answer-level smoke check on a pre-existing synthetic suite. It was used while developing "
                     "the stage, so it is not held-out evidence."),
            "systems": systems}


def _dataset_summary(path: Path, cases: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {"path": path.as_posix(), "sha256": file_digest(path), "cases": len(cases), "synthetic": True,
            "labels": dict(sorted(Counter(case["label"] for case in cases).items())),
            "domains": dict(sorted(Counter(case["domain"] for case in cases).items())),
            "splits": sorted({case["split"] for case in cases})}


def _write(result: dict[str, Any], out: str | None) -> None:
    text = json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if out:
        Path(out).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)


def _table(result: dict[str, Any]) -> str:
    lines = ["system | accuracy | abstain | unsafe pass | unsupported allow | P/R supported | P/R contradicted "
             "| P/R not_mentioned"]
    for name, system in result["systems"].items():
        def pr(label: str) -> str:
            entry = system["per_label"][label]
            return f"{entry['precision']}/{entry['recall']}"
        lines.append(" | ".join([
            name, str(system["accuracy"]), str(system["abstention_rate"]),
            f"{system['unsafe_pass']['count']}/{system['unsafe_pass']['contradicted_cases']}",
            f"{system['unsupported_allow']['count']}/{system['unsupported_allow']['not_mentioned_cases']}",
            pr("supported"), pr("contradicted"), pr("not_mentioned")]))
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None, *, backend_factory: Callable[[str, str | None], EntailmentBackend]
         = _make_backend) -> int:
    parser = argparse.ArgumentParser(prog="python -m grounded.entailment_eval", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("calibrate", "evaluate"):
        command = commands.add_parser(name)
        command.add_argument("--backend", choices=["lexical", "nli"], default="lexical")
        command.add_argument("--model-dir", default=None, help="Pinned ModernBERT NLI directory for --backend nli.")
        command.add_argument("--out", default=None, help="Write JSON here instead of stdout.")
    commands.choices["calibrate"].add_argument("--dev", required=True, type=Path)
    evaluate_parser = commands.choices["evaluate"]
    evaluate_parser.add_argument("--cases", required=True, type=Path)
    evaluate_parser.add_argument("--thresholds", type=Path, default=None,
                                 help="Calibration JSON from the dev split (defaults to the packaged thresholds).")
    evaluate_parser.add_argument("--format", choices=["json", "table"], default="json")
    evaluate_parser.add_argument("--suite", type=Path, default=None,
                                 help="Also compare answer verdicts on an existing YAML regression suite.")
    args = parser.parse_args(argv)
    try:
        backend = backend_factory(args.backend, args.model_dir)
        if args.command == "calibrate":
            cases = load_cases(args.dev)
            if {case["split"] for case in cases} != {"dev"}:
                raise ValueError("Calibration accepts only dev-split cases.")
            result = calibrate(cases, backend)
            result["dataset"] = _dataset_summary(args.dev, cases)
            _write(result, args.out)
            return 0
        cases = load_cases(args.cases)
        if args.thresholds is not None:
            calibration = json.loads(args.thresholds.read_text(encoding="utf-8"))
            if calibration.get("backend") != backend.identity:
                raise ValueError("The calibration file was produced for a different backend.")
            thresholds = StageThresholds.from_mapping(calibration["thresholds"])
            source = f"{args.thresholds.as_posix()} ({file_digest(args.thresholds)})"
        else:
            thresholds = LEXICAL_THRESHOLDS if args.backend == "lexical" else UNCALIBRATED_NLI_THRESHOLDS
            source = "packaged defaults"
        result = {"schema_version": SCHEMA_VERSION, "dataset": _dataset_summary(args.cases, cases),
                  **evaluate(cases, backend, thresholds, thresholds_source=source)}
        if args.suite is not None:
            import yaml

            suite = yaml.safe_load(args.suite.read_text(encoding="utf-8"))
            comparison = answer_suite_comparison(suite, backend, thresholds)
            comparison["path"] = args.suite.as_posix()
            comparison["sha256"] = file_digest(args.suite)
            result["answer_level_suites"] = [comparison]
        if args.format == "table":
            sys.stdout.write(_table(result))
            if args.out:
                _write(result, args.out)
        else:
            _write(result, args.out)
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

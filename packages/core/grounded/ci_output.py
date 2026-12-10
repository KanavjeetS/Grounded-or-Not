"""CI exit policy and privacy-conscious JUnit and SARIF report formats."""

from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree


EXIT_CODES = {"GROUNDED": 0, "PARTIALLY_GROUNDED": 10, "POLICY_VIOLATION": 20, "NEEDS_REVIEW": 30}
FAIL_SETS = {"violation": {"POLICY_VIOLATION"},
             "partial": {"PARTIALLY_GROUNDED", "POLICY_VIOLATION"},
             "review": {"PARTIALLY_GROUNDED", "POLICY_VIOLATION", "NEEDS_REVIEW"}}
FINDINGS = {"CONTRADICTED": ("error", "fail", "A claim contradicts the policy."),
            "CONDITION_OMITTED": ("warning", "fail", "A claim omits a required condition."),
            "UNSUPPORTED": ("warning", "fail", "A claim is unsupported."),
            "OFF_TOPIC": ("warning", "fail", "A claim is outside policy scope."),
            "ABSTAIN": ("none", "review", "A claim requires review.")}


def check_exit_code(verdict: str, fail_on: str | None = None) -> int:
    if verdict not in EXIT_CODES:
        raise ValueError("Unknown answer verdict.")
    if fail_on is not None and fail_on not in FAIL_SETS:
        raise ValueError("Fail policy must be violation, partial, or review.")
    return EXIT_CODES[verdict] if fail_on is None or verdict in FAIL_SETS[fail_on] else 0


def check_junit(report: dict[str, Any], fail_on: str | None = None) -> str:
    """Emit one test for the answer, with no policy, answer, or customer text."""
    verdict = report["answer_verdict"]
    failed = check_exit_code(verdict, fail_on) != 0
    root = ElementTree.Element("testsuite", {"name": "grounded-check", "tests": "1", "failures": str(int(failed))})
    test = ElementTree.SubElement(root, "testcase", {"name": "answer", "classname": "grounded"})
    if failed:
        ElementTree.SubElement(test, "failure", {"message": f"Answer verdict: {verdict}"})
    else:
        ElementTree.SubElement(test, "system-out").text = f"Answer verdict: {verdict}"
    return ElementTree.tostring(root, encoding="unicode", xml_declaration=True)


def _uri(path: Path) -> str:
    resolved = path.resolve()
    try:
        return quote(resolved.relative_to(Path.cwd().resolve()).as_posix(), safe="/")
    except ValueError:
        return resolved.as_uri()


def _position(text: str, offset: int) -> tuple[int, int]:
    line, column, index = 1, 1, 0
    while index < offset:
        char = text[index]
        if char in "\r\n":
            if char == "\r" and index + 1 < offset and text[index + 1] == "\n":
                index += 1
            line, column = line + 1, 1
        else:
            column += 1
        index += 1
    return line, column


def check_sarif(report: dict[str, Any], answer_path: Path) -> dict[str, Any]:
    """Emit SARIF findings with source locations and no customer text in messages."""
    answer = report["answer"]
    rules = [{"id": verdict, "shortDescription": {"text": message}, "defaultConfiguration": {"level": level}}
             for verdict, (level, _, message) in FINDINGS.items()]
    rules.append({"id": "MISSING_REQUIRED_FACT", "shortDescription": {"text": "A required fact is missing."},
                  "defaultConfiguration": {"level": "warning"}})
    results = []
    for claim in report["claims"]:
        verdict = claim["verdict"]
        if verdict not in FINDINGS:
            continue
        level, kind, message = FINDINGS[verdict]
        result = {"ruleId": verdict, "level": level, "kind": kind, "message": {"text": message},
                  "properties": {"claimId": claim["claim_id"]}}
        span = claim.get("answer_span")
        source_text = claim.get("source_text", claim["text"])
        if (isinstance(span, list) and len(span) == 2 and all(type(value) is int for value in span) and
            0 <= span[0] < span[1] <= len(answer) and answer[span[0]:span[1]] == source_text):
            start_line, start_column = _position(answer, span[0])
            end_line, end_column = _position(answer, span[1])
            result["locations"] = [{"physicalLocation": {"artifactLocation": {"uri": _uri(answer_path)},
                "region": {"startLine": start_line, "startColumn": start_column, "endLine": end_line, "endColumn": end_column}}}]
        results.append(result)
    for _ in report.get("missing_required_facts", []):
        results.append({"ruleId": "MISSING_REQUIRED_FACT", "level": "warning", "kind": "fail",
                        "message": {"text": "A required fact is missing."}})
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "Grounded or Not", "rules": rules}}, "columnKind": "unicodeCodePoints",
        "properties": {"answerVerdict": report["answer_verdict"], "degraded": report["provenance"]["degraded"]},
        "results": results}]}

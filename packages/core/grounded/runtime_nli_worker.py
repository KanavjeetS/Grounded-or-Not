"""Local subprocess boundary for the optional ModernBERT screening profile."""

import json
from pathlib import Path
import sys

# Set hard limits before importing the ML runtime. This file is invoked with -I.
if sys.platform == "linux":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (8 * 1024**3, 8 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (40, 40))
else:
    raise SystemExit("The isolated model worker is available on Linux only.")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from grounded.modernbert import ModernBertScorer  # noqa: E402


def main() -> None:
    pairs = json.load(sys.stdin)
    if not isinstance(pairs, list) or not 0 < len(pairs) <= 4:
        raise ValueError("Invalid local pair budget.")
    scorer = ModernBertScorer(Path(sys.argv[1]))
    values = [scorer.score(premise, hypothesis) for premise, hypothesis in pairs]
    print(json.dumps({"runtime": scorer.runtime, "scores": values}, allow_nan=False))


if __name__ == "__main__":
    main()

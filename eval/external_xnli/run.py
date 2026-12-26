"""Offline, fixed-subset XNLI development diagnostic; no corpus text leaves the report."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import platform
import zipfile

ARCHIVE_SHA256 = '4ba1d5e1afdb7161f0f23c66dc787802ccfa8a25a3ddd3b165a35e50df346ab1'
SIZE = 17865352
LANGUAGES = ('en', 'es', 'hi', 'vi')
LABELS = ('entailment', 'neutral', 'contradiction')
MEMBER = 'XNLI-1.0/xnli.dev.jsonl'
SEED = 'grounded-xnli-dev-v1'
N = 64


def fixed_panel(lines, n=N):
    """Select aligned pair IDs by digest, without using labels, text or model output."""
    groups = defaultdict(dict)
    for line in lines:
        row = json.loads(line)
        lang, pid = row['language'], row['pairID']
        if lang not in LANGUAGES:
            continue
        if not isinstance(pid, str) or not pid or lang in groups[pid]:
            raise ValueError('Missing or duplicate aligned pair ID')
        if row['gold_label'] not in LABELS or not all(isinstance(row[k], str) and row[k].strip()
                                                      for k in ('sentence1', 'sentence2')):
            raise ValueError('Missing pair text or invalid gold label')
        groups[pid][lang] = (row['sentence1'], row['sentence2'], row['gold_label'])
    if n < 1 or len(groups) < n:
        raise ValueError('Insufficient aligned groups')
    if any(set(g) != set(LANGUAGES) or len({v[2] for v in g.values()}) != 1 for g in groups.values()):
        raise ValueError('Incomplete parallel set or conflicting gold labels')
    order = sorted(groups, key=lambda pid: (sha256(f'{SEED}:{pid}'.encode()).digest(), pid))
    return [(pid, groups[pid]) for pid in order[:n]]


def load_panel(path):
    with path.open('rb') as source:
        if path.stat().st_size != SIZE or sha256(source.read(SIZE + 1)).hexdigest() != ARCHIVE_SHA256:
            raise ValueError('XNLI-1.0.zip checksum or size mismatch')
        with zipfile.ZipFile(source) as archive, archive.open(MEMBER) as rows:
            return fixed_panel(rows)


def measure(panel, backend):
    matrix = {lang: {label: dict.fromkeys(LABELS, 0) for label in LABELS} for lang in LANGUAGES}
    for _, group in panel:
        for lang in LANGUAGES:
            premise, hypothesis, gold = group[lang]
            scores = backend.score(premise, hypothesis)  # validated EntailmentScores; never round before argmax
            predicted = max(LABELS, key=lambda label: getattr(scores, label))
            matrix[lang][gold][predicted] += 1
    return {lang: {'pairs': len(panel), 'correct': sum(m[c][c] for c in LABELS),
                   'accuracy': sum(m[c][c] for c in LABELS) / len(panel), 'confusion_gold_by_predicted': m}
            for lang, m in matrix.items()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive', type=Path, help='locally supplied original CC BY-NC 4.0 XNLI 1.0 ZIP')
    p.add_argument('--model-dir', type=Path, help='optional offline pinned ModernBERT snapshot; no downloads')
    p.add_argument('--research-use', required=True, action='store_true',
                   help='confirm this local use complies with XNLI CC BY-NC 4.0 or separate permission')
    args = p.parse_args()
    from grounded.entailment import LexicalConsistencyBackend, NliEntailmentBackend
    from grounded import entailment
    panel = load_panel(args.archive)
    runtime = {'python': platform.python_version()}
    if args.model_dir:
        from grounded.modernbert import MODEL_ID, REVISION, ModernBertScorer
        scorer = ModernBertScorer(args.model_dir)
        runtime.update(scorer.runtime)
        backend = NliEntailmentBackend(scorer, f'{MODEL_ID}@{REVISION}')
    else:
        backend = LexicalConsistencyBackend()
    print(json.dumps({'protocol': SEED, 'archive_sha256': ARCHIVE_SHA256, 'member': MEMBER,
                      'panel_id_sha256': sha256('\n'.join(i for i, _ in panel).encode()).hexdigest(),
                      'aligned_pair_groups': len(panel), 'translated_rows': len(panel)*len(LANGUAGES),
                      'backend': backend.identity, 'entailment_source_sha256': sha256(Path(entailment.__file__).read_bytes()).hexdigest(),
                      'runtime': runtime, 'scope': 'uncalibrated pair classification, not policy verdicts',
                      'by_language': measure(panel, backend)}, indent=2))


if __name__ == '__main__':
    main()

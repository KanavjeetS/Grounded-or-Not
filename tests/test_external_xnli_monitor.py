"""Tiny invented unit fixtures, not benchmark evidence."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest


spec = importlib.util.spec_from_file_location('xnli_protocol', Path(__file__).resolve().parents[1] / 'eval' / 'external_xnli' / 'run.py')
x = importlib.util.module_from_spec(spec)
spec.loader.exec_module(x)


def rows():
    return [{'pairID': str(i), 'language': lang, 'gold_label': x.LABELS[i % 3],
             'sentence1': f'premise {i}', 'sentence2': f'claim {i}'} for i in range(6) for lang in x.LANGUAGES]


class ProtocolTest(unittest.TestCase):
    def test_panel_selection_is_order_and_label_independent(self):
        data = rows()
        def ids(data):
            return [i for i, _ in x.fixed_panel(map(json.dumps, data), 3)]
        self.assertEqual(ids(data), ids(reversed(data)))
        self.assertEqual(ids(data), ids([dict(r, gold_label='neutral') for r in data]))

    def test_reject_invalid_groups(self):
        data = rows()
        for broken in (data[:-1], data+[data[0]], [dict(data[0], gold_label='neutral')]+data[1:],
                       [dict(data[0], gold_label='unknown')]+data[1:], [dict(data[0], sentence2='')]+data[1:]):
            with self.subTest(), self.assertRaises(ValueError):
                x.fixed_panel(map(json.dumps, broken), 3)

    def test_matrix_direction_and_pair_order(self):
        panel = x.fixed_panel(map(json.dumps, rows()), 6)
        class Scorer:
            def score(self, p, h):
                assert p.startswith('premise') and h.startswith('claim')
                return SimpleNamespace(entailment=0.0, neutral=1.0, contradiction=0.0)
        for result in x.measure(panel, Scorer()).values():
            self.assertEqual(result['pairs'], 6)
            self.assertEqual(result['correct'], 2)
            self.assertEqual(result['confusion_gold_by_predicted']['contradiction']['neutral'], 2)

    def test_reject_unpinned_input(self):
        with self.assertRaisesRegex(ValueError, 'checksum'):
            x.load_panel(Path(__file__))

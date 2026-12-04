import unittest

from report_workflow.derived_evidence import build_requested_units
from tests.test_formula_derivations import _source


class FormulaColumnAliasTests(unittest.TestCase):
    def test_non_identifier_column_alias_and_error_guidance(self):
        column = '2025年發電量（億度）'
        registry = [_source('mix', 'gen_mix_2025.csv', [
            {'type': 'gas', column: '1381.6'}, {'type': 'total', column: '2897.1'},
        ])]
        request = {'id': 'mix', 'op': 'formula', 'source': 'gen_mix_2025.csv',
                   'row_label': 'type', 'formulas': [{'label': 'share', 'expr': 'v / total * 100'}],
                   'inputs': {'total': {'source': 'gen_mix_2025.csv', 'rows': 'type=total', 'column': column}}}
        _, problems = build_requested_units([request], registry, '2026-12-05T00:00:00Z')
        self.assertIn('declare an alias in inputs', problems[0]['error'])
        request['inputs']['v'] = {'column': column}
        units, problems = build_requested_units([request], registry, '2026-12-05T00:00:00Z')
        self.assertEqual(problems, [])
        self.assertEqual(units[0]['table_grid']['rows'][0][1], '47.69')


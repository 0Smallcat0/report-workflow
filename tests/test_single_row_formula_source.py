import unittest

from report_workflow.derived_evidence import build_requested_units
from tests.test_formula_derivations import _source


class SingleRowFormulaSourceTests(unittest.TestCase):
    def test_single_row_supports_table_and_scalar_formula(self):
        registry = [_source('gas', 'gas_expansion_plan.csv', [{'item': 'gas', 'value': '25980'}])]
        units, problems = build_requested_units([
            {'id': 'table', 'op': 'formula', 'source': 'gas_expansion_plan.csv',
             'row_label': 'item', 'formulas': [{'label': 'capacity', 'expr': 'value * 2'}]},
            {'id': 'scalar', 'op': 'formula', 'expr': 'capacity / 1000',
             'inputs': {'capacity': {'source': 'gas_expansion_plan.csv', 'column': 'value'}}},
        ], registry, '2026-12-05T00:00:00Z')
        self.assertEqual(problems, [])
        self.assertEqual(units[0]['table_grid']['rows'], [['gas', '51,960']])
        self.assertIn('25.98', units[1]['content'])


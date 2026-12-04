import json
import unittest

from report_workflow.nodes.evidence_normalize import _table_row_blocks
from report_workflow.nodes.factuality_check import _content_overlap_findings


class PdfTableHeaderTests(unittest.TestCase):
    def test_two_level_chemical_header_stays_with_each_row(self):
        block = {"block_type": "table", "table_data": [
            ["Fuel", "Emission factor", ""], ["", "CO\n2", "CH\n4"],
            ["coal", "94600", "1"], ["gas", "56100", "1"],
        ]}
        rows = _table_row_blocks(block)
        self.assertEqual(len(rows), 2)
        self.assertEqual(json.loads(rows[0]["content"])["Emission factor CO2"], "94600")
        self.assertIn("CH4", rows[0]["content"])

    def test_blank_first_cell_in_a_data_row_is_not_a_header(self):
        rows = _table_row_blocks({"block_type": "table", "table_data": [
            ["name", "condition"], ["", "untreated sample"], ["B", "treated sample"]
        ]})
        self.assertEqual(len(rows), 2)

    def test_pdf_scope_row_is_not_classified_as_csv_dataset_row(self):
        row = {"content": '{"year": "2016", "emissions": "55544"}',
               "block_type": "table_row", "file_type": "pdf"}
        claim = {"claim_text": "The entire dataset contains 55544 emissions."}
        self.assertNotIn("whole dataset", str(_content_overlap_findings(claim, row)))
        row["file_type"] = "csv"
        self.assertIn("whole dataset", str(_content_overlap_findings(claim, row)))


if __name__ == "__main__":
    unittest.main()

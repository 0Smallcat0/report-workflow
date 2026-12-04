import unittest

from report_workflow.nodes.factuality_check import _content_overlap_findings


class DerivedRangeHintTests(unittest.TestCase):
    def findings(self, claim, evidence="桿長測得 30 公分與 150 公分"):
        return _content_overlap_findings({"claim_text": claim}, {"content": evidence})

    def test_unstated_range_endpoints_explain_the_derived_evidence_option(self):
        findings = self.findings("桿長 20–160 公分")
        self.assertEqual(len(findings), 2)
        for _, message in findings:
            self.assertIn("register_derived_evidence", message)
            self.assertIn("min/max or formula", message)

    def test_unstated_bound_gets_the_same_hint(self):
        findings = self.findings("桿長小於 200 公分")
        self.assertTrue(any("register_derived_evidence" in msg for _, msg in findings))

    def test_plain_missing_number_does_not_get_a_range_hint(self):
        findings = self.findings("桿長為 200 公分")
        self.assertTrue(findings)
        self.assertTrue(all("register_derived_evidence" not in msg for _, msg in findings))


if __name__ == "__main__":
    unittest.main()

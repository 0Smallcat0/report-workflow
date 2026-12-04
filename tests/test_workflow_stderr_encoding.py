import io
import unittest
from unittest.mock import patch

from report_workflow.run_workflow import _workflow_stderr


class WorkflowStderrEncodingTests(unittest.TestCase):
    def test_legacy_and_utf8_streams_keep_the_error(self):
        for encoding in ("cp950", "utf-8"):
            with self.subTest(encoding=encoding):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=encoding, write_through=True)
                with patch("sys.stderr", stream):
                    _workflow_stderr("錯誤：😀")
                output = raw.getvalue().decode(encoding)
                self.assertIn("錯誤", output)
                self.assertIn("😀" if encoding == "utf-8" else r"\U0001f600", output)

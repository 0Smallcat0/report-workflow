"""Regressions from the 2026-12-18 course reports."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document

from report_workflow.draft_check import unit_supports
from report_workflow.nodes.docx_render import _creator_name, _normalize_doc_properties
from report_workflow.nodes.factuality_check import _check_content_overlap, numbers_with_spans
from report_workflow.nodes.front_matter_build import _build_front_matter, _format_front_matter_markdown
from report_workflow.nodes.source_parse import run_source_parse
from report_workflow.source_selection import normalize_selection
from report_workflow.state import ReportState


class LabUnits(unittest.TestCase):
    def test_same_measurement_in_both_scripts(self):
        for symbol, words in (
            ("g", "克 公克"), ("mg", "毫克"), ("kg", "公斤 千克"),
            ("mL", "毫升"), ("L", "公升 升"), ("cm", "公分 釐米 厘米"),
            ("mm", "毫米"), ("m", "公尺 米"), ("km", "公里"),
            ("s", "秒"), ("min", "分鐘"), ("h", "小時"),
            ("kW", "千瓦"), ("MW", "兆瓦"), ("Hz", "赫茲"),
        ):
            for word in words.split():
                with self.subTest(word=word):
                    source = f"2.2 {word}"
                    self.assertEqual(numbers_with_spans(source)[1], [("2.2", word, 0, 3)])
                    self.assertEqual(_check_content_overlap(
                        {"claim_text": f"2.2 {symbol} 氫氧化鈉"}, {"content": source}
                    ), [])
                    self.assertTrue(unit_supports(symbol, word))

    def test_different_scales_still_disagree(self):
        for claim, source in (("mg", "克"), ("克", "公斤"), ("克", "千克"), ("L", "毫升")):
            with self.subTest(claim=claim, source=source):
                self.assertTrue(_check_content_overlap(
                    {"claim_text": f"2.2 {claim}"}, {"content": f"2.2 {source}"}
                ))
                self.assertFalse(unit_supports(claim, source))

    def test_words_are_not_measurements(self):
        for word in ("米飯", "上升", "部分", "分別", "升級"):
            with self.subTest(word=word):
                self.assertEqual(numbers_with_spans(f"2.2 {word}")[1][0][1], "")


class TranscriptSelection(unittest.TestCase):
    def _parse(self, path, lines):
        state = ReportState.new("report", [], str(path.parent))
        state.sources["source_registry"] = [{
            "file_name": path.name, "file_type": path.suffix[1:], "file_path": str(path),
            "selection": normalize_selection({"lines": lines}, path.name),
        }]
        with patch("report_workflow.nodes.source_parse.write_json_artifact"):
            run_source_parse(state)
        return state.sources["source_registry"][0], state.runtime.get("warnings", [])

    def test_two_excerpts_from_one_paragraph_have_their_own_trace(self):
        lines = [f"Transcript line {n}." for n in range(1, 251)]
        lines[29] = ""
        for suffix in (".md", ".txt"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / ("lecture" + suffix)
                path.write_text("\n".join(lines), encoding="utf-8")
                entry, warnings = self._parse(path, "120-148, 224-239")
                pieces = entry["parsed_content"]
                spans = [(120, 148), (224, 239)]
                self.assertEqual([(b["line_start"], b["line_end"]) for b in pieces], spans)
                self.assertNotEqual(pieces[0]["block_id"], pieces[1]["block_id"])
                self.assertFalse(warnings)
                for block, (start, end) in zip(pieces, spans):
                    text = "\n".join(lines[start - 1:end])
                    self.assertEqual(block["content"], text)
                    self.assertEqual(block["quote"], text[:200] + "...")
                    self.assertEqual(block["content_hash"], hashlib.sha256(text.encode()).hexdigest()[:16])

    def test_a_partial_table_is_kept_whole_with_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "table.md"
            path.write_text("| item | mass |\n| --- | --- |\n| salt | 2 g |\n", encoding="utf-8")
            entry, warnings = self._parse(path, "3")
            self.assertEqual(entry["parsed_content"][0]["line_start"], 1)
            self.assertIn("extra lines", " ".join(warnings))
            self.assertIn("1-3", " ".join(warnings))


class TemplateAuthor(unittest.TestCase):
    def _front(self, byline):
        state = ReportState.new("report", [], "out")
        state.plan["blueprint"] = {}
        state.spec.update(report_profile="custom", front_matter={
            "title": "化學實驗報告", "author_block": byline,
            "template_fields": {"author": "林晴禾", "lab_section": "甲班"},
        })
        return _build_front_matter(state)

    def test_name_missing_from_byline_gets_a_chinese_label(self):
        markdown = _format_front_matter_markdown(self._front("化學 甲班"))
        self.assertIn("化學 甲班", markdown)
        self.assertIn("**作者：** 林晴禾", markdown)
        self.assertIn("**實驗班別：** 甲班", markdown)
        self.assertNotIn("Author", markdown)

    def test_name_already_in_byline_appears_once(self):
        markdown = _format_front_matter_markdown(self._front("化學 甲班 林晴禾"))
        self.assertEqual(markdown.count("林晴禾"), 1)

    def test_docx_creator_is_the_name_only(self):
        front = self._front("化學 甲班")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.docx"
            Document().save(path)
            _normalize_doc_properties(str(path), creator=_creator_name(front))
            self.assertEqual(Document(path).core_properties.author, "林晴禾")

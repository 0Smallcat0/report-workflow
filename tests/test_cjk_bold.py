"""Bold Chinese gets a font that has a bold weight (2026-12-22)."""
import importlib.util
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from docx.oxml.ns import qn

from report_workflow.cjk_bold import (
    REAL_BOLD_FONT,
    has_no_bold,
    smeared_bold,
    use_real_bold,
)
from tests.test_cjk_font_and_toc_2026_11_18 import _render


def _kai(run):
    run._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "標楷體")
    return run


def _ea(run):
    return run._r.rPr.rFonts.get(qn("w:eastAsia"))


class WordTests(unittest.TestCase):
    def setUp(self):
        self.dir = TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "a.docx"

    def test_only_bold_chinese_changes(self):
        doc = Document()
        normal = doc.styles["Normal"].element.get_or_add_rPr().get_or_add_rFonts()
        normal.set(qn("w:eastAsia"), "標楷體")
        para = doc.add_paragraph()
        _kai(para.add_run("重點")).bold = True
        para.add_run("內文")
        _kai(para.add_run("Latin")).bold = True
        head = doc.add_paragraph(style="Heading 1")
        _kai(head.add_run("標題"))
        _kai(head.add_run("不粗")).bold = False
        doc.save(self.path)

        self.assertEqual(smeared_bold(self.path), ["重點", "標題"])
        self.assertEqual(use_real_bold(self.path), ["重點", "標題"])
        self.assertEqual(smeared_bold(self.path), [])

        after = Document(self.path)
        self.assertEqual([p.text for p in after.paragraphs], ["重點內文Latin", "標題不粗"])
        self.assertEqual(_ea(after.paragraphs[0].runs[0]), REAL_BOLD_FONT)
        self.assertTrue(after.paragraphs[0].runs[0].bold)
        self.assertEqual(_ea(after.paragraphs[0].runs[2]), "標楷體")
        self.assertEqual(_ea(after.paragraphs[1].runs[1]), "標楷體")

    def test_bold_and_font_inherited_from_styles(self):
        doc = Document()
        fonts = doc.styles["Normal"].element.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), "DFKai-SB")
        style = doc.styles.add_style("Key", 1)
        style.base_style = doc.styles["Normal"]
        style.font.bold = True
        doc.add_paragraph("整段粗體", style="Key")
        doc.add_paragraph("一般內文")
        doc.save(self.path)
        self.assertEqual(use_real_bold(self.path), ["整段粗體"])

    def test_latin_letters_set_in_kai_change_too(self):
        doc = Document()
        run = _kai(doc.add_paragraph().add_run("COGSHOT 1/8"))
        run.font.name, run.bold = "標楷體", True
        doc.save(self.path)
        self.assertEqual(use_real_bold(self.path), ["COGSHOT 1/8"])
        self.assertEqual(Document(self.path).paragraphs[0].runs[0].font.name, REAL_BOLD_FONT)

    def test_copy_leaves_the_original_alone(self):
        doc = Document()
        _kai(doc.add_paragraph().add_run("重點")).bold = True
        doc.save(self.path)
        data = self.path.read_bytes()
        use_real_bold(self.path, self.path.with_name("b.docx"))
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(smeared_bold(self.path.with_name("b.docx")), [])


@unittest.skipUnless(importlib.util.find_spec("pptx"), "python-pptx not installed")
class SlideTests(unittest.TestCase):
    def test_title_run(self):
        from pptx import Presentation

        with TemporaryDirectory() as folder:
            path = Path(folder) / "a.pptx"
            deck = Presentation()
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            frame = slide.shapes.add_textbox(0, 0, 3000000, 900000).text_frame
            for text, bold in (("標題", True), ("內文", False)):
                run = frame.paragraphs[0].add_run()
                run.text, run.font.bold, run.font.name = text, bold, "標楷體"
            deck.save(path)
            self.assertEqual(use_real_bold(path), ["標題"])
            runs = Presentation(path).slides[0].shapes[0].text_frame.paragraphs[0].runs
            self.assertEqual([r.font.name for r in runs], [REAL_BOLD_FONT, "標楷體"])


class FontNameTests(unittest.TestCase):
    def test_names(self):
        for name in ("標楷體", "DFKai-SB", "BiauKai", "新細明體", "PMingLiU"):
            self.assertTrue(has_no_bold(name), name)
        for name in ("Microsoft JhengHei", "Noto Sans TC", "Times New Roman", None):
            self.assertFalse(has_no_bold(name), name)


@unittest.skipUnless(shutil.which("pandoc"), "pandoc not installed")
class RenderTests(unittest.TestCase):
    def test_rendered_headings_are_not_smeared(self):
        _run, docx = _render(cjk_font="標楷體")
        self.assertEqual(smeared_bold(docx), [])

    def test_one_font_throughout_on_request(self):
        _run, docx = _render(cjk_font="標楷體", cjk_bold_font="標楷體")
        self.assertIn("一、緒論", smeared_bold(docx))


if __name__ == "__main__":
    unittest.main()

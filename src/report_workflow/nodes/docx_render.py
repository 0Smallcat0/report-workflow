"""DOCX_RENDER node - convert markdown to .docx.

Primary path: pandoc (robust, industry-standard Markdown?OCX converter).
Fallback path: python-docx regex-based converter (legacy).

The pandoc path uses a reference.docx template for consistent academic styling
(A4, Times New Roman 12pt, heading styles, 1.5x line spacing).
"""
import copy
import json
import logging
import re
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

from docx import Document
from docx.shared import Pt, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from lxml import etree

from ..cjk_bold import REAL_BOLD_FONT, use_real_bold
from ..state import ReportState, WORKFLOW_RUNS_DIR
from ..errors import QAHardBlockError
from ..language import detect_document_language, localized_section_title
from ..parsers.office_math import cell_text, element_text
from .citation_bind import (
    SOURCE_LIST_HEADING,
    SOURCE_LIST_HEADING_ZH,
    SOURCE_LIST_INTRO,
    SOURCE_LIST_INTRO_ZH,
)
from .source_tables import caption_author_tables, replace_table_placeholders
from ..runtime_support import PLACEHOLDER_TEXT, load_jsonl
from ..policies import get_policy

logger = logging.getLogger(__name__)

# References-section heading names across supported document languages
# (blueprints ship "References", 參考文獻, or 參考資料). The regex and the
# literal tuple below are built from one list: they were separate copies, and a
# language added to one would have gone missing from the other.
_REFS_HEADING_WORDS = ("References", "Reference", "參考文獻", "參考資料")
_REFS_HEADING_NAMES = "(?:" + "|".join(_REFS_HEADING_WORDS) + ")"

# Path to the reference DOCX template (for pandoc --reference-doc)
_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_REFERENCE_DOC = _TEMPLATE_DIR / "reference.docx"


# ------------------------------------------------------------------
# Pandoc-based converter (primary)
# ------------------------------------------------------------------

def _find_pandoc() -> str | None:
    """Find pandoc: on PATH, in a known install location, or bundled in a wheel."""
    pandoc_path = shutil.which("pandoc")
    if pandoc_path:
        return pandoc_path
    # Try common Windows install locations
    for candidate in [
        Path(r"C:\Program Files\Pandoc\pandoc.exe"),
        Path(r"C:\Users") / Path.home().name / "AppData" / "Local" / "Pandoc" / "pandoc.exe",
    ]:
        if candidate.exists():
            return str(candidate)
    return _bundled_pandoc()


def _bundled_pandoc() -> str | None:
    """The pandoc shipped inside `pypandoc-binary`, if the render extra is installed.

    Installing pandoc was the one manual step left in an otherwise one-command
    setup, and skipping it silently downgrades the document: the python-docx
    fallback renders without real Word tables or the template's layout. The
    wheel carries the binary, so `pip install "report-workflow[render]"`
    removes the step. A system pandoc still wins -- it is the one the user
    chose, and it is usually newer.
    """
    try:
        import pypandoc
    except ImportError:
        return None
    binary = "pandoc.exe" if os.name == "nt" else "pandoc"
    candidate = Path(pypandoc.__file__).resolve().parent / "files" / binary
    return str(candidate) if candidate.exists() else None


# ------------------------------------------------------------------
# Mermaid diagram conversion (optional)
# ------------------------------------------------------------------

_MERMAID_BLOCK_RE = re.compile(
    r'```mermaid\s*\n(.*?)\n\s*```',
    re.DOTALL,
)


def _find_mmdc() -> str | None:
    """Find the mermaid-cli (mmdc) executable on the system PATH."""
    mmdc_path = shutil.which("mmdc")
    if mmdc_path:
        return mmdc_path
    # Try common locations
    for candidate in [
        Path.home() / "AppData" / "Roaming" / "npm" / "mmdc.cmd",
        Path(r"C:\Program Files\nodejs\mmdc.cmd"),
        Path("/usr/local/bin/mmdc"),
        Path("/usr/bin/mmdc"),
    ]:
        if candidate.exists():
            return str(candidate)
    return None


def _convert_mermaid_blocks(md_content: str, output_dir: Path) -> tuple[str, int]:
    """Convert ```mermaid code fences to PNG images.

    For each mermaid block found:
    1. Write the mermaid source to a temp .mmd file
    2. Call mmdc to render it as PNG
    3. Replace the code fence with ![Figure N](path/to/png)

    Args:
        md_content: The markdown text to process.
        output_dir: Directory to write generated PNG files.

    Returns:
        (processed_markdown, count_of_converted_figures)
        If mmdc is not installed, returns the original text unchanged.
    """
    mmdc = _find_mmdc()
    if not mmdc:
        # Count mermaid blocks for logging
        count = len(_MERMAID_BLOCK_RE.findall(md_content))
        if count > 0:
            logger.warning(
                f"[DOCX_RENDER] Found {count} mermaid block(s) but mmdc not installed; "
                f"diagrams will not be rendered. Install: npm install -g @mermaid-js/mermaid-cli"
            )
        return md_content, 0

    figures_dir = output_dir / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)

    converted = 0
    figure_counter = 0

    def _replace_block(match: re.Match) -> str:
        nonlocal converted, figure_counter
        figure_counter += 1
        mermaid_source = match.group(1)

        mmd_path = figures_dir / f"mermaid_{figure_counter}.mmd"
        png_path = figures_dir / f"mermaid_figure_{figure_counter}.png"

        try:
            mmd_path.write_text(mermaid_source, encoding="utf-8")

            cmd = [
                mmdc,
                "-i", str(mmd_path),
                "-o", str(png_path),
                "-w", "800",
                "-b", "white",
                "--quiet",
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60,
                encoding="utf-8",
            )

            if result.returncode == 0 and png_path.exists():
                converted += 1
                logger.info(
                    f"[DOCX_RENDER] Mermaid block {figure_counter} -> {png_path.name}"
                )
                label = "圖" if detect_document_language(md_content) == "zh" else "Figure"
                return f"![{label} {figure_counter}]({png_path})"
            else:
                logger.warning(
                    f"[DOCX_RENDER] mmdc failed for block {figure_counter}: "
                    f"{result.stderr[:200] if result.stderr else 'unknown error'}"
                )
                return match.group(0)  # Keep original block

        except subprocess.TimeoutExpired:
            logger.warning(
                f"[DOCX_RENDER] mmdc timed out for block {figure_counter}"
            )
            return match.group(0)
        except Exception as exc:
            logger.warning(
                f"[DOCX_RENDER] mmdc error for block {figure_counter}: {exc}"
            )
            return match.group(0)

    processed = _MERMAID_BLOCK_RE.sub(_replace_block, md_content)
    if converted > 0:
        logger.info(
            f"[DOCX_RENDER] Converted {converted}/{figure_counter} mermaid block(s) to PNG"
        )
    return processed, converted


_IMAGE_LINK_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_FIGURE_PLACEHOLDER_RE = re.compile(r"\[FIGURE:\s*([^\]\s]+)(?:\s+([^\]]+))?\]", re.IGNORECASE)


def _load_figure_manifest(manifest_path: str) -> dict | None:
    """Load the generated figure manifest if present."""
    if not manifest_path or not Path(manifest_path).exists():
        return None
    try:
        with open(manifest_path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        logger.warning(f"[DOCX_RENDER] Could not load figure manifest: {exc}")
        return None


#: A figure or table label an author wrote at the head of a caption — "圖 1：",
#: "表 2.", "Figure 3:" — which the renderer numbers itself. Writing it is the
#: natural thing to do, and the document used to carry both ("圖 1. 圖 1：…").
_LEADING_LABEL_RE = re.compile(
    r"^\s*(?:(?:圖|图|表)\s*\d+|(?:Figure|Fig\.?|Table)\s+\d+)\s*[：:.、．]\s*",
    re.IGNORECASE,
)


def _strip_leading_label(title: str) -> str:
    return _LEADING_LABEL_RE.sub("", title).strip()


def _figure_alt_text(
    entry: dict,
    fallback_id: str,
    inline_caption: str = "",
    language: str = "en",
    display_number: str = "",
) -> str:
    label = "圖" if language == "zh" else "Figure"
    title = _strip_leading_label(str(entry.get("title") or inline_caption or "").strip())
    figure_id = (
        display_number.strip()
        or str(entry.get("figure_id") or fallback_id).strip()
    )
    if title and figure_id and title.casefold() != figure_id.casefold():
        alt = f"{label} {figure_id}. {title}"
    elif figure_id:
        alt = f"{label} {figure_id}"
    else:
        alt = title or label
    return " ".join(alt.replace("[", "(").replace("]", ")").split())


def _replace_figure_placeholders(
    md_content: str,
    figure_manifest: dict | None,
    *,
    table_start_number: int = 0,
) -> tuple[str, int, list[str]]:
    """Replace [FIGURE:id] placeholders with markdown image links.

    FIGURE_BUILD already writes real image files and a manifest. The DOCX
    renderer's reliable image path is markdown image syntax, so normalize the
    generated placeholders into that existing path before pandoc sees the draft.
    """
    if not figure_manifest:
        return md_content, 0, []

    language = detect_document_language(md_content)
    entries_by_id: dict[str, dict] = {}
    for entry in figure_manifest.get("figures", []) or []:
        if not isinstance(entry, dict):
            continue
        figure_id = str(entry.get("figure_id") or "").strip()
        if figure_id:
            entries_by_id[figure_id.casefold()] = entry

    replaced = 0
    unresolved: list[str] = []
    # Figures and tables are numbered independently, as every style guide
    # expects. The caption used to print the author's figure_id, and ids are
    # unique across the whole plan, so a report with one chart and one table
    # rendered "圖 1." followed by "表 2." — 表 1 was unreachable. figure_id
    # stays the stable identity the manifest and gates match on.
    figure_number = 0
    # Source tables were already placed and numbered; continuing from there
    # keeps one sequence across the document, which is what a reader following
    # a cross-reference expects.
    table_number = table_start_number

    def replace(match: re.Match) -> str:
        nonlocal replaced, figure_number, table_number
        figure_id = match.group(1).strip()
        inline_caption = (match.group(2) or "").strip()
        entry = entries_by_id.get(figure_id.casefold())
        if not entry:
            unresolved.append(figure_id)
            return match.group(0)

        if str(entry.get("render_mode") or "") == "native_table":
            table_data = entry.get("data") or {}
            columns = [str(c) for c in (table_data.get("columns") or [])]
            rows = table_data.get("rows") or []
            if columns and rows:
                replaced += 1
                table_number += 1
                label = "表" if language == "zh" else "Table"
                title = _strip_leading_label(
                    str(entry.get("title") or inline_caption or "").strip()
                )
                caption = f"{label} {table_number}. {title}".strip()

                def esc(value: object) -> str:
                    return str(value).replace("|", "\\|")

                header = "| " + " | ".join(esc(c) for c in columns) + " |"
                separator = "|" + "|".join(" --- " for _ in columns) + "|"
                body = "\n".join(
                    "| " + " | ".join(esc(v) for v in row) + " |" for row in rows
                )
                return f"{caption}\n\n{header}\n{separator}\n{body}"
            unresolved.append(figure_id)
            return match.group(0)

        image_path = Path(str(entry.get("path") or "").strip())
        if not image_path.exists():
            unresolved.append(figure_id)
            return match.group(0)

        replaced += 1
        figure_number += 1
        alt = _figure_alt_text(
            entry,
            figure_id,
            inline_caption,
            language=language,
            display_number=str(figure_number),
        )
        return f"![{alt}]({image_path.resolve().as_posix()})"

    return _FIGURE_PLACEHOLDER_RE.sub(replace, md_content), replaced, unresolved


def _absolutize_image_paths(
    md_content: str, base_dir: Path, draft_dir: Path | None = None
) -> str:
    """Rewrite local relative image links to absolute paths for pandoc.

    Pandoc's DOCX writer resolves image links relative to the process working
    directory in some Windows invocations, not always relative to the input
    markdown file. Absolute paths make figure embedding deterministic.

    A relative link means relative to the file that contains it, so the
    draft's own directory is tried first. Figures the pipeline builds carry
    absolute paths and are unaffected; a link written by hand in a section
    draft used to be resolved against the run directory alone, where it did
    not exist, and the figure then vanished from the document without a word.
    """

    def replace(match: re.Match) -> str:
        alt = match.group(1)
        raw_target = match.group(2).strip()
        if re.match(r"^[a-z]+://", raw_target, re.IGNORECASE):
            return match.group(0)
        target_no_title = raw_target.split(None, 1)[0].strip("<>")
        target_path = Path(target_no_title)
        if target_path.is_absolute():
            return match.group(0)
        candidates = [base_dir / target_path]
        if draft_dir is not None:
            candidates.insert(0, draft_dir / target_path)
        resolved = next(
            (c for c in candidates if c.exists()), candidates[-1]
        )
        return f"![{alt}]({resolved.resolve().as_posix()})"

    return _IMAGE_LINK_RE.sub(replace, md_content)


_TOC_TITLES = {"zh": "目錄", "en": "Table of Contents"}
_TOC_PLACEHOLDERS = {
    "zh": "（開啟後按 F9 或於列印時自動更新目錄）",
    "en": "(Press F9 after opening, or print, to populate the table of contents.)",
}


def _toc_openxml_block(
    language: str, page_break_before: bool, include_toc: bool = True, title_break: bool = True
) -> str:
    """Raw OOXML table-of-contents block for the pandoc input.

    pandoc's own --toc places the TOC ahead of everything, which puts it in
    front of the title page. Injecting the field manually keeps the title
    page first and localizes the heading. TOCHeading exists in the reference
    template, so the heading styles correctly and stays out of the TOC
    field's own listing.
    """
    if not include_toc:
        # No contents page (``toc: false``): keep only the page break that
        # separates a cover from the body, unless ``title_break: false`` says
        # the body starts straight under the title block (a course report).
        if not page_break_before or not title_break:
            return ""
        return '```{=openxml}\n<w:p><w:r><w:br w:type="page"/></w:r></w:p>\n```'
    title = _TOC_TITLES.get(language, _TOC_TITLES["en"])
    placeholder = _TOC_PLACEHOLDERS.get(language, _TOC_PLACEHOLDERS["en"])
    parts = []
    if page_break_before:
        parts.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
    parts.append(
        '<w:p><w:pPr><w:pStyle w:val="TOCHeading"/></w:pPr>'
        f"<w:r><w:t>{title}</w:t></w:r></w:p>"
    )
    parts.append(
        '<w:p><w:r><w:fldChar w:fldCharType="begin" w:dirty="true"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\z \\u </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        f"<w:r><w:t>{placeholder}</w:t></w:r>"
        '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
    )
    parts.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
    return "```{=openxml}\n" + "\n".join(parts) + "\n```"


# A Chinese line that ends mid-paragraph: last character is a Han character
# or Chinese punctuation.
_CJK_LINE_END_RE = re.compile(r"[一-鿿㐀-䶿。，、；:：？！」』）】》%]$")
_CJK_BLOCK_PREFIXES = ("|", "#", ">", "-", "*", "+", "```", "[FIGURE", "[Source")


_LINK_TARGET_RE = re.compile(r"\]\([^)]*\)")
_CJK_GAP_RE = re.compile(
    r"([一-鿿㐀-䶿。，、；:：？！」』）】》])[ \t]+([一-鿿㐀-䶿「『（【《\[])"
)


def _close_cjk_gaps(text: str) -> str:
    return _CJK_GAP_RE.sub(r"\1\2", text)


def _normalize_cjk_typography(md: str) -> str:
    """Chinese sentences do not take a space between them.

    Each authored sentence is its own markdown line, and pandoc turns an
    intra-paragraph newline into a space — correct for English, wrong for
    Chinese, where it renders as "…增加。 5 N 時…". Join those lines
    directly and close the gap before a citation marker.
    """
    out: list[str] = []
    in_fence = False
    for line in md.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            out.append(line)
            continue
        joinable = (
            not in_fence
            and out
            and stripped
            and not stripped.startswith(_CJK_BLOCK_PREFIXES)
            and not out[-1].strip().startswith(_CJK_BLOCK_PREFIXES)
            and bool(_CJK_LINE_END_RE.search(out[-1].strip()))
        )
        if joinable:
            out[-1] = out[-1].rstrip() + stripped
        else:
            out.append(line)
    joined = "\n".join(out)
    # Close gaps left inside a line too: a stripped internal-source marker
    # leaves "轉動。 千分錶", and an authored marker leaves "4.8%。 [1]".
    # Only CJK-to-CJK (or CJK-to-citation) gaps close; a space between
    # Chinese and Latin ("撓度 1.52 mm") is real spacing and stays.
    #
    # Link and image targets are exempt. A run directory is named after the
    # user's prompt, so its path routinely contains a space between two CJK
    # words — closing that gap rewrote the figure's filename, pandoc found
    # nothing there, and the document rendered silently without the image.
    pieces: list[str] = []
    cursor = 0
    for match in _LINK_TARGET_RE.finditer(joined):
        pieces.append(_close_cjk_gaps(joined[cursor:match.start()]))
        pieces.append(match.group(0))
        cursor = match.end()
    pieces.append(_close_cjk_gaps(joined[cursor:]))
    return _font_safe_minus("".join(pieces))


_SIGN_MINUS_RE = re.compile(r"−(?=\d)")


def _font_safe_minus(md: str) -> str:
    """A negative number's sign in a character a Chinese font can print.

    新細明體 and 微軟正黑體 have no U+2212. Word set "−25%）" in the Chinese
    font, borrowed the glyph from another face, and printed it wider than the
    "−14%" beside it on a line opened up to make room. A minus between two
    terms of a formula is set in the Latin face, which has it, and code keeps
    what it says.
    """
    lines = md.split("\n")
    in_fence = False
    for index, line in enumerate(lines):
        if line.strip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence:
            lines[index] = _SIGN_MINUS_RE.sub("-", line)
    return "\n".join(lines)


def _xml_text_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cover_openxml_block(cover_body: str) -> str:
    """Centered title-page paragraphs for a leading cover section.

    Raw openxml deliberately: the cover prose is plain sentences by the time
    it reaches the renderer (citations already bound), and markdown has no
    centering.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", cover_body) if p.strip()]
    parts = [
        '<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:before="240" w:after="240"/></w:pPr>'
        f'<w:r><w:t xml:space="preserve">{_xml_text_escape(paragraph)}</w:t></w:r></w:p>'
        for paragraph in paragraphs
    ]
    return "```{=openxml}\n" + "\n".join(parts) + "\n```"


def _inject_toc(
    md_content: str,
    has_front_matter: bool,
    cover_title: str = "",
    title_leads: bool = False,
    include_toc: bool = True,
    title_break: bool = True,
) -> str:
    """Insert the TOC block after the front matter or a leading cover section.

    Placement, in priority order: after the front-matter separator; after a
    leading cover section; else at the top of the document. A leading cover
    section is also promoted to a title page: its heading is dropped (a
    cover page does not label itself, and without a Heading 1 it stays out
    of the TOC field) and its paragraphs render centered. Only the pandoc
    input gets any of this: the python-docx fallback would render the
    raw-openxml fences as literal code blocks.
    """
    language = detect_document_language(md_content)
    if has_front_matter:
        separator = "\n\n---\n\n"
        idx = md_content.find(separator)
        if idx != -1:
            block = _toc_openxml_block(language, page_break_before=True, include_toc=include_toc, title_break=title_break)
            head = md_content[:idx]
            body = md_content[idx + len(separator):]
            # The front matter is the cover. A cover section with nothing in
            # it printed an empty 「封面」 heading as the first chapter.
            if cover_title:
                headings = list(re.finditer(r"^# .*$", body, flags=re.MULTILINE))
                if headings and cover_title in headings[0].group(0) and not body[:headings[0].start()].strip():
                    end = headings[1].start() if len(headings) >= 2 else len(body)
                    if not body[headings[0].end():end].strip():
                        body = body[end:]
            return head + "\n\n" + block + "\n\n" + body
    if cover_title:
        headings = list(re.finditer(r"^# .*$", md_content, flags=re.MULTILINE))
        if headings and cover_title in headings[0].group(0):
            end = headings[1].start() if len(headings) >= 2 else len(md_content)
            cover_body = md_content[headings[0].end():end].strip()
            toc_block = _toc_openxml_block(language, page_break_before=True, include_toc=include_toc, title_break=title_break)
            head = md_content[:headings[0].start()]
            if cover_body:
                cover_block = _cover_openxml_block(cover_body)
                return head + cover_block + "\n\n" + toc_block + "\n\n" + md_content[end:]
            return head + toc_block + "\n\n" + md_content[end:]
    if title_leads:
        # Revised documents open with the base document's own title H1;
        # the TOC belongs after it, not on top of it.
        headings = list(re.finditer(r"^# .*$", md_content, flags=re.MULTILINE))
        if len(headings) >= 2:
            block = _toc_openxml_block(language, page_break_before=True, include_toc=include_toc, title_break=title_break)
            idx = headings[1].start()
            return md_content[:idx] + block + "\n\n" + md_content[idx:]
    block = _toc_openxml_block(language, page_break_before=False, include_toc=include_toc, title_break=title_break)
    return block + "\n\n" + md_content if block else md_content


def _apply_cjk_font(docx_path: str, font: str) -> None:
    """Name `font` as the East Asian font of every style in the rendered DOCX.

    The shipped template leaves the East Asian font to the theme, so Chinese
    text came out in whatever Word or LibreOffice picked for it (MingLiU,
    YaHei, JhengHei) and a course that asks for 標楷體 could not be met without
    editing styles by hand. Only the East Asian slot changes: Latin text and
    the document's words stay as they were. The theme reference is removed
    where the font is set, because a theme attribute wins over the explicit name.
    """
    font = (font or "").strip()
    if not font or not Path(docx_path).exists():
        return
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    qn_ea, qn_theme = f"{{{w}}}eastAsia", f"{{{w}}}eastAsiaTheme"

    def restyle(root) -> None:
        for fonts in root.iter(f"{{{w}}}rFonts"):
            fonts.attrib.pop(qn_theme, None)
            fonts.set(qn_ea, font)

    def ensure_default(root) -> None:
        defaults = root.find(f"{{{w}}}docDefaults")
        if defaults is None:
            return
        run_defaults = defaults.find(f"{{{w}}}rPrDefault")
        if run_defaults is None:
            run_defaults = etree.SubElement(defaults, f"{{{w}}}rPrDefault")
        rpr = run_defaults.find(f"{{{w}}}rPr")
        if rpr is None:
            rpr = etree.SubElement(run_defaults, f"{{{w}}}rPr")
        if rpr.find(f"{{{w}}}rFonts") is None:
            rpr.insert(0, etree.Element(f"{{{w}}}rFonts"))

    tmp = Path(str(docx_path) + ".cjkfont.tmp")
    with zipfile.ZipFile(docx_path) as source, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename in {"word/styles.xml", "word/document.xml"} or re.fullmatch(
                r"word/(?:header|footer)\d*\.xml", item.filename
            ):
                root = etree.fromstring(data)
                if item.filename == "word/styles.xml":
                    ensure_default(root)
                restyle(root)
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            out.writestr(item, data)
    tmp.replace(docx_path)


def _apply_cjk_bold_font(docx_path: str, spec: dict) -> None:
    """Set bold Chinese in a face with a drawn bold; `cjk_bold_font` picks it.

    Naming the body font itself keeps one font throughout, for a course that
    asks for 標楷體 in the headings as well.
    """
    bold_font = str(spec.get("cjk_bold_font") or "").strip() or REAL_BOLD_FONT
    if bold_font != str(spec.get("cjk_font") or "").strip():
        use_real_bold(docx_path, bold_font=bold_font)


def reference_docx_error(path: Path) -> str | None:
    """Return why a user-supplied reference .docx is unusable, or None if OK."""
    if not path.exists():
        return f"file not found: {path}"
    if path.suffix.lower() != ".docx":
        return f"not a .docx file: {path}"
    try:
        with zipfile.ZipFile(path) as z:
            if "word/styles.xml" not in z.namelist():
                return f"no word/styles.xml inside (not a Word document?): {path}"
    except zipfile.BadZipFile:
        return f"not a valid docx (zip) file: {path}"
    return None


def _reference_doc_body_carryover(path: Path) -> str:
    """What a supplied template contains that the render will not carry over.

    A course hands out a .docx with the cover page it wants — the department,
    the name and student-number blanks, the supervisor line — and pandoc's
    --reference-doc takes styles only. The template was accepted without a
    word, the fonts came through, and the cover the course actually grades was
    gone, replaced by this pipeline's own.

    Losing it may be the right trade: the styles are the part a template can
    give. Saying nothing about it is not.
    """
    try:
        lines = [
            " ".join(paragraph.text.split())
            for paragraph in Document(str(path)).paragraphs
            if paragraph.text.strip() and not _is_style_sample(paragraph)
        ]
    except Exception:
        return ""
    return "; ".join(lines[:3])


def _is_style_sample(paragraph) -> bool:
    """Whether a template paragraph only names its own style.

    pandoc's reference.docx — and every template made by editing it — has a
    body of style samples: 「Title」 in Title, 「Heading 1」 in Heading 1,
    「Body Text. Body Text Char. …」. They were reported as the template's own
    content that the report would lose (「Title; Subtitle; Author」, 37-23),
    which sent the author looking for a cover that never existed.
    """
    def squash(text: str) -> str:
        return re.sub(r"[\s.]", "", str(text or "")).casefold()

    name = squash(getattr(paragraph.style, "name", ""))
    return bool(name) and squash(paragraph.text).startswith(name)


#: docProps/app.xml statistics pandoc copies from the reference document. They
#: describe the template (pandoc's own is 83 words, 6 minutes of editing), not
#: the report; Word recomputes them on the next save.
_STALE_APP_STATS = (
    "TotalTime", "Pages", "Words", "Characters", "CharactersWithSpaces",
    "Lines", "Paragraphs", "AppVersion",
)


def _normalize_doc_properties(docx_path: str, title: str = "", creator: str = "") -> None:
    """Make docProps describe the rendered report instead of its template.

    37-23 and 37-05 both shipped TotalTime 6, Words 83 and 「Microsoft Word
    12.0.0」 from pandoc's reference document, with an empty title and author,
    and both fixed them by hand. The template's figures are dropped (Word fills
    in real ones when the document is next saved), the application is named
    for what wrote the file, and an empty title or author is filled from the
    front matter. A value already present is left as it is.
    """
    if not Path(docx_path).exists():
        return
    title = " ".join(str(title or "").split())
    creator = " ".join(str(creator or "").split())
    tmp = Path(str(docx_path) + ".props.tmp")
    with zipfile.ZipFile(docx_path) as source, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "docProps/app.xml":
                root = etree.fromstring(data)
                for child in list(root):
                    local = etree.QName(child).localname
                    if local in _STALE_APP_STATS:
                        root.remove(child)
                    elif local == "Application":
                        child.text = "report-workflow"
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            elif item.filename == "docProps/core.xml":
                root = etree.fromstring(data)
                dc = "http://purl.org/dc/elements/1.1/"
                for local, value in (("title", title), ("creator", creator)):
                    if not value:
                        continue
                    node = root.find(f"{{{dc}}}{local}")
                    if node is None:
                        node = etree.SubElement(root, f"{{{dc}}}{local}")
                    # python-docx's own default core part says "Title" and
                    # "Author"; those are as empty as a blank element.
                    if (node.text or "").strip() in {"", "Title", "Author", "python-docx"}:
                        node.text = value
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            out.writestr(item, data)
    tmp.replace(docx_path)


def _creator_name(front_matter: dict) -> str:
    """Prefer an explicit author; otherwise extract a trailing CJK name after a student ID."""
    author = str(front_matter.get("author") or "").strip()
    if author:
        return author
    block = str(front_matter.get("author_block") or "").strip()
    match = re.search(r"\b[A-Za-z]\d{5,}\s+([\u3400-\u9fff]{2,4})\s*$", block)
    return match.group(1) if match else block


def _apply_document_language(docx_path: str, language: str) -> None:
    """Set the East Asian proofing language, leaving East Asian font names intact."""
    if language != "zh":
        return
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tmp = Path(str(docx_path) + ".language.tmp")
    with zipfile.ZipFile(docx_path) as source, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename in {"word/styles.xml", "word/document.xml"} or re.fullmatch(
                r"word/(?:header|footer)\d*\.xml", item.filename
            ):
                root = etree.fromstring(data)
                for lang in root.iter(f"{{{w}}}lang"):
                    lang.set(f"{{{w}}}eastAsia", "zh-TW")
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            out.writestr(item, data)
    tmp.replace(docx_path)


def _style_front_matter_bylines(docx_path: str, front_matter: dict) -> bool:
    """Give the author and affiliation lines under the title the Author style.

    They were rendered as ordinary body paragraphs, so a course report's
    「機械系 E14122313 蔡知均」 sat indented and left-aligned under a centred
    title in First Paragraph style, and was centred by hand after publish
    (37-23). Only paragraphs between the title and the first heading that
    read exactly an author or affiliation line are restyled, and only when the
    document has an Author style.
    """
    lines = {
        " ".join(str(front_matter.get(key) or "").split())
        for key in ("author_block", "affiliation_block")
    } - {""}
    if not lines:
        return False
    try:
        doc = Document(docx_path)
        style = doc.styles["Author"]
    except (KeyError, Exception):
        return False
    changed = False
    after_title = False
    for paragraph in doc.paragraphs:
        name = paragraph.style.name if paragraph.style is not None else ""
        if name == "Title":
            after_title = True
            continue
        if not after_title:
            continue
        if name.startswith("Heading"):
            break
        if " ".join(paragraph.text.split()) in lines:
            paragraph.style = style
            changed = True
    if changed:
        doc.save(docx_path)
    return changed


def _resolve_reference_doc(spec: dict) -> Path:
    """Pick the styling template: user-supplied reference docx or the built-in.

    A user-supplied template that is missing or unreadable hard-blocks the
    render instead of silently falling back — the user asked for their
    formatting, so shipping the default would be the wrong document.
    """
    custom = str(spec.get("reference_docx_path") or "").strip()
    if not custom:
        return _REFERENCE_DOC
    path = Path(custom)
    error = reference_docx_error(path)
    if error:
        raise QAHardBlockError(f"Custom reference docx unusable: {error}")
    return path


def _with_pandoc_styles(template: Path, dest: Path) -> Path:
    """Write `template` to `dest` with the styles pandoc needs that it lacks.

    A competition or course template is usually formatted by hand and defines
    no heading, caption, or body-text styles. pandoc points every heading at
    `Heading1`, finds no such style in the template, and Word shows the
    heading as body text: the table of contents comes up empty and the
    figure captions are plain paragraphs. The missing styles are copied from
    the built-in reference; every style the template does define is left as
    it is, so its fonts and spacing still win.
    """
    def styles_of(path: Path):
        with zipfile.ZipFile(path) as archive:
            return etree.fromstring(archive.read("word/styles.xml"))

    def name_of(style) -> str:
        name = style.find(qn("w:name"))
        return (name.get(qn("w:val")) if name is not None else "").lower()

    ours, base = styles_of(template), styles_of(_REFERENCE_DOC)
    ours_styles = ours.findall(qn("w:style"))
    have_ids = {style.get(qn("w:styleId")) for style in ours_styles}
    id_by_name = {name_of(style): style.get(qn("w:styleId")) for style in ours_styles}
    base_name_by_id = {style.get(qn("w:styleId")): name_of(style) for style in base.findall(qn("w:style"))}
    added = [
        copy.deepcopy(style) for style in base.findall(qn("w:style"))
        if style.get(qn("w:styleId")) not in have_ids and name_of(style) not in id_by_name
    ]
    if not added:
        return template
    added_ids = {style.get(qn("w:styleId")) for style in added}
    for style in added:
        # The reference calls its body style `Normal`; a Chinese Word template
        # calls the same style `a`. Point the links at the template's own ids.
        for tag in ("w:basedOn", "w:next", "w:link"):
            ref = style.find(qn(tag))
            if ref is None or ref.get(qn("w:val")) in have_ids | added_ids:
                continue
            target = id_by_name.get(base_name_by_id.get(ref.get(qn("w:val")), ""))
            if target:
                ref.set(qn("w:val"), target)
            else:
                style.remove(ref)
        if style.get(qn("w:styleId")) == "Compact":
            # Table cells are `Compact`, based on the body text. A template's
            # body text is often indented for prose — a hanging indent of
            # 1.7 cm in one competition form — and every cell inherited it:
            # a number wrapped onto a line that started past the cell's edge
            # and printed "86." for 86.7.
            ppr = style.find(qn("w:pPr"))
            if ppr is None:
                ppr = etree.SubElement(style, qn("w:pPr"))
            for old in ppr.findall(qn("w:ind")):
                ppr.remove(old)
            ind = etree.SubElement(ppr, qn("w:ind"))
            for side in ("w:left", "w:right", "w:firstLine"):
                ind.set(qn(side), "0")
        ours.append(style)

    with zipfile.ZipFile(template) as source, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "word/styles.xml":
                data = etree.tostring(ours, xml_declaration=True, encoding="UTF-8", standalone=True)
            out.writestr(item, data)
    return dest


def _pandoc_warnings(stderr: str) -> list[str]:
    """The first line of each pandoc warning, which is the actionable one.

    pandoc names what it could not do — "Could not fetch resource chart.png:
    replacing image with description", "Could not convert TeX math …, rendering
    as TeX" — and those are statements about the deliverable: a figure replaced
    by its alt text, a formula printed as raw TeX in a submitted report. They
    went to logger.info truncated at 300 characters, which is shorter than the
    TeX warning itself, so even the log was cut mid-sentence.

    Continuation lines are the parser's list of what it expected instead; that
    is for whoever fixes the markup, not for the report's QA.
    """
    warnings_found: list[str] = []
    for line in (stderr or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("[WARNING]") and stripped not in warnings_found:
            warnings_found.append(stripped)
    return warnings_found


#: A multiplication sign between two terms: 2*pi*sqrt(L/g). Not ``**bold**``.
_TIMES_SIGN_RE = re.compile(r"(?<=[A-Za-z0-9)\]])\*(?=[A-Za-z0-9(\[])")
#: Code, math and link targets keep their characters as written.
_VERBATIM_RE = re.compile(
    r"^(?:```|~~~).*?^(?:```|~~~)\s*?$|`[^`\n]+`|\$\$.+?\$\$|\$(?=\S)[^$\n]*?\S\$(?!\d)|\]\([^)\n]*\)",
    re.MULTILINE | re.DOTALL,
)


def _escape_times_signs(markdown: str) -> str:
    """Keep the asterisks of a formula written in plain text.

    Markdown reads the pair in ``T = 2*pi*sqrt(L/g)`` as emphasis, and the
    delivered report printed "T = 2pisqrt(L/g)" with an italic pi.
    """
    out, last = [], 0
    for match in _VERBATIM_RE.finditer(markdown):
        out += [_TIMES_SIGN_RE.sub(r"\\*", markdown[last:match.start()]), match.group(0)]
        last = match.end()
    return "".join(out) + _TIMES_SIGN_RE.sub(r"\\*", markdown[last:])


def _render_via_pandoc(
    md_path: str,
    output_path: str,
    reference_doc: Path | None = None,
    warnings_out: list[str] | None = None,
) -> bool:
    """Convert markdown to DOCX using pandoc.

    The table of contents is not pandoc's --toc: _inject_toc places a TOC
    field after the front matter in the markdown instead, so the title page
    stays first and the heading is localized.

    Returns True on success, False if pandoc is unavailable or fails.
    """
    pandoc = _find_pandoc()
    if not pandoc:
        logger.warning("[DOCX_RENDER] pandoc not found on PATH; falling back to python-docx")
        return False

    markdown = _escape_times_signs(Path(md_path).read_text(encoding="utf-8"))
    cmd = [pandoc, "--from", "markdown", "-o", str(output_path)]

    # Use reference doc for styling if available
    ref_doc = reference_doc if reference_doc is not None else _REFERENCE_DOC
    merged_ref = Path(output_path).with_name(Path(output_path).stem + ".reference.docx")
    if ref_doc.exists():
        if ref_doc != _REFERENCE_DOC:
            ref_doc = _with_pandoc_styles(ref_doc, merged_ref)
        cmd.extend(["--reference-doc", str(ref_doc)])

    # Standalone output
    cmd.append("--standalone")

    # Wrap long lines
    cmd.extend(["--wrap", "auto"])

    # Set metadata (prevents pandoc from using filename as title)
    cmd.extend(["-M", "title="])

    try:
        result = subprocess.run(
            cmd,
            input=markdown,
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
        )
        if result.returncode != 0:
            logger.error(
                f"[DOCX_RENDER] pandoc failed (exit {result.returncode}): {result.stderr[:500]}"
            )
            return False
        found = _pandoc_warnings(result.stderr)
        if found:
            logger.warning("[DOCX_RENDER] pandoc: " + " | ".join(found))
            if warnings_out is not None:
                warnings_out.extend(found)
        return True
    except FileNotFoundError:
        logger.warning("[DOCX_RENDER] pandoc executable not found")
        return False
    except subprocess.TimeoutExpired:
        logger.error("[DOCX_RENDER] pandoc timed out after 120s")
        return False
    except Exception as exc:
        logger.error(f"[DOCX_RENDER] pandoc error: {exc}")
        return False
    finally:
        merged_ref.unlink(missing_ok=True)


# ------------------------------------------------------------------
# Wide tables
# ------------------------------------------------------------------

#: A table with at least this many columns is given its own landscape section.
#:
#: The shipped reference.docx is A4 portrait with 1-inch margins, so the text
#: column is 9026 twips (15.9 cm). Pandoc emits every table at `tblW pct 5000`,
#: which makes Word divide that column evenly: eleven columns come out at
#: 1.44 cm each, and a 9pt CJK glyph is 3.2 mm wide. Four characters per line.
#: A header like "資金使用率" wraps to two lines, every row of the body wraps,
#: and the table reads as a grey block.
#:
#: Eight is where that starts. Seven columns is 2.27 cm, which holds a short
#: header on one line. Lowering the threshold would flip well-formed tables
#: into landscape and make the reader rotate the page for no gain.
_LANDSCAPE_MIN_COLS = 8

#: A4 portrait in twips, used when the reference doc declares no page size
#: (pandoc's own default template does not).
_DEFAULT_PAGE = (11906, 16838)
_DEFAULT_MARGINS = {"top": 1440, "right": 1440, "bottom": 1440, "left": 1440}


def _page_geometry(reference_doc: Path | None) -> tuple[int, int, dict[str, int]]:
    """Page size and margins declared by the reference doc.

    Read rather than hard-coded: a caller who supplies their own template via
    `reference_docx_path` has already chosen a paper size, and a landscape
    section that ignored it would change the paper size halfway through the
    document.
    """
    if reference_doc is None or not reference_doc.exists():
        return (*_DEFAULT_PAGE, dict(_DEFAULT_MARGINS))
    try:
        with zipfile.ZipFile(reference_doc) as z:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return (*_DEFAULT_PAGE, dict(_DEFAULT_MARGINS))

    size = re.search(r"<w:pgSz\b[^>]*/>", xml)
    width, height = _DEFAULT_PAGE
    if size:
        w = re.search(r'w:w="(\d+)"', size.group(0))
        h = re.search(r'w:h="(\d+)"', size.group(0))
        if w and h:
            width, height = int(w.group(1)), int(h.group(1))
    margins = dict(_DEFAULT_MARGINS)
    mar = re.search(r"<w:pgMar\b[^>]*/>", xml)
    if mar:
        for edge in margins:
            found = re.search(rf'w:{edge}="(\d+)"', mar.group(0))
            if found:
                margins[edge] = int(found.group(1))
    return width, height, margins


def _sect_break(width: int, height: int, margins: dict[str, int], landscape: bool) -> str:
    """An empty paragraph carrying a sectPr, as a raw openxml block.

    In OOXML a sectPr inside a paragraph describes the section that *ends* at
    that paragraph, so bracketing a landscape run takes a portrait sectPr
    before it and a landscape sectPr after it. The document-final sectPr comes
    from the reference doc and returns everything below to portrait.
    """
    if landscape:
        width, height = max(width, height), min(width, height)
        orient = ' w:orient="landscape"'
    else:
        width, height = min(width, height), max(width, height)
        orient = ""
    pg = (
        f'<w:pgSz w:w="{width}" w:h="{height}"{orient}/>'
        f'<w:pgMar w:top="{margins["top"]}" w:right="{margins["right"]}" '
        f'w:bottom="{margins["bottom"]}" w:left="{margins["left"]}" '
        'w:header="851" w:footer="992" w:gutter="0"/>'
    )
    return (
        "\n```{=openxml}\n"
        f"<w:p><w:pPr><w:sectPr>{pg}</w:sectPr></w:pPr></w:p>\n"
        "```\n"
    )


_UNSIZED_SEPARATOR_RE = re.compile(r"^\s*\|(?:\s*:?-{3}:?\s*\|)+\s*$")
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


def _size_author_tables(md: str) -> str:
    """Give an author's pipe table the column widths its content needs.

    Tables built from source data are sized when they are placed; a table the
    author wrote into a draft kept its " --- " separators, which pandoc prints
    as equal columns: a column of ①②③ took a quarter of the page while the
    sentences beside it wrapped every four characters. A separator someone
    sized by hand (any column with more than three dashes) is left alone.
    """
    from .source_tables import _column_dashes

    def cells(line: str) -> list[str]:
        parts = _CELL_SPLIT_RE.split(line.strip())
        return [part.strip() for part in parts[1:-1]]

    lines = md.split("\n")
    i = 0
    while i + 1 < len(lines):
        if not (lines[i].lstrip().startswith("|") and _UNSIZED_SEPARATOR_RE.match(lines[i + 1])):
            i += 1
            continue
        j = i + 2
        while j < len(lines) and lines[j].lstrip().startswith("|"):
            j += 1
        headers = cells(lines[i])
        marks = cells(lines[i + 1])
        rows = [cells(line) for line in lines[i + 2:j]]
        if len(headers) == len(marks) >= 2:
            plain = lambda text: text.replace("**", "").replace("`", "")
            dashes = _column_dashes([plain(h) for h in headers], [[plain(c) for c in row] for row in rows])
            lines[i + 1] = "|" + "|".join(
                f" {mark[0] if mark.startswith(':') else ''}{'-' * width}{mark[-1] if mark.endswith(':') else ''} "
                for mark, width in zip(marks, dashes)
            ) + "|"
        i = j
    return "\n".join(lines)


def _wrap_wide_tables(md: str, reference_doc: Path | None) -> tuple[str, int]:
    """Put every table of `_LANDSCAPE_MIN_COLS`+ columns in a landscape section.

    Adjacent wide tables are merged into one section when only headings and
    blank lines separate them. Without the merge, a lone `### 4.3` between two
    wide tables becomes its own portrait section -- a near-empty portrait page
    wedged between two landscape ones. A run of prose does split the section:
    a 24 cm measure holds ninety-odd CJK characters per line, which is a worse
    place to read a paragraph than the narrow column it came from.

    Raw openxml only reaches the pandoc path; the python-docx fallback cannot
    consume it, and this runs on the pandoc input alone.
    """
    lines = md.split("\n")
    spans: list[list[int]] = []
    i = 0
    while i < len(lines):
        if not lines[i].lstrip().startswith("|"):
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j].lstrip().startswith("|"):
            j += 1
        if lines[i].count("|") - 1 >= _LANDSCAPE_MIN_COLS:
            gap = [x for x in lines[spans[-1][1]:i] if x.strip()] if spans else None
            if gap is not None and all(x.lstrip().startswith("#") for x in gap):
                spans[-1][1] = j
            else:
                spans.append([i, j])
        i = j

    if not spans:
        return md, 0

    width, height, margins = _page_geometry(reference_doc)
    portrait = _sect_break(width, height, margins, landscape=False)
    landscape = _sect_break(width, height, margins, landscape=True)
    out: list[str] = []
    prev = 0
    for a, b in spans:
        out.extend(lines[prev:a])
        out.append(portrait)
        out.extend(lines[a:b])
        out.append(landscape)
        prev = b
    out.extend(lines[prev:])
    return "\n".join(out), len(spans)


# ------------------------------------------------------------------
# Post-render validation
# ------------------------------------------------------------------

_MARKUP_STRIP_RE = re.compile(
    r"```.*?```|!\[[^\]]*\]\([^)]*\)|\[[^\]]*\]\([^)]*\)|[#*_>`|-]", re.DOTALL
)


def _prose_length(text: str) -> int:
    """Characters of actual prose, markup and whitespace removed."""
    return len("".join(_MARKUP_STRIP_RE.sub(" ", text or "").split()))


def _docx_text_length(doc: Document) -> int:
    """Every character the document shows, tables included.

    ``doc.paragraphs`` does not reach inside tables, so a report whose
    results are a table counted as almost empty.

    ``paragraph.text`` is the runs only and an equation is not a run, so the
    theory section this pipeline itself renders from TeX counted as nothing on
    the way out while its source counted in full. Not seen failing — it takes a
    report that is more than half equations to cross the threshold — but the
    measurement was of something other than what the docstring claims.
    """
    total = sum(len(element_text(p._p)) for p in doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                total += len(cell_text(cell._tc))
    return total


def _validate_docx(docx_path: str, source_markdown: str | None = None) -> list[str]:
    """Validate a rendered DOCX file. Returns list of issues (empty = OK)."""
    issues = []
    path = Path(docx_path)

    if not path.exists():
        issues.append("DOCX file does not exist")
        return issues

    if path.stat().st_size < 1024:
        issues.append(f"DOCX file is suspiciously small ({path.stat().st_size} bytes)")

    try:
        doc = Document(str(path))
        # Check for content
        if len(doc.paragraphs) < 3:
            issues.append(f"DOCX has only {len(doc.paragraphs)} paragraphs; likely incomplete")

        # Check heading structure
        headings = [p for p in doc.paragraphs if p.style.name.startswith("Heading")]
        if len(headings) == 0:
            issues.append("DOCX has no headings; structure may be broken")

        # Did the render lose the content? Measured against the markdown it
        # came from, not against a fixed character count. A 500-character
        # floor asks "is this long enough in English": Chinese says the same
        # thing in far fewer characters, so a complete report in Chinese was
        # told it was "likely incomplete" while its English translation
        # passed. The same threshold-tuned-in-English mistake as the block
        # floor that discarded short CJK headings.
        if source_markdown is not None:
            # A figure the draft asked for must not vanish quietly. Pandoc
            # emits the caption from the alt text whether or not it found the
            # file, so the document goes out with "圖 1." and a body that
            # says "由圖 1 可見" and no figure between them. The repair pass
            # already learns which files are missing and then discards the
            # finding.
            wanted = list(_IMAGE_LINK_RE.finditer(source_markdown))
            missing = [
                m.group(2).strip().strip("<>") for m in wanted
                if not Path(m.group(2).strip().strip("<>")).exists()
            ]
            if missing:
                issues.append(
                    f"{len(missing)} figure file(s) referenced by the draft do "
                    f"not exist: {', '.join(missing[:3])}"
                )
            elif wanted and len(doc.inline_shapes) < len(wanted):
                issues.append(
                    f"draft references {len(wanted)} figure(s) but the document "
                    f"embeds {len(doc.inline_shapes)}"
                )

            rendered = _docx_text_length(doc)
            source = _prose_length(source_markdown)
            if source and rendered < source * 0.5:
                issues.append(
                    f"DOCX carries {rendered} chars of the source's {source}; "
                    "content was lost in rendering"
                )

    except Exception as exc:
        issues.append(f"Cannot open DOCX for validation: {exc}")

    return issues


# ------------------------------------------------------------------
# Legacy python-docx fallback converter
# ------------------------------------------------------------------

# Box-drawing and block characters (U+2500-U+257F and related)
_ASCII_ART_CHARS_RE = re.compile(
    r"[\u2500-\u257f\u2501\u2574-\u257f\u2503\u250f\u2513\u251b\u2517\u2533\u253b\u2523\u252b"
    r"\u251b\u252b\u253b\u2523\u2502\u250c\u2510\u2518\u2514\u251c\u2525\u2528\u2534\u2538"
    r"\u2520\u252f\u253c\u2530\u253f\u2521\u2529\u2531\u2539\u2542\u254b]"
)
_GARBLED_BOX_ART_RE = re.compile(r"[\x80-\x9f\ue000-\uf8ff]")
_ASCII_ART_LANG_TAGS = {"ascii", "art", "figure", "diagram", "box", "graph", "text", ""}


def _is_ascii_art(fence_body: str) -> bool:
    """Return True if fence body looks like ASCII art."""
    if not fence_body:
        return False
    if _ASCII_ART_CHARS_RE.search(fence_body) or _GARBLED_BOX_ART_RE.search(fence_body):
        return True
    lines = fence_body.splitlines()
    if len(lines) >= 3:
        art_line_count = sum(
            1 for ln in lines
            if re.match(r"^[\s\-+=|<>#:\.\*\/\u2500-\u257f]+$", ln)
        )
        if art_line_count >= len(lines) * 0.5:
            return True
    return False


def _set_paragraph_title_style(doc: Document, title_text: str) -> None:
    """Add title text with the built-in 'Title' paragraph style."""
    para = doc.add_paragraph()
    para.style = doc.styles["Title"]
    run = para.add_run(title_text)
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if run.font.size is None or run.font.size.pt < 16:
        run.font.size = Pt(18)


def _add_ascii_art_figure(doc: Document, fence_body: str, lang_tag: str) -> None:
    """Render ASCII art fence as a centered monospace paragraph."""
    caption_para = doc.add_paragraph()
    caption_run = caption_para.add_run("(Figure: see source appendix for diagram)")
    caption_run.italic = True
    caption_run.font.size = Pt(9)
    caption_para.alignment = WD_ALIGN_PARAGRAPH.CENTER

    para = doc.add_paragraph()
    run = para.add_run(fence_body)
    run.font.name = "Courier New"
    run.font.size = Pt(8)
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph()


def _add_inline_formatted(para, text: str) -> None:
    """Add text to a paragraph, applying bold/italic/code inline patterns."""
    if not text:
        return
    parts = re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)", text)
    for part in parts:
        if part.startswith("**") and part.endswith("**"):
            run = para.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("*") and part.endswith("*"):
            run = para.add_run(part[1:-1])
            run.italic = True
        elif part.startswith("`") and part.endswith("`"):
            run = para.add_run(part[1:-1])
            run.font.name = "Courier New"
            run.font.size = Pt(9)
        else:
            para.add_run(part)


def markdown_to_docx(
    md_text: str,
    output_path: str,
    figure_manifest: dict | None = None,
) -> None:
    """Convert markdown to DOCX using python-docx (legacy fallback).

    This is only used when pandoc is unavailable. The pandoc path
    handles tables, lists, code blocks, and inline formatting far
    more robustly than this regex-based approach.
    """
    doc = Document()

    figure_lookup: dict[str, str] = {}
    if figure_manifest:
        for entry in figure_manifest.get("figures", []):
            fid = entry.get("figure_id", "")
            fpath = entry.get("path", "")
            if fid and fpath:
                figure_lookup[fid] = fpath

    lines = md_text.split("\n")

    i = 0
    while i < len(lines):
        line = lines[i].strip()

        if not line:
            doc.add_paragraph()
            i += 1
            continue

        # Code fences
        fence_match = re.match(r"^(```+|~~~+)\s*(\S*)?", line)
        if fence_match:
            fence_open = fence_match.group(1)
            lang_tag = (fence_match.group(2) or "").lower()
            fence_body_lines: list[str] = []
            i += 1
            while i < len(lines):
                closing = lines[i].strip()
                if re.match(rf"^{re.escape(fence_open)}$", closing):
                    i += 1
                    break
                fence_body_lines.append(lines[i])
                i += 1
            body_text = "\n".join(fence_body_lines).strip()
            if not body_text:
                continue

            is_art = _is_ascii_art(body_text) or lang_tag in _ASCII_ART_LANG_TAGS
            if is_art:
                _add_ascii_art_figure(doc, body_text, lang_tag)
            else:
                if lang_tag:
                    prefix = doc.add_paragraph()
                    prun = prefix.add_run(f"[code: {lang_tag}]")
                    prun.font.name = "Courier New"
                    prun.font.size = Pt(8)
                    prun.italic = True
                para = doc.add_paragraph()
                run = para.add_run(body_text)
                run.font.name = "Courier New"
                run.font.size = Pt(9)
            continue

        # Headings
        title_match = re.match(r"^#\s+\{\.Title\}\s+(.+)$", line)
        if title_match:
            _set_paragraph_title_style(doc, title_match.group(1))
        elif line.startswith("#### "):
            doc.add_heading(line[5:], level=4)
        elif line.startswith("### "):
            doc.add_heading(line[4:], level=3)
        elif line.startswith("## "):
            doc.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            doc.add_heading(line[2:], level=1)
        # Bullet lists
        elif line.startswith("- ") or line.startswith("* "):
            doc.add_paragraph(line[2:], style="List Bullet")
        # Numbered lists
        elif re.match(r"^\d+\.\s", line):
            match = re.match(r"^(\d+)\.\s(.*)", line)
            if match:
                doc.add_paragraph(match.group(2), style="List Number")
        # Tables
        elif " | " in line and i + 1 < len(lines) and "|" in lines[i + 1].strip():
            table_lines = []
            while i < len(lines) and (lines[i].strip().startswith("|") or " | " in lines[i]):
                table_lines.append(lines[i].strip())
                i += 1
            _SEP_RE = re.compile(r"^\|[\s\-\|\:\s]+\|$")
            data_lines = [ln for ln in table_lines if not _SEP_RE.match(ln)]
            if data_lines:
                num_cols = max(len(ln.split("|")) - 2 for ln in data_lines)
                num_cols = max(num_cols, 1)
                table = doc.add_table(rows=len(data_lines), cols=num_cols)
                for row_idx, tline in enumerate(data_lines):
                    cells = [c.strip() for c in tline.split("|")[1:-1]]
                    for col_idx, cell in enumerate(cells):
                        if col_idx < num_cols:
                            table.rows[row_idx].cells[col_idx].text = cell
            continue
        # Regular paragraph
        else:
            para = doc.add_paragraph()
            _add_inline_formatted(para, line)

        i += 1

    doc.save(output_path)


def _add_hanging_indent_references(doc: Document, ref_md: str) -> None:
    """Append a formatted References section with hanging-indent paragraphs."""
    # Any level: the generated list and an authored one may differ, and the
    # heading must render at whatever level the markdown declares rather than
    # being forced to H2 — a demoted References nests under the section above
    # it in a Word table of contents.
    ref_re = re.compile(rf"^(#{{1,6}})\s+({_REFS_HEADING_NAMES})\s*$", re.MULTILINE)
    m = ref_re.search(ref_md)
    if not m:
        return

    refs_body = ref_md[m.end():].strip()
    entries = []
    current: list[str] = []
    for line in refs_body.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("- ", "* ")):
            if current:
                entries.append("\n".join(current))
            current = [stripped[2:].strip()]
        elif re.match(r"^\[\d+\]\s+", stripped):
            if current:
                entries.append("\n".join(current))
            current = [stripped]
        elif stripped:
            current.append(stripped)
    if current:
        entries.append("\n".join(current))

    if not any(entry.strip() for entry in entries):
        # A heading with nothing under it reads as a broken document; a report
        # with no references simply has no References section.
        return

    doc.add_heading(m.group(2), level=len(m.group(1)))

    hanging_left = Inches(0.5)
    hanging_first = Inches(-0.5)

    for entry_text in entries:
        entry_text = entry_text.strip()
        if not entry_text:
            continue
        para = doc.add_paragraph()
        para.paragraph_format.left_indent = hanging_left
        para.paragraph_format.first_line_indent = hanging_first
        parts = re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*)", entry_text)
        for part in parts:
            if part.startswith("**") and part.endswith("**"):
                run = para.add_run(part[2:-2])
                run.bold = True
            elif part.startswith("*") and part.endswith("*"):
                run = para.add_run(part[1:-1])
                run.italic = True
            else:
                para.add_run(part)


def _split_body_references(
    md_content: str,
    strict_refs: bool = True,
    stated=None,
    removed: list[str] | None = None,
) -> tuple[str, str]:
    """Remove the inline References section from body markdown.

    Returns ``(md_without_references, body_refs_md)`` where ``body_refs_md``
    is a normalized bullet-list References block, or ``""`` when the section
    is missing or empty. An *empty* References section is removed outright —
    a document must never end with a dangling "References" heading that has
    nothing under it.
    """
    body_refs_md = ""
    # Match the heading at any level: upstream drafts carry "# References"
    # (H1) while normalized drafts carry "## References" (H2); both must be
    # captured or an empty section rides through to the rendered document.
    body_refs_match = re.search(
        rf"(?P<heading>^(?P<hashes>#{{1,6}})\s+{_REFS_HEADING_NAMES}"
        rf"[^\S\n]*(?:\n+|\Z))(?P<entries>.*?)(?=^#{{1,6}} |\Z)",
        md_content,
        re.MULTILINE | re.DOTALL,
    )
    if not body_refs_match:
        return md_content, body_refs_md

    entries_block = body_refs_match.group("entries")
    bullet_lines: list[str] = []
    for line in entries_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped in _REFS_HEADING_WORDS:
            continue
        if stripped.startswith(("- ", "* ")):
            stripped = stripped[2:].strip()
        bullet_lines.append(f"- {stripped}")
    authored = list(bullet_lines)
    bullet_lines = _filter_body_reference_lines(bullet_lines, strict=strict_refs, stated=stated)
    if removed is not None:
        removed.extend(line[2:] for line in authored if line not in bullet_lines)
    if bullet_lines:
        # Keep the level the heading already had. Emitting a hardcoded H2
        # pushed 參考文獻 one level below its sibling sections, so Word nested
        # it under the last body section in the table of contents instead of
        # listing it alongside them.
        hashes = body_refs_match.group("hashes")
        body_refs_md = f"{hashes} References\n\n" + "\n\n".join(bullet_lines) + "\n"
    elif entries_block.strip():
        # The section carried authored content, but none of it is a citation —
        # commentary about the sources, say. Dropping it is right (References
        # lists references), but dropping it silently meant the author only
        # discovered the loss by reading the rendered document.
        logger.warning(
            "[DOCX_RENDER] References section removed: %d line(s) of authored "
            "content held no usable citation. References carries citations "
            "only; move source commentary into a body section.",
            len([ln for ln in entries_block.strip().splitlines() if ln.strip()]),
        )
    md_content = md_content[:body_refs_match.start()] + md_content[body_refs_match.end():]
    return md_content, body_refs_md


def _reference_key(line: str) -> tuple[str, str]:
    """(first surname, year) of one reference line, for telling duplicates apart."""
    text = re.sub(r"^\s*(?:[-*]\s+|\[\d+\]\s*)", "", line)
    name = re.match(r"([A-Z][A-Za-z'’-]+|[\u4e00-\u9fff]{2,4})", text)
    year = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text)
    return (name.group(1).casefold() if name else "", year.group(1) if year else "")


def _merge_stated_references(pub_ref_md: str, body_refs_md: str, stated) -> str:
    """The generated list plus the author's own lines a supplied file states.

    The author's line is the fuller record of the same work, so it replaces
    the generated entry built from the notes' "Walker (2017, ...)".
    """
    if not any(line.startswith("- ") for line in pub_ref_md.splitlines()):
        return pub_ref_md  # a numbered (GB/T 7714) list is left as the chain built it
    authored = [
        line[2:] for line in body_refs_md.splitlines()
        if line.startswith("- ") and stated(line[2:])
    ]
    keys = {_reference_key(line) for line in authored}
    kept = [
        line for line in pub_ref_md.splitlines()
        if not (line.startswith("- ") and _reference_key(line[2:]) in keys)
    ]
    entries = sorted(
        [line[2:] for line in kept if line.startswith("- ")] + authored,
        key=str.casefold,
    )
    heading = next((line for line in kept if line.startswith("#")), "## References")
    return heading + "\n\n" + "\n\n".join(f"- {entry}" for entry in entries) + "\n"


def _localize_reference_heading(ref_md: str, body_md: str, blueprint: dict) -> str:
    """Replace an English References heading with the blueprint's localized title.

    The citation chain writes ``## References`` as an internal marker; for a
    Chinese-language document the final rendered heading must follow the
    blueprint's ``title_zh`` (e.g. 參考文獻) like every other section.
    """
    if not ref_md.strip() or detect_document_language(body_md) != "zh":
        return ref_md
    sections = (blueprint or {}).get("sections", {}) or {}
    title = localized_section_title(sections.get("references"), "references", "zh")
    return re.sub(
        r"^(#{1,6})\s+References?\s*$",
        lambda m: f"{m.group(1)} {title}",
        ref_md,
        count=1,
        flags=re.MULTILINE,
    )


_APPENDIX_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(?:附錄|附录|Appendix|Appendices)", re.MULTILINE | re.IGNORECASE)


def _insert_before_appendices(md_content: str, block: str) -> str:
    """Place ``block`` ahead of the first appendix, or at the end when there is none.

    The reference list was always appended last, so an appendix the author
    wrote came out in front of 參考文獻.
    """
    match = _APPENDIX_HEADING_RE.search(md_content)
    if not match:
        return md_content.rstrip() + "\n\n" + block
    return md_content[:match.start()].rstrip() + "\n\n" + block.rstrip() + "\n\n" + md_content[match.start():]


def _render_calculation_record(
    record_md: str, run_dir: Path, reference_doc: Path | None, use_pandoc: bool
) -> Path | None:
    """The calculation record as a document of its own, styled like the report."""
    if detect_document_language(record_md) == "zh":
        record_md = _normalize_cjk_typography(record_md)
    md_path = run_dir / "calculation_record.md"
    md_path.write_text(record_md, encoding="utf-8")
    docx_path = run_dir / "calculation_record.docx"
    try:
        if use_pandoc and _render_via_pandoc(str(md_path), str(docx_path), reference_doc=reference_doc):
            return docx_path
        markdown_to_docx(record_md, str(docx_path))
        return docx_path
    except Exception as exc:  # the report itself rendered; say what is missing
        logger.warning(f"[DOCX_RENDER] calculation record not rendered: {exc}")
        return None


def _truncate_orphan_sections(md_text: str) -> str:
    """Strip orphan content after the canonical end of the main body."""
    sentinel_re = re.compile(r"^##?\s+End\s+of\s+Main\s+Report\s*$", re.MULTILINE | re.IGNORECASE)
    m = sentinel_re.search(md_text)
    if m:
        md_text = md_text[:m.start()]
    return md_text


# ------------------------------------------------------------------
# Pre-render sanity gate
# ------------------------------------------------------------------

_BRACKET_PLACEHOLDER_RE = re.compile(
    r"\[(?:Author Name|University|email@domain\.com|Your Name|Your University|INSERT .+?)\]",
    re.IGNORECASE,
)


def _pre_render_sanity_check(
    md_content: str,
    facts_freeze: dict | None = None,
    forbidden_fragments: list[str] | None = None,
) -> list[str]:
    """Run hard sanity checks on final markdown BEFORE rendering.

    Returns a list of blocking issues. Empty list = all clear.
    These checks catch problems that individual pipeline nodes miss
    because they operate on fragments, not the final assembled document.
    """
    issues: list[str] = []

    # 1. Duplicated headings
    headings = re.findall(r'^#+\s+(.+)$', md_content, re.MULTILINE)
    seen: dict[str, int] = {}
    for h in headings:
        h_clean = h.strip()
        seen[h_clean] = seen.get(h_clean, 0) + 1
    for h_text, count in seen.items():
        if count > 1:
            issues.append(f"Duplicated heading ({count}x): \"{h_text}\"")

    # 2. Duplicated References section
    ref_count = len(re.findall(r'^#{1,6}\s+References?\s*$', md_content, re.MULTILINE))
    if ref_count > 1:
        issues.append(f"Multiple References sections found ({ref_count})")

    # 3. Placeholder metadata
    placeholders = _BRACKET_PLACEHOLDER_RE.findall(md_content)
    if placeholders:
        issues.append(f"Placeholder metadata still present: {placeholders[:3]}")

    # 3b. Prompt/template metadata leakage
    leakage_patterns = [
        (r"\{\.Title\}", "Pandoc title marker leaked into publication text"),
        (r"\bRevise\s+the\s+base\s+document\b", "raw task instruction leaked into publication text"),
        (r"\bWrite\s+an?\s+academic\s+report\b", "raw task instruction leaked into publication text"),
        (r"\bIndependent\s+Researcher\b", "generic template affiliation leaked"),
        (r"\bauthor@example\.com\b", "generic template correspondence leaked"),
        (r"\bResearch\s+Author\b", "generic research author leaked"),
        (r"\bResearch\s+University\b", "generic research university leaked"),
        (r"\bresearch@university\.edu\b", "generic research correspondence leaked"),
        (r"^Author\s*$", "generic template author leaked"),
        (r"\(source\s*&\s*corpus\s*\(n\.d\.\)\)", "internal pseudo-citation leaked into publication text"),
    ]
    for pattern, label in leakage_patterns:
        if re.search(pattern, md_content, re.IGNORECASE | re.MULTILINE):
            issues.append(label)

    front_matter_head = "\n".join(md_content.splitlines()[:20])
    noisy_keyword_terms = ("Corpus", "Backtrader", "Pydantic", "Kelly", "Bayesian", "Ollama")
    keyword_line = re.search(r"(?:Keywords|關鍵詞)\**\s*[:：]\s*\**\s*(.+)", front_matter_head, re.IGNORECASE)
    if keyword_line:
        leaked_terms = [term for term in noisy_keyword_terms if re.search(rf"\b{re.escape(term)}\b", keyword_line.group(1), re.IGNORECASE)]
        if leaked_terms:
            issues.append("Front matter keywords contain implementation-noise terms: " + ", ".join(leaked_terms))

    bold_hit = re.search(r"^\s*\*\*\s+\S.*$", front_matter_head, re.MULTILINE)
    if bold_hit:
        issues.append(
            "Front matter contains leftover Markdown bold marker: "
            f'"{" ".join(bold_hit.group(0).split())[:120]}"'
        )

    corpus_hit = re.search(r"^.*source_corpus.*$", md_content, re.IGNORECASE | re.MULTILINE)
    if corpus_hit:
        line = " ".join(corpus_hit.group(0).split())[:120]
        issues.append(
            f'Internal source_corpus reference leaked into publication text: "{line}"'
        )

    # Link and image targets are structural: pandoc consumes them and the
    # reader never sees them. Figures are written under the run directory,
    # whose name is derived from the prompt, so scanning raw markdown
    # reported "prompt leaked into publication text" for any run that
    # renders an image — reliably so for a CJK prompt, which has no spaces
    # to trim and therefore lands in the directory name whole.
    prose_only = re.sub(r"\]\([^)]*\)", "]()", md_content)
    normalized_prose = " ".join(prose_only.split()).lower()
    for fragment in forbidden_fragments or []:
        clean = " ".join(fragment.split())
        if len(clean) < 20:
            continue
        if clean.lower() in normalized_prose:
            # Name the text, not just the rule. Without the fragment quoted
            # there is nothing to search the drafts for, and the author has to
            # read this function's source to find out what tripped it.
            excerpt = clean if len(clean) <= 80 else clean[:80] + "…"
            issues.append(
                f'Raw prompt fragment leaked into publication text: "{excerpt}"'
            )
            break

    # 4. Unresolved CITE markers
    cites = re.findall(r'\[CITE:[^\]]+\]', md_content)
    if cites:
        issues.append(f"Unresolved [CITE:] markers ({len(cites)}): {cites[:3]}")

    # 5. Internal markers that should not be in publication text
    internal_markers = re.findall(r'\[(?:Source|graphify|Note):[^\]]*\]', md_content)
    if internal_markers:
        issues.append(f"Internal markers in publication text: {internal_markers[:3]}")

    # 6. ASCII art code fences (box-drawing characters)
    code_fences = re.findall(r'```[\s\S]*?```', md_content)
    ascii_art_fences = [
        f for f in code_fences
        if _is_ascii_art(f)
    ]
    if ascii_art_fences:
        issues.append(
            f"ASCII art code fences ({len(ascii_art_fences)}) will render poorly in DOCX; "
            f"replace with mermaid diagrams or remove"
        )

    # 7. Orphan appendix fragments
    if re.search(r'traceability[_\s]appendix', md_content, re.IGNORECASE):
        issues.append("Traceability appendix content found in main document")

    # 8. End-of-report sentinel
    if re.search(r'End\s+of\s+Main\s+Report', md_content, re.IGNORECASE):
        issues.append("'End of Main Report' sentinel still present")

    # 9. Facts freeze verification
    if facts_freeze:
        for fact_key, expected_value in facts_freeze.items():
            if expected_value and expected_value not in md_content:
                issues.append(
                    f"Facts freeze violation: '{fact_key}' expected value "
                    f"'{expected_value}' not found in document"
                )

    return issues


def _filter_body_reference_lines(lines: list[str], strict: bool = True, stated=None) -> list[str]:
    """Drop obviously internal or non-publication reference entries.

    ``strict`` additionally requires publication-shaped entries (DOI, arXiv,
    venue token, or italicized title). That is right for academic profiles,
    where internal-file citations are junk — but a technical document or
    business report legitimately cites internal documents (proposals,
    monthly reports, handbooks), so non-academic profiles pass
    ``strict=False`` and keep authored entries.

    ``stated`` (a line -> bool test) keeps a line whose first author and year
    a supplied file names together, whatever its shape: "Walker, M. (2017).
    Why We Sleep. Scribner." has no DOI and no "press", and the notes the
    report was written from cite it.
    """
    filtered = []
    internal_patterns = [
        r"\bsource_corpus\b",
        r"\bsource & corpus\b",
        r"\[Text file\]",
        r"\[Word document\]",
        r"\[Data file\]",
        r"\[Dataset\]",
        r"\bGRAPH_REPORT\b",
        r"\bmain_report\b",
        r"\bgraphify\b",
        r"https?://www\.backtrader\.com/?",
    ]
    for line in lines:
        lowered = line.lower()
        if any(re.search(pattern, lowered, re.IGNORECASE) for pattern in internal_patterns):
            continue
        if strict and not (stated is not None and stated(line[2:] if line.startswith("- ") else line)) and not (
            re.search(r"doi[:\s]+10\.", line, re.IGNORECASE)
            or re.search(r"arxiv[:\s]+|\d{4}\.\d{4,5}", line, re.IGNORECASE)
            or re.search(r"\b(journal|proceedings|press|wiley|springer|elsevier|cambridge|oxford|mit press)\b", line, re.IGNORECASE)
            or re.search(r"\*[^*]+\*", line)
        ):
            continue
        filtered.append(line)
    return filtered


# ------------------------------------------------------------------
# Post-render table styling
# ------------------------------------------------------------------

def _style_tables_post_render(docx_path: str) -> None:
    """Apply professional table styling to all tables in the rendered DOCX.

    Adds grid borders and bold header row styling that pandoc's default
    output lacks.
    """
    try:
        doc = Document(docx_path)
        for table in doc.tables:
            # Set table style to Table Grid when the reference document has it.
            # Some custom reference docs omit this style, so fall back to manual
            # borders instead of warning and leaving plain, borderless tables.
            try:
                table.style = doc.styles['Table Grid']
            except KeyError:
                _apply_manual_table_borders(table)

            # Bold the header row (first row)
            if table.rows:
                for cell in table.rows[0].cells:
                    for paragraph in cell.paragraphs:
                        for run in paragraph.runs:
                            run.bold = True

                    # Light grey background for header cells
                    shading = OxmlElement('w:shd')
                    shading.set(qn('w:fill'), 'D9E2F3')  # Light blue-grey
                    shading.set(qn('w:val'), 'clear')
                    cell._tc.get_or_add_tcPr().append(shading)

            _keep_table_together(table)

        _keep_figures_with_captions(doc)
        doc.save(docx_path)
        logger.info(f"[DOCX_RENDER] Table styling applied to {len(doc.tables)} table(s)")
    except Exception as exc:
        logger.warning(f"[DOCX_RENDER] Post-render table styling failed (non-fatal): {exc}")


#: A table this many body rows or shorter fits on one page and is kept whole.
SHORT_TABLE_MAX_ROWS = 15

#: 「表 1　標題」: Chinese typesetting may end the number with an ideographic space.
_TABLE_CAPTION_RE = re.compile(r"^\s*(?:表|Table)\s*\d+(?:\s*[.．:：]|　)", re.IGNORECASE)
_FIGURE_CAPTION_RE = re.compile(r"^\s*(?:圖|图|Figure)\s*\d+(?:\s*[.．:：]|　)", re.IGNORECASE)
_TABLE_ATTRIBUTION_RE = re.compile(r"^\s*(?:來源|来源|資料來源|Source)\s*[:：]", re.IGNORECASE)
_TABLE_NOTE_RE = re.compile(r"^\s*(?:註|注|Note|Notes)\s*[.．:：]", re.IGNORECASE)


def _keep_with_next(paragraph) -> None:
    paragraph.paragraph_format.keep_with_next = True


def _keep_table_together(table) -> None:
    """Hold a table to its caption, its rows to themselves, and its end to its attribution.

    A five-row table began at the foot of one page and ended at the top of the
    next, its caption stranded above the break and its attribution line below
    it, and a row broke in the middle of a cell. Rows never split. A short
    table keeps every row with the next, which also keeps the last row with
    the attribution line under it; a long table may break between rows, and
    only its last row holds on to the attribution.
    """
    rows = list(table.rows)
    for row in rows:
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(OxmlElement("w:cantSplit"))
    held = rows if len(rows) - 1 <= SHORT_TABLE_MAX_ROWS else rows[-1:]
    for row in held:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                _keep_with_next(paragraph)
    previous = table._tbl.getprevious()
    if previous is not None and previous.tag == qn("w:p"):
        text = "".join(node.text or "" for node in previous.iter(qn("w:t")))
        if _TABLE_CAPTION_RE.match(text):
            p_pr = previous.get_or_add_pPr()
            if p_pr.find(qn("w:keepNext")) is None:
                p_pr.append(OxmlElement("w:keepNext"))
    # A note under the attribution belongs to the table: "註：車體數值不含
    # 電池…" opened the next page, cut off from the table it annotates.
    attribution = table._tbl.getnext()
    note = attribution.getnext() if attribution is not None else None
    if (
        attribution is not None and note is not None
        and attribution.tag == qn("w:p") and note.tag == qn("w:p")
        and _TABLE_ATTRIBUTION_RE.match("".join(node.text or "" for node in attribution.iter(qn("w:t"))))
        and _TABLE_NOTE_RE.match("".join(node.text or "" for node in note.iter(qn("w:t"))))
    ):
        p_pr = attribution.get_or_add_pPr()
        if p_pr.find(qn("w:keepNext")) is None:
            p_pr.append(OxmlElement("w:keepNext"))


def _keep_figures_with_captions(doc) -> None:
    """A picture keeps with the caption directly under it."""
    paragraphs = doc.paragraphs
    for paragraph, following in zip(paragraphs, paragraphs[1:]):
        if paragraph._p.find(".//" + qn("w:drawing")) is not None and _FIGURE_CAPTION_RE.match(following.text):
            _keep_with_next(paragraph)


def _style_front_matter_title(docx_path: str, title: str) -> bool:
    """Give the front-matter title the Title style instead of Heading 1.

    As a Heading 1 the report's own title became the first entry of its table
    of contents. Only the first paragraph that is a Heading 1 reading exactly
    the title is restyled, and only when the document has a Title style.
    """
    title = " ".join(str(title or "").split())
    if not title:
        return False
    try:
        doc = Document(docx_path)
        style = doc.styles["Title"]
    except (KeyError, Exception):
        return False
    for paragraph in doc.paragraphs:
        if paragraph.style is not None and paragraph.style.name == "Heading 1":
            if " ".join(paragraph.text.split()) == title:
                paragraph.style = style
                _break_title_after_separator(doc, paragraph)
                doc.save(docx_path)
                return True
            return False
    return False


#: Where a title's subtitle begins.
_TITLE_SEPARATORS = ("：", ": ")


def _break_title_after_separator(doc: Document, paragraph) -> None:
    """Start a long title's subtitle on its own line.

    A title wider than the page wrapped wherever the line ran out, and the
    cover printed "…全生命週期二氧化" / "碳排放評估". When the whole title does
    not fit on one line and the part up to its colon does, the line breaks
    after the colon instead.
    """
    from ..language import CJK_RE

    style = paragraph.style
    size = None
    while style is not None and size is None:
        size = style.font.size
        style = style.base_style
    em_cm = (size.pt if size is not None else 12) / 72 * 2.54
    section = doc.sections[0]
    line_cm = (section.page_width - section.left_margin - section.right_margin) / 360000

    def width_cm(text: str) -> float:
        return sum(1.0 if CJK_RE.match(char) else 0.55 for char in text) * em_cm

    text = paragraph.text
    if "\n" in text or width_cm(text) <= line_cm:
        return
    for separator in _TITLE_SEPARATORS:
        cut = text.find(separator)
        if cut <= 0 or width_cm(text[:cut + len(separator)]) > line_cm:
            continue
        for run in paragraph.runs:
            at = run.text.find(separator)
            if at >= 0:
                end = at + len(separator)
                run.text = run.text[:end].rstrip() + "\n" + run.text[end:].lstrip()
                return
        return


def _apply_manual_table_borders(table) -> None:
    """Apply basic borders directly through WordprocessingML."""
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = f"w:{edge}"
        element = borders.find(qn(tag))
        if element is None:
            element = OxmlElement(tag)
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), "4")
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), "808080")


def _repair_missing_figures(docx_path: str, md_content: str) -> int:
    """Insert image files when pandoc failed to embed local markdown images."""
    image_matches = list(_IMAGE_LINK_RE.finditer(md_content))
    if not image_matches:
        return 0

    doc = Document(docx_path)
    if len(doc.inline_shapes) >= len(image_matches):
        return 0

    inserted = 0
    for match in image_matches:
        alt = match.group(1).strip()
        image_path = Path(match.group(2).strip().strip("<>"))
        if not image_path.exists():
            continue
        # Insert before the matching caption/alt paragraph when possible.
        target_para = None
        for para in doc.paragraphs:
            if alt and alt in para.text:
                target_para = para
                break
        if target_para is None:
            target_para = doc.add_paragraph()
        pic_para = target_para.insert_paragraph_before()
        pic_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = pic_para.add_run()
        run.add_picture(str(image_path), width=Inches(5.8))
        inserted += 1

    if inserted:
        doc.save(docx_path)
    return inserted


# ------------------------------------------------------------------
# Main node
# ------------------------------------------------------------------

def run_docx_render(state: ReportState) -> ReportState:
    """T15: DOCX_RENDER - convert markdown to .docx.

    Primary: pandoc with reference.docx template.
    Fallback: python-docx regex-based converter.
    Post-render: validates output structure.
    """
    qa_decision = state.qa.get("qa_decision")

    if qa_decision and qa_decision != "pass":
        raise QAHardBlockError(f"QA gate failed: {qa_decision}")

    # Select draft path per policy
    family = state.spec.get("report_profile", "academic_paper")
    policy = get_policy(family)

    if policy.citation.draft_prefer_marker_stripped:
        cited_md_path = state.drafts.get("publication_style_draft")
        if not cited_md_path or not Path(cited_md_path).exists():
            cited_md_path = state.drafts.get("merged_draft_cited_md")
        if not cited_md_path or not Path(cited_md_path).exists():
            cited_md_path = state.drafts.get("publication_draft_md")
    else:
        cited_md_path = state.drafts.get("publication_style_draft")
        if not cited_md_path or not Path(cited_md_path).exists():
            cited_md_path = state.drafts.get("merged_draft_cited_md")
        if not cited_md_path or not Path(cited_md_path).exists():
            cited_md_path = state.drafts.get("merged_draft_md")

    if not cited_md_path or not Path(cited_md_path).exists():
        raise QAHardBlockError("No merged draft found")

    with open(cited_md_path, encoding="utf-8") as f:
        md_content = f.read()

    if not md_content.strip():
        raise QAHardBlockError("Merged draft is empty")
    if PLACEHOLDER_TEXT in md_content:
        raise QAHardBlockError("Merged draft contains placeholder content")

    # Inject front matter at the top of the document
    front_matter_md = state.plan.get("front_matter_md", "")
    has_front_matter = bool(front_matter_md)
    if front_matter_md:
        md_content = front_matter_md + "\n\n---\n\n" + md_content

    # Remove orphan content after the canonical end of the main body
    md_content = _truncate_orphan_sections(md_content)

    # --- Mermaid diagram conversion (before sanity check) ---
    run_dir = WORKFLOW_RUNS_DIR / state.job_id
    md_content, mermaid_count = _convert_mermaid_blocks(md_content, run_dir)
    if mermaid_count > 0:
        state.output["mermaid_figures_converted"] = mermaid_count

    # Source tables first, so table numbering runs in reading order and the
    # figure pass continues the sequence rather than restarting it.
    evidence_ledger = load_jsonl(state.sources.get("evidence_ledger_path", ""))
    md_content, placed_tables, unresolved_tables = replace_table_placeholders(
        md_content, evidence_ledger, pointers=state.citations.get("table_pointers") or {}
    )
    if placed_tables:
        state.output["source_tables_placed"] = placed_tables
    if unresolved_tables:
        state.runtime.setdefault("warnings", []).append(
            "Unresolved source table placeholder(s): "
            + ", ".join(sorted(set(unresolved_tables)))
        )

    figure_manifest = _load_figure_manifest(state.output.get("figure_manifest_path", ""))
    md_content, resolved_figures, unresolved_figures = _replace_figure_placeholders(
        md_content, figure_manifest, table_start_number=placed_tables
    )
    # Tables the author typed into the draft still need "表 N 標題".
    native_tables = len(re.findall(r"^(?:表|Table)\s+\d+\.", md_content, re.MULTILINE))
    md_content, captioned_author_tables = caption_author_tables(
        md_content,
        start_number=max(placed_tables, native_tables),
        language=detect_document_language(md_content),
    )
    if captioned_author_tables:
        state.output["author_tables_captioned"] = captioned_author_tables
    if resolved_figures:
        state.output["figure_placeholders_resolved"] = resolved_figures
    if unresolved_figures:
        state.runtime.setdefault("warnings", []).append(
            "Unresolved figure placeholder(s): " + ", ".join(sorted(set(unresolved_figures)))
        )

    # --- Pre-render sanity gate ---
    facts_freeze = state.plan.get("facts_freeze")
    user_prompt = state.spec.get("user_prompt", "")
    prompt_fragments = []
    if user_prompt:
        prompt_fragments.append(user_prompt)
        prompt_fragments.append(" ".join(user_prompt.split()[:12]))
    sanity_issues = _pre_render_sanity_check(md_content, facts_freeze, prompt_fragments)
    if sanity_issues:
        issue_list = "; ".join(sanity_issues)
        logger.error(f"[DOCX_RENDER] Pre-render sanity check FAILED: {issue_list}")
        raise QAHardBlockError(
            f"Pre-render sanity check failed ({len(sanity_issues)} issue(s)): {issue_list}"
        )

    # Append publication reference list
    pub_ref_list_path = state.citations.get("publication_reference_list_path", "")
    pub_ref_md = ""
    if pub_ref_list_path and Path(pub_ref_list_path).exists():
        with open(pub_ref_list_path, encoding="utf-8") as f:
            pub_ref_md = f.read()

    # Handle inline References section and always remove it from body markdown.
    # If generated publication refs exist, they take precedence. Otherwise reuse
    # curated body references after filtering internal/project-only entries.
    # Academic profiles keep the strict publication-shape filter; other
    # profiles legitimately cite internal documents, so authored entries
    # survive and do not depend on the citation chain having curated anything.
    strict_refs = state.spec.get("report_profile", "academic_paper") in (
        "academic_paper", "admissions_report", "admissions_project_report"
    )
    from .cited_sources import reference_line_is_stated

    registry = state.sources.get("source_registry") or []
    stated = lambda line: reference_line_is_stated(line, registry)  # noqa: E731
    removed_refs: list[str] = []
    md_content, body_refs_md = _split_body_references(
        md_content, strict_refs=strict_refs, stated=stated, removed=removed_refs
    )
    if removed_refs:
        # Logged only, the author learned of the loss by reading the document.
        notice = (
            f"References: removed {len(removed_refs)} line(s) you wrote that no supplied file "
            "names by first author and year"
            + (" and that carry no DOI, journal or press" if strict_refs else "")
            + ": " + "; ".join(line.rstrip("。.;； ") for line in removed_refs[:5])
            + ". Add the work to a source file (or cite it in the notes) to keep it."
        )
        for key in ("warnings", "author_notices"):
            if notice not in state.runtime.setdefault(key, []):
                state.runtime[key].append(notice)

    curated_count = int(state.citations.get("curated_reference_count", 0) or 0)
    kept_stated = any(stated(line[2:]) for line in body_refs_md.splitlines() if line.startswith("- "))
    if not pub_ref_md.strip() and body_refs_md.strip() and (curated_count > 0 or not strict_refs or kept_stated):
        pub_ref_md = body_refs_md
    elif pub_ref_md.strip() and kept_stated:
        pub_ref_md = _merge_stated_references(pub_ref_md, body_refs_md, stated)

    # Append references to the end of the markdown for pandoc. The reference
    # artifact carries an English "## References" marker; localize it to the
    # blueprint title when the document language is Chinese.
    pub_ref_md = _localize_reference_heading(
        pub_ref_md, md_content, state.plan.get("blueprint") or {}
    )
    if state.spec.get("references") is False:
        # ``references: false``: a course report that is not to carry a list of
        # references (the owner's template has none). CITATION_BIND already
        # resolved the in-text (Author, Year) markers to nothing.
        pub_ref_md = ""
    if pub_ref_md.strip():
        md_content = _insert_before_appendices(md_content, pub_ref_md)

    # The calculation record goes out as its own document (below). It used to
    # close the report, and a course report ended on seven pages of variables,
    # switches and repeated parameters where its reader wanted an appendix.
    record_md = ""
    source_list_path = state.citations.get("publication_source_list_path", "")
    if source_list_path and Path(source_list_path).exists():
        record_md = Path(source_list_path).read_text(encoding="utf-8")
        if record_md.strip() and detect_document_language(md_content) == "zh":
            record_md = record_md.replace(
                SOURCE_LIST_HEADING, SOURCE_LIST_HEADING_ZH, 1
            ).replace(SOURCE_LIST_INTRO, SOURCE_LIST_INTRO_ZH, 1)

    run_dir = WORKFLOW_RUNS_DIR / state.job_id
    md_content = _absolutize_image_paths(
        md_content, run_dir, Path(cited_md_path).parent
    )
    if detect_document_language(md_content) == "zh":
        md_content = _normalize_cjk_typography(md_content)
    final_docx_path = run_dir / "rendered_report.docx"

    # Write the final markdown to a temp file for pandoc. The TOC field is
    # injected here (pandoc path only): --toc would place it before the
    # title page, and the fallback converter cannot consume raw openxml.
    toc_blueprint = state.plan.get("blueprint") or {}
    cover_title = ""
    if (toc_blueprint.get("section_order") or [])[:1] == ["cover"]:
        cover_title = localized_section_title(
            (toc_blueprint.get("sections") or {}).get("cover"),
            "cover",
            detect_document_language(md_content),
        )
    title_leads = (
        not has_front_matter
        and state.spec.get("task_intent") == "revise_existing"
    )
    # Resolve before writing the pandoc input: an unusable custom template must
    # hard-block rather than get swallowed into the python-docx fallback, and
    # the landscape sections below take their paper size from it.
    reference_doc = _resolve_reference_doc(state.spec)

    pandoc_input_md = run_dir / "pandoc_input.md"
    pandoc_md, flipped = _wrap_wide_tables(
        _inject_toc(
            _size_author_tables(md_content),
            has_front_matter,
            cover_title=cover_title,
            title_leads=title_leads,
            include_toc=state.spec.get("toc") is not False,
            title_break=state.spec.get("title_break") is not False,
        ),
        reference_doc,
    )
    if flipped:
        logger.info(
            f"[DOCX_RENDER] {flipped} landscape section(s) for tables of "
            f"{_LANDSCAPE_MIN_COLS}+ columns"
        )
    with open(pandoc_input_md, "w", encoding="utf-8") as f:
        f.write(pandoc_md)

    # --- Primary path: pandoc ---
    custom_template_requested = bool(str(state.spec.get("reference_docx_path") or "").strip())
    used_pandoc = False
    pandoc_warnings: list[str] = []
    try:
        used_pandoc = _render_via_pandoc(
            str(pandoc_input_md),
            str(final_docx_path),
            reference_doc=reference_doc,
            warnings_out=pandoc_warnings,
        )
    except Exception as exc:
        logger.warning(f"[DOCX_RENDER] pandoc path failed, falling back: {exc}")
        used_pandoc = False

    if not used_pandoc and custom_template_requested:
        raise QAHardBlockError(
            "Custom reference docx was requested but the pandoc render did not "
            "run; the python-docx fallback cannot apply a template, and "
            "shipping the default formatting instead would be the wrong document."
        )

    # --- Fallback path: python-docx ---
    if not used_pandoc:
        logger.info("[DOCX_RENDER] Using legacy python-docx converter")
        try:
            # Strip reference section from md_content for legacy converter
            # (it adds references separately with hanging indent)
            md_for_legacy = re.sub(
                rf"^#{{1,6}} {_REFS_HEADING_NAMES}\s*\n.*",
                "",
                md_content,
                flags=re.MULTILINE | re.DOTALL,
            )
            markdown_to_docx(md_for_legacy, str(final_docx_path), figure_manifest=figure_manifest)

            # Add APA references separately
            if pub_ref_md.strip():
                doc = Document(str(final_docx_path))
                _add_hanging_indent_references(doc, pub_ref_md)
                doc.save(str(final_docx_path))
        except Exception as exc:
            logger.exception("[DOCX_RENDER] legacy python-docx fallback failed")
            state.runtime["error"] = f"DOCX_RENDER failed: {type(exc).__name__}: {exc}"
            raise QAHardBlockError(f"DOCX render failed: {exc}") from exc

    # --- Post-render table styling ---
    if final_docx_path.exists():
        repaired_figures = _repair_missing_figures(str(final_docx_path), md_content)
        if repaired_figures:
            state.output["post_render_figures_repaired"] = repaired_figures
        _style_tables_post_render(str(final_docx_path))
        cjk_font = str(state.spec.get("cjk_font") or "").strip()
        if cjk_font:
            _apply_cjk_font(str(final_docx_path), cjk_font)
        _apply_document_language(str(final_docx_path), detect_document_language(md_content))
        front_matter = state.plan.get("front_matter") or {}
        if has_front_matter:
            _style_front_matter_title(str(final_docx_path), front_matter.get("title", ""))
            _style_front_matter_bylines(str(final_docx_path), front_matter)
        if cjk_font:
            # After the title styling: that step makes text bold too.
            _apply_cjk_bold_font(str(final_docx_path), state.spec)
        _normalize_doc_properties(
            str(final_docx_path), front_matter.get("title", ""), _creator_name(front_matter)
        )
    if record_md.strip():
        record_path = _render_calculation_record(
            record_md, run_dir, _resolve_reference_doc(state.spec) if used_pandoc else None, used_pandoc
        )
        if record_path:
            _apply_document_language(str(record_path), detect_document_language(record_md))
            if str(state.spec.get("cjk_font") or "").strip():
                _apply_cjk_font(str(record_path), str(state.spec["cjk_font"]))
                _apply_cjk_bold_font(str(record_path), state.spec)
            state.output["calculation_record_docx_path"] = str(record_path)

    # --- Post-render validation ---
    validation_issues = _validate_docx(str(final_docx_path), md_content)
    # The renderer's own account of what it could not do belongs with the
    # checks that read the file afterwards, not in a log line nobody keeps.
    validation_issues.extend(f"pandoc: {item}" for item in pandoc_warnings)
    if custom_template_requested:
        carried = _reference_doc_body_carryover(reference_doc)
        if carried:
            validation_issues.append(
                "the reference .docx supplied its styles but not its own content; "
                f"this text is in the template and not in the report: {carried}"
            )
    if validation_issues:
        logger.warning(
            f"[DOCX_RENDER] Post-render validation issues: {'; '.join(validation_issues)}"
        )
        # Store issues but do not hard-block; the file may still be usable.
        state.runtime["docx_validation_issues"] = validation_issues

    renderer_used = "pandoc" if used_pandoc else "python-docx (fallback)"
    logger.info(
        f"[DOCX_RENDER] Done: renderer={renderer_used}, "
        f"output={final_docx_path}, "
        f"size={final_docx_path.stat().st_size if final_docx_path.exists() else 0} bytes"
    )

    # Surface renderer fallback as a warning the agent can see
    if not used_pandoc:
        state.runtime.setdefault("warnings", []).append(
            "?? DOCX was rendered using the python-docx fallback converter instead of pandoc. "
            "Output quality is degraded: tables may be broken, no table of contents, "
            "and complex formatting may be lost. Install pandoc for production-quality output: "
            "winget install JohnMacFarlane.Pandoc (Windows) / apt install pandoc (Linux)"
        )

    state.output["final_docx_path"] = str(final_docx_path)
    state.output["rendered_docx_path"] = str(final_docx_path)
    state.output["renderer_used"] = renderer_used
    # The template that was actually used, which is the user's whenever they
    # supplied one. Recording the packaged default here sent both template
    # reports to read a file the author never gave: the style map compared the
    # output against the built-in reference, and the field-fill report scanned
    # the built-in for placeholders, found none, and reported field_count 0 with
    # status pass — a clean bill of health for a template whose fields it had
    # not looked at.
    state.output["reference_docx_path"] = str(reference_doc) if reference_doc.exists() else ""
    state.output["reference_docx_applied"] = bool(used_pandoc and reference_doc.exists())
    return state

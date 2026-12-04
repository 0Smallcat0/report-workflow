"""Semi-structured parser for PDF, DOCX, TXT files."""
import re


def table_to_text(table: list[list[str]]) -> str:
    """Convert table cells into searchable text."""
    rows = []
    for row in table:
        rows.append(" | ".join(str(cell).strip() for cell in row if cell is not None))
    return "\n".join(rows)


#: A character this much smaller than the page's body text, set against a
#: body character, is a sub- or superscript: the 2 of CO₂, the 2 of m², a
#: footnote mark.
SCRIPT_SIZE_RATIO = 0.8
#: How close, in points, a script must sit to the character it is attached to.
SCRIPT_ADJACENT_GAP = 1.5


def _page_text(page, **text_options) -> str:
    """The page's text with sub- and superscripts kept on their own line.

    pdfplumber groups characters into lines by their top edge, and a subscript
    set 5.8 pt lower than the letters beside it fell outside the 3 pt
    tolerance: every "CO₂e/km" in the ICCT white paper came out "CO e/km" with
    the 2 on a line of its own. A claim writing "63 g CO2e/km" then shared no
    term with its source and was blocked, and the stray digits read as figures.

    A small character touching a body-size character it overlaps vertically is
    placed on that character's line before the text is assembled. Anything
    else — a chart label, a rotated axis title — is left where it is.

    ``text_options`` go to pdfplumber's text extraction unchanged.
    ``check-draft`` reads a page a second way with them, in the order the PDF
    stores its text and with a tighter gap for a space.
    """
    chars = list(getattr(page, "chars", None) or [])
    sizes = sorted(float(char.get("size") or 0) for char in chars)
    body = sizes[len(sizes) // 2] if sizes else 0
    small = [char for char in chars if float(char.get("size") or 0) < body * SCRIPT_SIZE_RATIO]
    if not body or not small:
        return page.extract_text(**text_options) or ""

    def is_body(char: dict) -> bool:
        return float(char.get("size") or 0) >= body * SCRIPT_SIZE_RATIO and char.get("upright", True)

    by_left: dict[int, list[dict]] = {}
    by_right: dict[int, list[dict]] = {}
    for char in chars:
        if is_body(char):
            by_left.setdefault(int(char["x0"]), []).append(char)
            by_right.setdefault(int(char["x1"]), []).append(char)

    placed: list[dict] = []
    for char in chars:
        if is_body(char) or not char.get("upright", True):
            placed.append(char)
            continue
        left, right = int(char["x0"]), int(char["x1"])
        neighbours = [
            other
            for key in (left - 1, left, left + 1)
            for other in by_right.get(key, [])
            if abs(other["x1"] - char["x0"]) <= SCRIPT_ADJACENT_GAP
        ] + [
            other
            for key in (right - 1, right, right + 1)
            for other in by_left.get(key, [])
            if abs(other["x0"] - char["x1"]) <= SCRIPT_ADJACENT_GAP
        ]
        neighbours = [other for other in neighbours if other["top"] < char["bottom"] and char["top"] < other["bottom"]]
        if not neighbours:
            placed.append(char)
            continue
        anchor = min(neighbours, key=lambda other: abs(other["top"] - char["top"]))
        moved = dict(char)
        moved["top"], moved["bottom"] = anchor["top"], anchor["bottom"]
        if "doctop" in anchor:
            moved["doctop"] = anchor["doctop"]
        placed.append(moved)

    from pdfplumber.utils import extract_text

    return extract_text(placed, **text_options) or ""


def parse_pdf(file_path: str) -> dict:
    """Parse PDF using pdfplumber."""
    try:
        import pdfplumber
        blocks = []
        all_text = []
        no_text_pages = []
        image_pages = []
        with pdfplumber.open(file_path) as pdf:
            for page_num, page in enumerate(pdf.pages, 1):
                if getattr(page, "images", None):
                    image_pages.append(page_num)
                text = _page_text(page)
                if not text.strip():
                    no_text_pages.append(page_num)
                if text.strip():
                    all_text.append(text)
                    blocks.append({
                        "block_id": f"page_{page_num}",
                        "block_type": "paragraph",
                        "content": text,
                        "page_number": page_num,
                        "table_data": None
                    })
                tables = page.extract_tables()
                for t_idx, raw_table in enumerate(tables):
                    # pdfplumber reports a merged or blank cell as None, and the
                    # block model holds strings. One such cell in any table of
                    # any page used to stop prepare with a hundred-line
                    # validation dump naming neither the file nor the page.
                    table = [
                        ["" if cell is None else str(cell) for cell in row]
                        for row in raw_table
                        if row is not None
                    ]
                    table_text = table_to_text(table)
                    blocks.append({
                        "block_id": f"page_{page_num}_table_{t_idx}",
                        "block_type": "table",
                        "content": table_text,
                        "page_number": page_num,
                        "table_data": table
                    })
                    if table_text:
                        all_text.append(table_text)
            page_count = len(pdf.pages)
        if not blocks and page_count:
            # Pages opened fine and held no text: that is a scan, and saying so
            # is a fact the reader can act on. The generic "contains no readable
            # content" is equally true of an empty file, so a student attaching
            # the handout their department scanned was told something that reads
            # like "your file is broken".
            return {
                "blocks": [],
                "error": (
                    f"the PDF has {page_count} page(s) but no text layer, which is what a "
                    "scan looks like; supply a text-based PDF or run OCR on this one first"
                ),
                "success": False,
            }
        return {
            "blocks": blocks,
            "raw_content": "\n\n".join(all_text),
            "no_text_pages": no_text_pages,
            "image_pages": image_pages,
            "success": True
        }
    except Exception as e:
        return {"blocks": [], "error": str(e), "success": False}


def parse_docx(file_path: str) -> dict:
    """Parse DOCX using python-docx."""
    try:
        from docx import Document

        from .office_math import cell_text, element_text
        doc = Document(file_path)
        blocks = []
        all_text = []
        for i, para in enumerate(doc.paragraphs):
            # element_text rather than para.text: the latter is the runs only,
            # so a paragraph holding a Word equation arrived with a hole where
            # the formula had been, and one holding nothing else arrived empty
            # and was skipped here without trace.
            text = element_text(para._p).strip()
            if not text:
                continue
            all_text.append(text)
            block_type = "paragraph"
            if para.style.name.startswith("Heading"):
                block_type = "heading"
            blocks.append({
                "block_id": f"para_{i}",
                "block_type": block_type,
                "content": text,
                "page_number": None,
                "table_data": None
            })
        def _cell_text(raw: str) -> str:
            """One cell read as one cell.

            A header merged across two columns comes back from python-docx as
            both underlying cells, each holding the label twice with a newline
            between. Kept verbatim, the header row broke into three lines of
            different widths, the data row no longer lined up with it, and the
            row 機台 A1 / 5 / 7 reached the ledger as
            {"機台": "A1", "解析度(μm)\\n解析度(μm)": "7"} — the 5 μm reading
            dropped at ingestion and a column keyed on text nobody wrote.

            Repeated identical segments are the library's echo of one merged
            label, so one is kept; anything else joins with a space, because a
            cell holding two different lines really does hold both.
            """
            segments = [part.strip() for part in str(raw).splitlines() if part.strip()]
            if not segments:
                return ""
            if len(set(segments)) == 1:
                return segments[0]
            return " ".join(segments)

        for t_idx, table in enumerate(doc.tables):
            rows = []
            for row in table.rows:
                rows.append([_cell_text(cell_text(cell._tc)) for cell in row.cells])
            table_text = table_to_text(rows)
            blocks.append({
                "block_id": f"table_{t_idx}",
                "block_type": "table",
                "content": table_text,
                "page_number": None,
                "table_data": rows
            })
            if table_text:
                all_text.append(table_text)
        return {
            "blocks": blocks,
            "raw_content": "\n\n".join(all_text),
            "success": True
        }
    except Exception as e:
        return {"blocks": [], "error": str(e), "success": False}


def parse_txt(file_path: str) -> dict:
    """Parse TXT file by splitting into heading/paragraph/list/code blocks.

    Adds line_start, line_end, content_hash, source_file_path, and quote metadata
    to every block so evidence can be traced back to exact source locations.
    """
    import hashlib

    try:
        from .source_text import read_source_lines

        lines = read_source_lines(file_path)

        blocks = []
        all_text_parts = []
        block_counter = 0
        i = 0

        while i < len(lines):
            raw_line = lines[i]
            stripped = raw_line.strip()

            # ---------- heading ----------
            if HEADING_RE.match(stripped):
                # Consume all leading heading lines
                heading_texts = []
                while i < len(lines) and HEADING_RE.match(lines[i].strip()):
                    heading_texts.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(heading_texts)
                line_start = i - len(heading_texts) + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"txt_{block_counter}",
                    "block_type": "heading",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content,
                })
                continue

            # ---------- code block ([code] ... [/code] or ``` ```) ----------
            if stripped.startswith("[code]") or stripped.startswith("```"):
                code_lines = []
                code_start = i
                # Consume until closing delimiter
                i += 1
                while i < len(lines):
                    end_marker = lines[i].strip()
                    if end_marker.startswith("[/code]") or end_marker.startswith("```"):
                        i += 1
                        break
                    code_lines.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(code_lines)
                line_start = code_start + 1
                line_end = i - 1
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"txt_{block_counter}",
                    "block_type": "code_block",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                all_text_parts.append(content)
                continue

            # ---------- delimited table ----------
            table_rows, table_end = _delimited_table_rows(lines, i)
            if table_rows:
                table_lines = [lines[n].rstrip() for n in range(i, table_end)]
                content = "\n".join(table_lines)
                all_text_parts.extend(table_lines)
                line_start = i + 1
                line_end = table_end
                i = table_end
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "table",
                    "content": content,
                    "page_number": None,
                    "table_data": table_rows,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                continue

            # ---------- list item ----------
            if stripped.startswith("- ") or stripped.startswith("* ") or stripped.startswith("+ "):
                list_items = []
                list_start = i
                while i < len(lines):
                    line_stripped = lines[i].strip()
                    is_bullet = (
                        line_stripped.startswith("- ")
                        or line_stripped.startswith("* ")
                        or line_stripped.startswith("+ ")
                    )
                    # A wrapped bullet continues on indented lines; splitting
                    # them into separate blocks fragments one logical entry
                    # (e.g. one literature citation) across evidence units.
                    is_continuation = (
                        bool(list_items)
                        and bool(line_stripped)
                        and lines[i][:1] in (" ", "\t")
                        and not is_bullet
                    )
                    if not (is_bullet or is_continuation):
                        break
                    list_items.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(list_items)
                line_start = list_start + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"txt_{block_counter}",
                    "block_type": "list_item",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                continue

            # ---------- numbered list ----------
            import re as _re
            numbered = _re.compile(r"^\d+[.)]\s").match
            if numbered(stripped):
                num_items = []
                num_start = i
                while i < len(lines) and numbered(lines[i].strip()):
                    num_items.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(num_items)
                line_start = num_start + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"txt_{block_counter}",
                    "block_type": "list_item",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                continue

            # ---------- blank line ----------
            if not stripped:
                i += 1
                continue

            # ---------- paragraph (collect non-blank lines until blank or heading) ----------
            para_lines = []
            para_start = i
            while i < len(lines) and lines[i].strip() and not HEADING_RE.match(lines[i].strip()):
                # A pasted table usually follows its lead-in sentence with no
                # blank line between them, so the paragraph has to yield to it
                # or the whole table is swallowed as prose.
                if para_lines and _delimited_table_rows(lines, i)[0]:
                    break
                para_lines.append(lines[i].rstrip())
                all_text_parts.append(lines[i].rstrip())
                i += 1
            if para_lines:
                content = "\n".join(para_lines)
                line_start = para_start + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"txt_{block_counter}",
                    "block_type": "paragraph",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })

        return {
            "blocks": blocks,
            "raw_content": "\n".join(all_text_parts),
            "success": True,
        }
    except Exception as e:
        return {"blocks": [], "error": str(e), "success": False}


_PIPE_SEPARATOR_ROW_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_MIN_TABLE_ROWS = 2
_MIN_TABLE_COLUMNS = 2


def _split_table_row(line: str) -> list[str] | None:
    """Cells of one delimited row, or None when the line is not one.

    Two notations reach us. Pasting a selection out of a spreadsheet yields
    tab-separated lines — the most common way a measurement table enters a
    notes file — and hand-written markdown yields pipe rows. Both are tables;
    only the delimiter differs.
    """
    stripped = line.strip()
    if not stripped:
        return None
    if "\t" in line:
        cells = [cell.strip() for cell in line.rstrip("\n").split("\t")]
    elif stripped.count("|") >= _MIN_TABLE_COLUMNS - 1 and _PIPE_SEPARATOR_ROW_RE.match(stripped) is None:
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
    else:
        return None
    if len(cells) < _MIN_TABLE_COLUMNS:
        return None
    if not any(cells):
        return None
    return cells


def _delimited_table_rows(lines: list[str], start: int) -> tuple[list[list[str]], int]:
    """Consume a delimited table starting at ``start``.

    Returns ``(rows, end_index)``, or ``([], start)`` when there is no table
    here. A run must hold at least two rows of the same column count before it
    counts, so an ordinary sentence that happens to contain a tab or a vertical
    bar stays prose.
    """
    first = _split_table_row(lines[start])
    if first is None:
        return [], start

    width = len(first)
    rows = [first]
    index = start + 1
    while index < len(lines):
        if _PIPE_SEPARATOR_ROW_RE.match(lines[index].strip()):
            # Markdown's header underline carries no data.
            index += 1
            continue
        cells = _split_table_row(lines[index])
        if cells is None or len(cells) != width:
            break
        rows.append(cells)
        index += 1

    if len(rows) < _MIN_TABLE_ROWS:
        return [], start
    return rows, index


#: A heading needs whitespace after its hashes. Without that rule an Obsidian
#: tag line — "#熱傳 #實驗 #待複查", which is how a note is filed — was typed as a
#: heading, and CommonMark does not call it one either.
HEADING_RE = re.compile(r"^#{1,6}(?:\s|$)")

#: Obsidian's own comment: %%like this%%, inline or fenced by lines holding
#: nothing else. The author cannot see it in their reading view, which is the
#: point of it, so a note saying "the 4.0 reading is not calibrated, do not use
#: the number" became citable evidence and — revising that note — was printed
#: into the document they hand in. Removed with its line count intact, so every
#: line number still points at the real line of the real file.
_OBSIDIAN_COMMENT_INLINE_RE = re.compile(r"%%(?!\s*$)[^\n]*?%%")
_OBSIDIAN_COMMENT_FENCE_RE = re.compile(r"^\s*%%\s*$")


def strip_obsidian_comments(text: str) -> str:
    """Blank out %% comments, keeping one line for every line that was there."""
    if "%%" not in text:
        return text
    from .source_text import split_source_lines

    out: list[str] = []
    inside = False
    for line in split_source_lines(text):
        ending = line[len(line.rstrip("\r\n")):]
        body = line.rstrip("\r\n")
        if _OBSIDIAN_COMMENT_FENCE_RE.match(body):
            inside = not inside
            out.append(ending)
            continue
        if inside:
            out.append(ending)
            continue
        out.append(_OBSIDIAN_COMMENT_INLINE_RE.sub("", body) + ending)
    return "".join(out)


_FRONT_MATTER_FENCE_RE = re.compile(r"^\s*(?:---|\.\.\.)\s*$")
_FRONT_MATTER_KEY_RE = re.compile(r"^[A-Za-z_][\w .-]*:(?:\s|$)")
_FRONT_MATTER_ITEM_RE = re.compile(r"^\s*-\s+\S")
_FRONT_MATTER_MAX_LINES = 60


def _front_matter_end(lines: list[str]) -> int:
    """Index of the first line after YAML front matter, or 0 when there is none.

    A note exported from a vault opens with the vault's own bookkeeping — type,
    tags, status, created, summary — and that whole block arrived as one
    paragraph of citable evidence. A claim could then trace to
    ``created: 2026-07-12``, or to the note's one-line summary, and clear the
    gate with nothing measured behind it; meanwhile the entry count that asks
    "is there enough material here" was handed a free one.

    It is not content, so it is not read as content. The check is strict on
    purpose: an opening rule followed by anything that is not a YAML key, a list
    item or a continuation leaves the document exactly as it was, because a
    horizontal rule at the top of a document is a real thing to write.
    """
    if not lines or not _FRONT_MATTER_FENCE_RE.match(lines[0].rstrip("\n")):
        return 0
    for index in range(1, min(len(lines), _FRONT_MATTER_MAX_LINES)):
        text = lines[index].rstrip("\n")
        if _FRONT_MATTER_FENCE_RE.match(text):
            return index + 1
        if not text.strip():
            continue
        if (
            _FRONT_MATTER_KEY_RE.match(text)
            or _FRONT_MATTER_ITEM_RE.match(text)
            or text[:1] in (" ", "\t")
        ):
            continue
        return 0
    return 0


def parse_markdown(file_path: str) -> dict:
    """Parse Markdown file by splitting into heading/paragraph/list/code blocks.

    Adds line_start, line_end, content_hash, source_file_path, and quote metadata
    to every block so evidence can be traced back to exact source locations.
    Markdown headings start with # (like parse_txt for TXT files).
    """
    import hashlib

    try:
        from .source_text import read_source_text, split_source_lines

        lines = split_source_lines(strip_obsidian_comments(read_source_text(file_path)))

        blocks = []
        all_text_parts = []
        block_counter = 0
        # Start past the vault's own bookkeeping. The list keeps its full length
        # so every line number reported below still points at the real line of
        # the real file.
        i = _front_matter_end(lines)

        while i < len(lines):
            raw_line = lines[i]
            stripped = raw_line.strip()

            # ---------- heading ----------
            if HEADING_RE.match(stripped):
                # Consume all leading heading lines
                heading_texts = []
                while i < len(lines) and HEADING_RE.match(lines[i].strip()):
                    heading_texts.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(heading_texts)
                line_start = i - len(heading_texts) + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "heading",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content,
                })
                continue

            # ---------- code block (``` ``` or [code] [/code]) ----------
            if stripped.startswith("[code]") or stripped.startswith("```"):
                code_lines = []
                code_start = i
                i += 1
                while i < len(lines):
                    end_marker = lines[i].strip()
                    if end_marker.startswith("[/code]") or end_marker.startswith("```"):
                        i += 1
                        break
                    code_lines.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(code_lines)
                line_start = code_start + 1
                line_end = i - 1
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "code_block",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                all_text_parts.append(content)
                continue

            # ---------- delimited table ----------
            table_rows, table_end = _delimited_table_rows(lines, i)
            if table_rows:
                table_lines = [lines[n].rstrip() for n in range(i, table_end)]
                content = "\n".join(table_lines)
                all_text_parts.extend(table_lines)
                line_start = i + 1
                line_end = table_end
                i = table_end
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "table",
                    "content": content,
                    "page_number": None,
                    "table_data": table_rows,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                continue

            # ---------- list item ----------
            if stripped.startswith("- ") or stripped.startswith("* ") or stripped.startswith("+ "):
                list_items = []
                list_start = i
                while i < len(lines):
                    line_stripped = lines[i].strip()
                    is_bullet = (
                        line_stripped.startswith("- ")
                        or line_stripped.startswith("* ")
                        or line_stripped.startswith("+ ")
                    )
                    # A wrapped bullet continues on indented lines; splitting
                    # them into separate blocks fragments one logical entry
                    # (e.g. one literature citation) across evidence units.
                    is_continuation = (
                        bool(list_items)
                        and bool(line_stripped)
                        and lines[i][:1] in (" ", "\t")
                        and not is_bullet
                    )
                    if not (is_bullet or is_continuation):
                        break
                    list_items.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(list_items)
                line_start = list_start + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "list_item",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                continue

            # ---------- numbered list ----------
            import re as _re
            numbered = _re.compile(r"^\d+[.)]\s").match
            if numbered(stripped):
                num_items = []
                num_start = i
                while i < len(lines) and numbered(lines[i].strip()):
                    num_items.append(lines[i].rstrip())
                    all_text_parts.append(lines[i].rstrip())
                    i += 1
                content = "\n".join(num_items)
                line_start = num_start + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "list_item",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })
                continue

            # ---------- blank line ----------
            if not stripped:
                i += 1
                continue

            # ---------- paragraph ----------
            para_lines = []
            para_start = i
            while i < len(lines) and lines[i].strip() and not HEADING_RE.match(lines[i].strip()):
                # A pasted table usually follows its lead-in sentence with no
                # blank line between them, so the paragraph has to yield to it
                # or the whole table is swallowed as prose.
                if para_lines and _delimited_table_rows(lines, i)[0]:
                    break
                para_lines.append(lines[i].rstrip())
                all_text_parts.append(lines[i].rstrip())
                i += 1
            if para_lines:
                content = "\n".join(para_lines)
                line_start = para_start + 1
                line_end = i
                block_counter += 1
                content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
                blocks.append({
                    "block_id": f"md_{block_counter}",
                    "block_type": "paragraph",
                    "content": content,
                    "page_number": None,
                    "table_data": None,
                    "source_file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "content_hash": content_hash,
                    "quote": content[:200] + ("..." if len(content) > 200 else ""),
                })

        return {
            "blocks": blocks,
            "raw_content": "\n".join(all_text_parts),
            "success": True,
        }
    except Exception as e:
        return {"blocks": [], "error": str(e), "success": False}


def parse_semi_structured(file_path: str, file_type: str) -> dict:
    """Parse semi-structured file and return content blocks."""
    if file_type == "pdf":
        result = parse_pdf(file_path)
    elif file_type == "docx":
        result = parse_docx(file_path)
    elif file_type in ("txt", "md"):
        # md is handled by parse_markdown (same block structure as txt)
        result = parse_markdown(file_path)
    else:
        return {"blocks": [], "error": f"Unsupported file type: {file_type}", "success": False}

    # Enrich blocks with Chinese heuristic annotations when CJK content detected
    if result.get("success") and result.get("blocks"):
        raw = result.get("raw_content", "")
        if _has_cjk_content(raw):
            annotate_chinese_heuristics(result["blocks"])

    return result


# ------------------------------------------------------------------
# Chinese engineering document heuristics (ported from report-from-notebooklm)
# ------------------------------------------------------------------

import re as _re_module

from ..language import CJK_RE as _CJK_RE
_FORMULA_HINT_RE = _re_module.compile(r"(=|\b(?:Re|Cd|C_D|CL|C_L|Cp|C_p)\b|ρ|ν|μ|sqrt|√)")
_QUESTION_RE = _re_module.compile(r"^\d+[.、)]")
_SECTION_HEADING_RE = _re_module.compile(r"^(?:[一二三四五六七八九十]+[、.]|[IVX]+[.])")
_NUMBER_RE = _re_module.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_CONSTANT_KEYWORDS = (
    "直徑", "弦長", "厚度", "密度", "黏度", "流速",
    "壓力", "攻角", "面積", "雷諾數",
    "Pa", "mm", "cm", "m/s", "kg", "gf", "Hz",
)
_TABLE_HINT_KEYWORDS = ("表", "Table", "data", "資料")


def _has_cjk_content(text: str) -> bool:
    """Return True if text contains significant CJK characters (>5%)."""
    if not text:
        return False
    cjk_count = len(_CJK_RE.findall(text[:2000]))
    return cjk_count > len(text[:2000]) * 0.05


def annotate_chinese_heuristics(blocks: list[dict]) -> None:
    """Enrich parsed blocks with Chinese engineering document annotations.

    Adds optional hint fields to each block:
      - chinese_hints.formula_hint: True if line contains formula patterns
      - chinese_hints.constant_hint: True if line contains constant/unit keywords
      - chinese_hints.question_hint: True if line looks like a numbered question
      - chinese_hints.table_hint: True if line references a table
      - chinese_hints.section_heading: True if line matches Chinese section heading pattern
    """
    for block in blocks:
        content = block.get("content", "")
        if not content:
            continue

        hints: dict = {}
        lines = content.splitlines()

        # Formula detection
        if _FORMULA_HINT_RE.search(content):
            hints["formula_hint"] = True

        # Constant/unit detection
        if any(kw in content for kw in _CONSTANT_KEYWORDS):
            hints["constant_hint"] = True
            # Also check if numbers are present alongside constants
            if _NUMBER_RE.search(content):
                hints["numeric_constant"] = True

        # Question detection (numbered questions in discussion sections)
        for line in lines:
            stripped = line.strip()
            if _QUESTION_RE.match(stripped):
                hints["question_hint"] = True
                break

        # Table reference detection
        if any(kw in content for kw in _TABLE_HINT_KEYWORDS):
            hints["table_hint"] = True

        # Chinese section heading detection
        for line in lines:
            stripped = line.strip()
            if _SECTION_HEADING_RE.match(stripped):
                hints["section_heading"] = True
                break

        if hints:
            block["chinese_hints"] = hints


"""The reference list of a finished document, as one string per reference.

``report-workflow check-references`` takes a draft written anywhere -- by hand,
by ChatGPT, by Deep Research -- so it reads the formats such a draft arrives
in: .docx, .md, .txt, and .bib. Only the reference section is read when the
document has one; a file with no such heading is taken to be the list itself.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

#: What a heading is numbered with: "7.", "5.2", "六、", "（三）", "第五章", "VII.".
_CJK_DIGITS = "一二三四五六七八九十壹貳參肆伍陸柒捌玖拾"
_ORDINAL = (
    rf"(?:\d+(?:\.\d+)*[.)、．]?\s*|[{_CJK_DIGITS}]+\s*[、.．]\s*|[（(][{_CJK_DIGITS}\d]+[)）]\s*|"
    rf"第[{_CJK_DIGITS}\d]+[章節]\s*[、：:]?\s*|[IVX]+\.\s+)"
)
_HEADING_RE = re.compile(
    rf"^\s*(?:#+\s*)?[*_]*{_ORDINAL}?"
    r"(references|references cited|references and notes|reference list|bibliography|works cited|"
    r"literature cited|sources|"
    r"(?:主要)?(?:參考|参考|引用)(?:文獻|文献|資料|资料|書目|书目)(?:與資料|及資料|來源)?|參考文獻與資料來源|文獻)"
    r"[*_]*\s*[:：]?\s*[*_]*\s*$",
    re.IGNORECASE,
)
_NEXT_SECTION_RE = re.compile(
    rf"^\s*(#+\s+\S|(?:{_ORDINAL})?(?:appendix\b|附錄|附录)|[{_CJK_DIGITS}]+、\S{{1,12}}\s*$)", re.IGNORECASE
)
_MARKER_RE = re.compile(r"^\s*(?:\[\d+\]|［\d+］|\(\d{1,3}\)\s+(?=[^\W\d_])|\d+[.)、]\s|[-*•]\s)")
_YEAR_RE = re.compile(r"(?<!\d)(?:1[89]\d\d|20\d\d)(?!\d)")
_LINK_RE = re.compile(r"https?://|\b10\.\d{4,9}/|arxiv", re.IGNORECASE)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
#: Not text of the paragraph they sit in: deleted text, the source and target
#: of a move, a text box, and the copy of a drawing kept for old readers.
_SKIPPED = {f"{_W}del", f"{_W}moveFrom", f"{_W}txbxContent", f"{_W}pPr", f"{_W}rPr"}


def _docx_paragraphs(path: Path) -> list[tuple[str, bool]]:
    """Each body paragraph's text, and whether it is a heading.

    Read from the XML rather than with python-docx, whose ``paragraphs`` leaves
    out content controls -- and Word, Zotero and EndNote put a generated
    bibliography inside one. It also lets the browser page run this module
    without python-docx.
    """

    with zipfile.ZipFile(path) as package:
        body = ET.fromstring(package.read("word/document.xml")).find(f"{_W}body")
        names = set(package.namelist())
        styles: dict[str, str] = {}
        if "word/styles.xml" in names:
            for style in ET.fromstring(package.read("word/styles.xml")).iter(f"{_W}style"):
                name = style.find(f"{_W}name")
                styles[style.get(f"{_W}styleId", "")] = (name.get(f"{_W}val", "") if name is not None else "").lower()
        links: dict[str, str] = {}
        if "word/_rels/document.xml.rels" in names:
            for rel in ET.fromstring(package.read("word/_rels/document.xml.rels")):
                if rel.get("Type", "").endswith("/hyperlink"):
                    links[rel.get("Id", "")] = rel.get("Target", "")

    paragraphs: list[tuple[str, bool]] = []

    def text_of(node: ET.Element, out: list[str], targets: list[str]) -> None:
        for child in node:
            if child.tag in _SKIPPED or child.tag.endswith("}Fallback"):
                continue
            if child.tag == f"{_W}t":
                out.append(child.text or "")
            elif child.tag == f"{_W}tab":
                out.append("\t")
            elif child.tag in (f"{_W}br", f"{_W}cr"):
                out.append("\n")
            elif child.tag == f"{_W}noBreakHyphen":
                out.append("-")
            else:
                if child.tag == f"{_W}hyperlink":
                    targets.append(links.get(child.get(_R_ID, ""), ""))
                text_of(child, out, targets)

    def walk(node: ET.Element) -> None:
        for child in node:
            if child.tag == f"{_W}p":
                ppr = child.find(f"{_W}pPr")
                style_node = ppr.find(f"{_W}pStyle") if ppr is not None else None
                style_id = style_node.get(f"{_W}val", "") if style_node is not None else ""
                style = styles.get(style_id, style_id.lower())
                if re.match(r"toc ?\d", style):
                    continue
                out: list[str] = []
                targets: list[str] = []
                text_of(child, out, targets)
                text = "".join(out)
                # "Smith (2020). Title." with the DOI only behind the link.
                target = next((t for t in targets if t.startswith("http")), "")
                if target and text.strip() and not _LINK_RE.search(text):
                    text = f"{text.rstrip()} {target}"
                heading = style.startswith("heading") or style == "title"
                paragraphs.extend((line, heading) for line in _packed_lines(text))
            elif child.tag not in (f"{_W}tbl", f"{_W}del", f"{_W}moveFrom"):
                walk(child)

    if body is not None:
        walk(body)
    return paragraphs


def _packed_lines(text: str) -> list[str]:
    """A paragraph as itself, or as its lines when each line is an entry of its own."""

    lines = [line for line in text.split("\n") if line.strip()]
    if len(lines) > 1 and (
        all(_MARKER_RE.match(line) for line in lines) or all(_YEAR_RE.search(line) for line in lines)
        or _HEADING_RE.match(lines[0])
    ):
        return lines
    return [text]


def _bib_entries(text: str) -> list[str]:
    """One citation-shaped string per BibTeX entry: authors (year). title. doi."""

    entries = []
    for body in re.split(r"(?m)^\s*@", text)[1:]:
        fields = {
            key.lower(): " ".join(value.replace("{", "").replace("}", "").split())
            for key, value in re.findall(r"(\w+)\s*=\s*[{\"](.*?)[}\"]\s*,?\s*$", body, flags=re.M | re.S)
        }
        if not fields.get("title"):
            continue
        # BibTeX writes "Family, Given"; a reference writes the given name first.
        names = [name.strip() for name in fields.get("author", "").split(" and ") if name.strip()]
        authors = ", ".join(" ".join(reversed(name.split(",", 1))).strip() for name in names)
        parts = [f"{authors} ({fields['year']})." if fields.get("year") else f"{authors}.", f"{fields['title']}."]
        venue = fields.get("journal") or fields.get("booktitle") or fields.get("publisher")
        if venue:
            parts.append(f"{venue}.")
        if fields.get("doi"):
            parts.append(f"doi:{fields['doi']}")
        elif fields.get("eprint") and "arxiv" in (fields.get("archiveprefix", "") + fields.get("journal", "")).lower():
            parts.append(f"arXiv:{fields['eprint']}")
        entries.append(" ".join(part for part in parts if part.strip(" .")))
    return entries


def extract_references(path: str | Path) -> list[str]:
    """Every reference in the document's reference section, in order."""

    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".bib":
        return _bib_entries(path.read_text(encoding="utf-8", errors="replace"))
    if suffix == ".docx":
        lines = _docx_paragraphs(path)
    else:
        lines = [(line, False) for line in path.read_text(encoding="utf-8", errors="replace").splitlines()]

    return _references_in(lines, paragraphs=suffix == ".docx")


def references_from_text(text: str) -> list[str]:
    """Every reference in pasted text: a bare list, or a document with a reference section."""

    if re.search(r"(?m)^\s*@\w+\s*\{", text):
        return _bib_entries(text)
    return _references_in([(line, False) for line in text.splitlines()], paragraphs=False)


def _references_in(lines: list[tuple[str, bool]], *, paragraphs: bool) -> list[str]:
    start = next((i + 1 for i, (text, _) in enumerate(lines) if _HEADING_RE.match(text)), 0)
    section: list[str] = []
    for text, is_heading in lines[start:]:
        if start and section and (is_heading or _NEXT_SECTION_RE.match(text)):
            break
        section.append(text)

    numbered = any(_MARKER_RE.match(line) for line in section)
    references: list[str] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            joined = " ".join(" ".join(current).split())
            joined = _MARKER_RE.sub("", joined, count=1).strip()
            references.extend(entry for entry in _split_works(joined) if len(entry) >= 15)
            current.clear()

    for index, line in enumerate(section):
        if not line.strip():
            flush()
        elif numbered and _MARKER_RE.match(line):
            flush()
            current.append(line)
        elif numbered or paragraphs:
            # A wrapped line continues the numbered entry; a .docx paragraph
            # is one entry.
            if paragraphs:
                flush()
            current.append(line)
        else:
            current.append(line)
            if not _continues(line, section[index + 1] if index + 1 < len(section) else ""):
                flush()
    flush()
    return references if start else _drop_prose(references)


_IDENTIFIER_RE = re.compile(r"\b10\.\d{4,9}/[^\s;；]+|arxiv[:./\w\s]*?\d{4}\.\d{4,5}", re.IGNORECASE)


def _split_works(entry: str) -> list[str]:
    """One entry, or the several works it strings together with semicolons.

    Only where each identifier stands beside words of its own: "...; doi:10.1/x;
    arXiv:2301.00001" is one work with two identifiers.
    """

    parts = [part.strip() for part in re.split(r"[;；]", entry)]
    named = [part for part in parts if _IDENTIFIER_RE.search(part)]
    if len(named) < 2 or any(
        len(re.findall(r"[^\W\d_]", re.sub(r"https?://\S*", "", _IDENTIFIER_RE.sub("", part)))) < 8 for part in named
    ):
        return [entry]
    works: list[str] = []
    carried = ""
    for part in parts:
        carried = f"{carried}; {part}" if carried else part
        if _IDENTIFIER_RE.search(part) or part.endswith((")", "）")):
            works.append(carried)
            carried = ""
    return works + ([carried] if carried else [])


def _drop_prose(entries: list[str]) -> list[str]:
    """What to keep of a document with no reference heading.

    A file that is mostly entries is the list itself. Otherwise it is a
    draft, and its paragraphs are not references to look up: only the short
    ones that carry an identifier are.
    """

    dated = [entry for entry in entries if len(entry) < 600 and (_YEAR_RE.search(entry) or _LINK_RE.search(entry))]
    if len(dated) * 2 >= len(entries):
        return entries
    return [entry for entry in dated if len(entry) < 400 and _LINK_RE.search(entry)]


def _continues(line: str, following: str) -> bool:
    """A plain-text line that ends mid-reference, so the next line belongs to it."""

    stripped = line.rstrip()
    if re.search(r"https?://\S+$", stripped):
        return False
    if stripped.endswith(("-", ",", "&", "and")):
        return True
    # A list copied out of a PDF breaks each entry over lines. The rest of an
    # entry starts in lower case or carries no year; the next entry does not.
    following = following.strip()
    return (
        bool(re.search(r"[^\W\d_]$", stripped))
        and bool(following)
        and (following[0].islower() or not _YEAR_RE.search(following))
    )

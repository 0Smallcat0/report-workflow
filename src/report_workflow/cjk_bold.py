"""Give bold Chinese text a font that has a bold cut.

標楷體 and 新細明體 ship one weight. Word, PowerPoint and LibreOffice fake the
bold by outlining the glyph, the strokes close up at text size, and the words
smear. This names a face with a drawn bold weight for text that is bold.
Words, sizes, the bold flag and every font that has a bold weight stay as they
were; Latin letters change only where they are set in 標楷體 too. It reads the file with zipfile and lxml, so it also runs on its own.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

from lxml import etree

REAL_BOLD_FONT = "Microsoft JhengHei"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_ONE_WEIGHT = re.compile(
    r"標楷體|dfkai|biaukai|kaiti|楷体|simkai|細明體|mingliu|simsun|宋体|fangsong|仿宋", re.IGNORECASE
)
_CJK = re.compile(r"[\u2e80-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")


_LATIN = re.compile(r"[A-Za-z0-9]")
_THEME = {"eastAsia": "eastAsiaTheme", "ascii": "asciiTheme", "hAnsi": "hAnsiTheme"}


def has_no_bold(font: str | None) -> bool:
    """True for the East Asian fonts that exist in one weight only."""
    return bool(font and _ONE_WEIGHT.search(font))


def _on(node) -> bool | None:
    if node is None:
        return None
    return node.get(W + "val", "1") not in {"0", "false", "off"}


def _set_font(rpr, font: str, slots: list[str]) -> None:
    fonts = rpr.find(W + "rFonts")
    if fonts is None:
        fonts = etree.Element(W + "rFonts")
        # rStyle is the only element the schema puts before rFonts
        rpr.insert(1 if rpr.find(W + "rStyle") is not None else 0, fonts)
    for slot in slots:
        fonts.attrib.pop(W + _THEME[slot], None)
        fonts.set(W + slot, font)


class _Styles:
    """Bold and East Asian font of each style, with inheritance."""

    def __init__(self, root) -> None:
        self.root = root
        self.by_id = {s.get(W + "styleId"): s for s in root.iter(W + "style")}
        self.default = {
            s.get(W + "type"): s.get(W + "styleId")
            for s in root.iter(W + "style") if s.get(W + "default") in {"1", "true"}
        }
        self.doc_rpr = root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")

    @staticmethod
    def own(rpr) -> tuple[bool | None, dict[str, str]]:
        if rpr is None:
            return None, {}
        fonts = rpr.find(W + "rFonts")
        named = {}
        if fonts is not None:
            for slot, theme in _THEME.items():
                font = "theme" if fonts.get(W + theme) else fonts.get(W + slot)
                if font:
                    named[slot] = font
        return _on(rpr.find(W + "b")), named

    def resolve(self, style_id: str | None) -> tuple[bool | None, dict[str, str]]:
        bold, font = None, {}
        seen = set()
        while style_id in self.by_id and style_id not in seen:
            seen.add(style_id)
            style = self.by_id[style_id]
            b, f = self.own(style.find(W + "rPr"))
            bold = b if bold is None else bold
            font = {**f, **font}
            based = style.find(W + "basedOn")
            style_id = based.get(W + "val") if based is not None else None
        return bold, font


def _word(parts: dict[str, bytes], bold_font: str) -> tuple[dict[str, bytes], list[str]]:
    styles = _Styles(etree.fromstring(parts["word/styles.xml"]))
    doc_bold, doc_font = styles.own(styles.doc_rpr)
    # Resolve everything against the file as it came, before any style changes.
    before = {sid: styles.resolve(sid) for sid in styles.by_id}
    changed: list[str] = []
    out: dict[str, bytes] = {}

    names = [n for n in parts if re.fullmatch(
        r"word/(?:document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml", n)]
    for name in names:
        root = etree.fromstring(parts[name])
        hit = False
        for run in root.iter(W + "r"):
            text = "".join(t.text or "" for t in run.iter(W + "t"))
            if not _CJK.search(text) and not _LATIN.search(text):
                continue
            rpr = run.find(W + "rPr")
            bold, font = styles.own(rpr)
            node = rpr.find(W + "rStyle") if rpr is not None else None
            cb, cf = before.get(node.get(W + "val"), (None, {})) if node is not None else (None, {})
            para = next(run.iterancestors(W + "p"), None)
            node = para.find(f"{W}pPr/{W}pStyle") if para is not None else None
            sid = node.get(W + "val") if node is not None else styles.default.get("paragraph")
            pb, pf = before.get(sid, (None, {}))
            table = next(run.iterancestors(W + "tbl"), None)
            tb = None
            if table is not None:
                node = table.find(f"{W}tblPr/{W}tblStyle")
                row = next(run.iterancestors(W + "tr"), None)
                style = styles.by_id.get(node.get(W + "val")) if node is not None else None
                if style is not None and row is not None and table.find(W + "tr") is row:
                    for cond in style.findall(W + "tblStylePr"):
                        if cond.get(W + "type") == "firstRow":
                            tb = _on(cond.find(f"{W}rPr/{W}b"))
            is_bold = next((b for b in (bold, cb, pb, tb, doc_bold) if b is not None), False)
            face = {**doc_font, **pf, **cf, **font}
            used = (["eastAsia"] if _CJK.search(text) else []) + (["ascii", "hAnsi"] if _LATIN.search(text) else [])
            slots = [s for s in used if has_no_bold(face.get(s))]
            if is_bold and slots:
                if rpr is None:
                    rpr = etree.Element(W + "rPr")
                    run.insert(0, rpr)
                _set_font(rpr, bold_font, slots)
                changed.append(text)
                hit = True
        if hit:
            out[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return out, changed


def _slides(parts: dict[str, bytes], bold_font: str) -> tuple[dict[str, bytes], list[str]]:
    """Runs that are bold and name a one-weight font themselves.

    Bold or a font inherited from the layout is not followed; the PDF check
    still sees it, because it reads the drawn page.
    """
    changed: list[str] = []
    out: dict[str, bytes] = {}
    for name, data in parts.items():
        if not re.fullmatch(r"ppt/slides/slide\d+\.xml", name):
            continue
        root = etree.fromstring(data)
        hit = False
        for run in root.iter(A + "r"):
            text = run.findtext(A + "t") or ""
            rpr = run.find(A + "rPr")
            if rpr is None or rpr.get("b") not in {"1", "true"} or not (_CJK.search(text) or _LATIN.search(text)):
                continue
            ea, latin = rpr.find(A + "ea"), rpr.find(A + "latin")
            used = ([ea if ea is not None else latin] if _CJK.search(text) else []) + (
                [latin] if _LATIN.search(text) else [])
            if not any(n is not None and has_no_bold(n.get("typeface")) for n in used):
                continue
            named = [n for n in (ea, latin) if n is not None and has_no_bold(n.get("typeface"))]
            for node in named:
                node.set("typeface", bold_font)
                for key in ("panose", "pitchFamily", "charset"):
                    node.attrib.pop(key, None)
            changed.append(text)
            hit = True
        if hit:
            out[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return out, changed


def smeared_bold(path: str | Path, bold_font: str = REAL_BOLD_FONT) -> list[str]:
    """Text of the bold runs set in a font without a bold weight. Reads only."""
    return _run(path, bold_font)[2]


def use_real_bold(path: str | Path, out: str | Path | None = None,
                  bold_font: str = REAL_BOLD_FONT) -> list[str]:
    """Rewrite `path` (or a copy at `out`) and return the text that changed."""
    infos, new, changed = _run(path, bold_font)
    target = Path(out or path)
    if not changed and target == Path(path):
        return changed
    tmp = Path(str(target) + ".bold.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
        for info, data in infos:
            archive.writestr(info, new.get(info.filename, data))
    tmp.replace(target)
    return changed


def _run(path, bold_font):
    with zipfile.ZipFile(path) as archive:
        infos = [(info, archive.read(info.filename)) for info in archive.infolist()]
    parts = {info.filename: data for info, data in infos}
    if "word/document.xml" in parts and "word/styles.xml" in parts:
        new, changed = _word(parts, bold_font)
    else:
        new, changed = _slides(parts, bold_font)
    return infos, new, changed

"""check-references inside a browser tab.

The page runs the package's own ``reference_list`` and ``reference_match``
under Pyodide. Those modules ask for a web answer in the middle of a check,
and a browser only hands answers over later, so a check is run until it needs
an answer it does not have, stops, and is run again once the page has fetched
it. The comparison is deterministic, so running it twice changes nothing.

Two answers reach a browser by another road than the command's:

* arXiv's API does not let a web page read it. DataCite registers a DOI for
  every arXiv paper and does, so the same record is read there.
* A page of any other site cannot be read at all, so a reference that only
  links a web page is left to the reader, with its link.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import pdf_list
import reference_list as rl
import reference_match as rm

_DATACITE = "https://api.datacite.org/dois/10.48550/arXiv."
_ATOM = "http://www.w3.org/2005/Atom"
_REGISTRIES = ("doi.org", "api.crossref.org", "api.openalex.org")

_answers: dict[str, tuple[int, str]] = {}
_references: list[str] = []


class _Needs(BaseException):
    """The check cannot go on before this address has been asked."""

    def __init__(self, url: str, accept: str = "") -> None:
        super().__init__(url)
        self.url, self.accept = url, accept


def _ask(url: str, accept: str = "") -> tuple[int, str]:
    if url not in _answers:
        raise _Needs(url, accept)
    return _answers[url]


def _doi_answer(url: str) -> tuple[int, str]:
    status, body = _ask(url, "application/vnd.citationstyles.csl+json")
    if status:
        return status, body
    # Some agencies' metadata cannot be read by a web page. Whether the DOI
    # is registered at all can be, from doi.org itself.
    status, _ = _ask(url.replace("https://doi.org/", "https://doi.org/api/handles/", 1))
    return status, ""


def _arxiv_answer(url: str) -> tuple[int, str]:
    """DataCite's record of an arXiv paper, in the shape of arXiv's own answer."""

    arxiv_id = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["id_list"][0]
    status, body = _ask(_DATACITE + arxiv_id)
    feed = ET.Element(f"{{{_ATOM}}}feed")
    if status == 404:
        if _is_recent(arxiv_id):
            return 503, ""
        return 200, ET.tostring(feed, encoding="unicode")
    if status != 200:
        return status, ""
    data = json.loads(body)["data"]["attributes"]
    entry = ET.SubElement(feed, f"{{{_ATOM}}}entry")

    def add(parent: ET.Element, tag: str, text: str) -> None:
        ET.SubElement(parent, f"{{{_ATOM}}}{tag}").text = text

    add(entry, "id", f"http://arxiv.org/abs/{arxiv_id}")
    add(entry, "title", (data.get("titles") or [{}])[0].get("title") or "")
    dates = sorted(
        d["date"] for d in data.get("dates") or [] if d.get("dateType") in ("Submitted", "Updated") and d.get("date")
    )
    if dates:
        add(entry, "published", dates[0])
        add(entry, "updated", dates[-1])
    for creator in data.get("creators") or []:
        name = " ".join(part for part in (creator.get("givenName"), creator.get("familyName")) if part)
        author = ET.SubElement(entry, f"{{{_ATOM}}}author")
        add(author, "name", name or " ".join(reversed((creator.get("name") or "").split(", ", 1))))
    return 200, ET.tostring(feed, encoding="unicode")


def _is_recent(arxiv_id: str) -> bool:
    """Posted this month or last: DataCite can lag arXiv by some days, so its 404 proves nothing yet."""

    today = date.today()
    months = (int(arxiv_id[:2]) + 2000) * 12 + int(arxiv_id[2:4])
    return 0 <= today.year * 12 + today.month - months <= 1


def _get(url: str, headers: dict[str, str]) -> tuple[int, str]:
    host = urllib.parse.urlsplit(url).hostname
    if host == "export.arxiv.org":
        status, body = _arxiv_answer(url)
    elif host == "doi.org":
        status, body = _doi_answer(url)
    elif host in _REGISTRIES:
        status, body = _ask(url)
    else:
        raise rm.LookupUnavailable("a web page may not read another site")
    if not status:
        raise rm.LookupUnavailable(f"{host} did not answer")
    return status, body


def load(name: str, data: bytes) -> str:
    """The references of a dropped file, or of pasted text when it has no name."""

    if name:
        path = Path("/tmp") / f"draft{Path(name).suffix.lower()}"
        path.write_bytes(data)
        try:
            found = rl.extract_references(path)
        finally:
            path.unlink()
    else:
        found = rl.references_from_text(data.decode("utf-8"))
    _references[:] = found
    return json.dumps(found, ensure_ascii=False)


def load_pdf(pages: str) -> str:
    """The references of a PDF, from the text pieces pdf.js found on each page."""

    _references[:] = pdf_list.references(json.loads(pages))
    return json.dumps(_references, ensure_ascii=False)


def answer(url: str, status: int, body: str) -> None:
    _answers[url] = (status, body)


def forget() -> None:
    """Drop the answers that never came, so the reference can be asked again."""

    for url in [url for url, (status, _) in _answers.items() if status in (0, 429) or status >= 500]:
        del _answers[url]


def step(index: int) -> str:
    """The verdict on one reference, or the address to ask before there can be one."""

    reference = _references[index]
    try:
        check = rm.check_reference(reference, get=_get)
    except _Needs as need:
        return json.dumps({"need": need.url, "accept": need.accept})
    result = check.to_dict()
    result["placeholder"] = rm.has_placeholder_identifier(reference)
    result["incomplete"] = "search was incomplete" in check.message
    links = [u.rstrip(".,;:)]}") for u in rl_links(reference)]
    result["link"] = links[0] if links else ""
    result["title_guess"] = rm.guess_title(reference)
    return json.dumps({"done": result}, ensure_ascii=False)


def rl_links(reference: str) -> list[str]:
    return re.findall(r"https?://[^\s<>\"'）】」』，。；]+", reference)

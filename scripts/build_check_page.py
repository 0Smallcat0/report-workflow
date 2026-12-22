"""Assemble the reference-checking web page into a directory.

    python scripts/build_check_page.py --out _site

``docs/check/`` holds the page; the checking code is the package's own two
modules, copied beside it at build time so there is one version of it. Serve
the directory with ``python -m http.server -d _site`` and open ``/check/``.
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("reference_list.py", "reference_match.py")


def build(out: Path) -> Path:
    page = out / "check"
    if page.exists():
        shutil.rmtree(page)
    shutil.copytree(ROOT / "docs" / "check", page, ignore=shutil.ignore_patterns("__pycache__"))
    for name in MODULES:
        shutil.copy(ROOT / "src" / "report_workflow" / name, page / name)
    (out / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=check/">'
        '<title>Report Workflow</title><a href="check/">Check references</a>\n',
        encoding="utf-8",
    )
    return page


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "_site")
    print(f"wrote {build(parser.parse_args().out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

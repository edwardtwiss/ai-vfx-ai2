"""Publish a static report to AI2's Reports list (📄).

    python scripts/publish_report.py <source-folder> [--slug name]

The source folder must hold index.html and meta.json ({"title", "summary", "created", "author"}); images and
other files next to them (svg, png, jpg, css, md, json) are copied too. Reports are shown with a no-script
Content-Security-Policy, so put diagrams in as inline SVG or image files, never JavaScript.
Keep the master copy of a report on W: (e.g. W:\\Homelab\\reports\\<slug>) and publish from there.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "data" / "reports"
ALLOWED = {".html", ".svg", ".png", ".jpg", ".jpeg", ".css", ".md", ".json"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--slug")
    a = ap.parse_args()
    src = Path(a.source)
    slug = (a.slug or src.name).lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", slug):
        sys.exit(f"bad slug {slug!r}: use a-z, 0-9 and -")
    if not (src / "index.html").is_file():
        sys.exit(f"{src} has no index.html")
    meta_path = src / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8-sig")) if meta_path.is_file() else {}
    meta.setdefault("title", slug)
    meta.setdefault("created", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    dest = REPORTS / slug
    tmp = REPORTS / f".{slug}.tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    copied = []
    for f in src.iterdir():
        if f.is_file() and f.suffix.lower() in ALLOWED and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", f.name):
            shutil.copy2(f, tmp / f.name)
            copied.append(f.name)
    (tmp / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    print(f"published {slug}: {', '.join(sorted(copied))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    out = root / "runs" / "_inspect"
    out.mkdir(parents=True, exist_ok=True)
    req_path = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "inputs" / "requirements.pdf"
    act_path = Path(sys.argv[2]) if len(sys.argv) > 2 else root / "inputs" / "activities.pdf"
    files = {
        "requirements": req_path,
        "activities": act_path,
    }
    for name, path in files.items():
        document = pymupdf.open(str(path))
        pages = [page.get_text() for page in document]
        text = "\n".join(pages)
        (out / f"{name}.txt").write_text(text, encoding="utf-8")
        print(f"{name}: {document.page_count} pages, {len(text)} chars")
        document.close()


if __name__ == "__main__":
    main()

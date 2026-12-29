import sys
from collections import Counter

import fitz


def out(line):
    sys.stdout.write(str(line).encode("ascii", "replace").decode("ascii") + "\n")


def hexcolor(value):
    if not value:
        return "-"
    return "#" + "".join(f"{int(round(c * 255)):02x}" for c in value[:3])


def dump(path, max_pages):
    doc = fitz.open(path)
    out(f"DOC {path} pages={doc.page_count}")
    for pno in range(min(doc.page_count, max_pages)):
        page = doc[pno]
        r = page.rect
        out(f"\n=== PAGE {pno + 1}  {r.width:.0f}x{r.height:.0f}")
        data = page.get_text("dict")
        for block in data["blocks"]:
            if block.get("type") != 0:
                out(f"[IMAGE block] bbox={block.get('bbox')}")
                continue
            for line in block["lines"]:
                for span in line["spans"]:
                    text = span["text"].strip()
                    if not text:
                        continue
                    x0, y0, x1, y1 = span["bbox"]
                    out(
                        f"{x0:6.1f},{y0:6.1f} {span['size']:4.1f} "
                        f"{span['font'][:22]:22} #{span['color']:06x} :: {text[:80]}"
                    )
        fills = Counter()
        strokes = Counter()
        for drawing in page.get_drawings():
            if drawing.get("fill"):
                fills[hexcolor(drawing["fill"])] += 1
            if drawing.get("color"):
                strokes[(hexcolor(drawing["color"]), round(drawing.get("width") or 0, 2))] += 1
        if fills:
            out(f"FILLS {fills.most_common(6)}")
        if strokes:
            out(f"STROKES {strokes.most_common(6)}")


if __name__ == "__main__":
    dump(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 6)


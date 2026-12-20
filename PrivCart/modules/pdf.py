"""Minimal PDF writer (standard library only) for erasure certificates.

Produces a valid PDF 1.4 file with the built-in Helvetica fonts, simple
text blocks, horizontal rules and automatic page breaks. It avoids adding a
third-party dependency for a single document type.
"""
import textwrap
from datetime import datetime, timezone

PAGE_W, PAGE_H = 595, 842          # A4 in points
MARGIN = 56
_REPLACE = {"–": "-", "—": "-", "‘": "'", "’": "'", "“": '"', "”": '"',
            "→": "->", "₹": "Rs.", "·": "-", "…": "..."}


def _clean(text):
    text = "".join(_REPLACE.get(ch, ch) for ch in str(text))
    text = text.encode("latin-1", "replace").decode("latin-1")
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class Document:
    def __init__(self, title):
        self.title = title
        self.pages = []
        self._ops = []
        self.y = PAGE_H - MARGIN
        self._new_page()

    def _new_page(self):
        if self._ops:
            self.pages.append(self._ops)
        self._ops = []
        self.y = PAGE_H - MARGIN

    def _ensure(self, height):
        if self.y - height < MARGIN:
            self._new_page()

    def text(self, value, size=10, bold=False, indent=0, width=None, gap=4, color=None):
        font = "F2" if bold else "F1"
        max_chars = width or int((PAGE_W - 2 * MARGIN - indent) / (size * 0.5))
        lines = []
        for para in str(value).split("\n"):
            lines += textwrap.wrap(para, max_chars) or [""]
        for line in lines:
            self._ensure(size + gap)
            self.y -= size + gap
            rgb = "%.2f %.2f %.2f rg " % color if color else ""
            self._ops.append(f"BT {rgb}/{font} {size} Tf {MARGIN + indent} {self.y:.1f} Td ({_clean(line)}) Tj ET"
                             + (" 0 0 0 rg" if color else ""))

    def pair(self, label, value, size=10, label_width=150):
        """'Label   value' on one line (value wraps under itself)."""
        max_chars = int((PAGE_W - 2 * MARGIN - label_width) / (size * 0.5))
        lines = textwrap.wrap(str(value), max_chars) or [""]
        for i, line in enumerate(lines):
            self._ensure(size + 4)
            self.y -= size + 4
            if i == 0:
                self._ops.append(f"BT /F2 {size} Tf {MARGIN} {self.y:.1f} Td ({_clean(label)}) Tj ET")
            self._ops.append(f"BT /F1 {size} Tf {MARGIN + label_width} {self.y:.1f} Td ({_clean(line)}) Tj ET")

    def rule(self, gap=8):
        self._ensure(gap * 2)
        self.y -= gap
        self._ops.append(f"0.75 w 0.8 0.8 0.8 RG {MARGIN} {self.y:.1f} m {PAGE_W - MARGIN} {self.y:.1f} l S 0 0 0 RG")
        self.y -= gap

    def space(self, points=8):
        self.y -= points

    def render(self):
        pages = self.pages + ([self._ops] if self._ops else [])
        objects = []

        def add(body):
            objects.append(body)
            return len(objects)

        catalog = add(None)
        pages_obj = add(None)
        f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        kids = []
        total = len(pages)
        for n, ops in enumerate(pages, 1):
            footer = (f"BT /F1 8 Tf {MARGIN} 30 Td ({_clean(self.title)} - page {n} of {total}) Tj ET")
            stream = "\n".join(ops + [footer]).encode("latin-1")
            content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
            kids.append(add(f"<< /Type /Page /Parent {pages_obj} 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                            f"/Resources << /Font << /F1 {f1} 0 R /F2 {f2} 0 R >> >> /Contents {content} 0 R >>"
                            .encode()))
        objects[catalog - 1] = f"<< /Type /Catalog /Pages {pages_obj} 0 R >>".encode()
        objects[pages_obj - 1] = (f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {total} >>"
                                  .encode())
        stamp = datetime.now(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")
        info = add(f"<< /Title ({_clean(self.title)}) /Producer (PrivCart) /CreationDate ({stamp}) >>".encode())
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for i, body in enumerate(objects, 1):
            offsets.append(len(out))
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
        out += (f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\n"
                f"startxref\n{xref}\n%%EOF\n").encode()
        return bytes(out)

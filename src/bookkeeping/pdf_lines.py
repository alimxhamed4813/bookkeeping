from __future__ import annotations

from pathlib import Path

import pdfplumber

from .models import Line, Word

def read_lines(path: Path) -> tuple[list[Line], bool]:
    """Return every line of the PDF's text layer in reading order, and whether a page had none.

    A page with no text layer is a scan; the caller sends the whole document to OCR instead.
    """
    lines: list[Line] = []
    scanned = False
    with pdfplumber.open(path) as pdf:
        for page_number, page in enumerate(pdf.pages, start=1):
            words = _text_layer_words(page)
            if not words:
                scanned = True
                continue
            lines.extend(_group_into_lines(words, page_number))
    return lines, scanned


def _text_layer_words(page) -> list[Word]:
    return [
        Word(text=w["text"], x0=w["x0"], x1=w["x1"], top=w["top"])
        for w in page.extract_words(keep_blank_chars=False, use_text_flow=False)
    ]


def _group_into_lines(words: list[Word], page_number: int, tolerance: float = 3.0) -> list[Line]:
    """Cluster words whose tops are within `tolerance` points into one line."""
    lines: list[list[Word]] = []
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        if lines and abs(lines[-1][0].top - word.top) <= tolerance:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [Line(words=sorted(ws, key=lambda w: w.x0), page=page_number) for ws in lines]

"""
Renders one PDF page to PNG for the preview pane, with the search words highlighted.
No GUI code here. The PDF is only read: highlights are added to an in-memory copy
of the page and never saved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pymupdf

from simplepdfsearch import query

# Keep previews light: never render wider than this, whatever the pane size.
MAX_RENDER_WIDTH = 2000


@dataclass
class RenderedPage:
    png: bytes
    page_index: int      # 0-based, clamped to the document
    page_count: int
    highlights: int      # number of highlighted matches on this page


def search_terms(text: str) -> list[str]:
    """The words/phrases to highlight for a query (excluded -words are left out)."""
    try:
        tree = query.parse(text=text)
    except query.QueryError:
        return []
    return [term.text for term in query.positive_terms(node=tree)]


def _term_rects(page: pymupdf.Page, term: str, words: list) -> list:
    if " " in term:
        # Phrase: let PyMuPDF find it (wildcards can't be used inside phrases here).
        return page.search_for(term.replace("*", ""), quads=True)
    pattern = re.compile(query.term_regex(text=term, whole_words=False), re.IGNORECASE)
    rects = []
    for x0, y0, x1, y1, word, *_rest in words:
        bare = word.strip(".,;:!?()[]{}\"'")
        if bare and pattern.fullmatch(bare):
            rects.append(pymupdf.Rect(x0, y0, x1, y1).quad)
    return rects


def render_page(path: str, page_index: int, width: int, terms: list[str]) -> RenderedPage:
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError("password protected")
        page_count = doc.page_count
        if page_count == 0:
            raise ValueError("the PDF has no pages")
        page_index = max(0, min(page_index, page_count - 1))
        page = doc[page_index]

        highlights = 0
        words = page.get_text("words")
        for term in terms:
            quads = _term_rects(page=page, term=term, words=words)
            if quads:
                annot = page.add_highlight_annot(quads)
                annot.set_colors(stroke=(1.0, 0.85, 0.0))
                annot.update(opacity=0.45)
                highlights += len(quads)

        target_width = max(100, min(width, MAX_RENDER_WIDTH))
        zoom = target_width / max(page.rect.width, 1)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, annots=True)
        return RenderedPage(png=pix.tobytes(output="png"), page_index=page_index,
                            page_count=page_count, highlights=highlights)

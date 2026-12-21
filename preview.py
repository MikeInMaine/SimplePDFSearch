"""
Renders one PDF page to PNG for the preview pane, with the search words highlighted.
No GUI code here. The PDF is only read: highlights are added to an in-memory copy
of the page and never saved.
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

# Keep previews light: never render wider than this, whatever the pane size.
MAX_RENDER_WIDTH = 2000


@dataclass
class RenderedPage:
    png: bytes
    page_index: int      # 0-based, clamped to the document
    page_count: int
    highlights: int      # number of highlighted matches on this page


def search_terms(query: str, phrase: bool) -> list[str]:
    words = " ".join(query.split())
    if not words:
        return []
    return [words] if phrase else words.split(" ")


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
        for term in terms:
            quads = page.search_for(term, quads=True)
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

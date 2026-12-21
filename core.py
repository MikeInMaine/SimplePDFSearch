"""
SimplePDFSearch OCR core: find image-only PDFs, OCR them, and add an invisible
(searchable / screen-reader-readable) text layer plus metadata.

No GUI code lives here, so it can be tested from the command line.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass, field, replace
from typing import Callable, Iterator, Optional

import pymupdf

APP_NAME = "SimplePDFSearch"
APP_VERSION = "1.0.0"

# Rendering resolution for OCR. 300 dpi is the usual sweet spot for
# accuracy vs. speed on scanned documents.
OCR_DPI = 300

# Largest rendered page edge, in pixels, to keep memory sane on huge pages.
MAX_RENDER_EDGE = 6000

# Where the app keeps its own small files (settings, caches, logs).
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP_NAME)
NO_TEXT_CACHE_PATH = os.path.join(DATA_DIR, "no_text_cache.json")

# Metadata key that holds the full recognized text.
OCR_TEXT_KEY = "OCRText"
OCR_MARKER_KEY = "OCRProducer"


@dataclass
class Options:
    folder: str = ""                     # root folder of the file being processed (set per file)
    include_subfolders: bool = True
    replace_originals: bool = False      # False -> write copies into an "OCR" subfolder
    keep_backup: bool = True             # only used when replace_originals is True
    include_mixed: bool = False          # also OCR image pages in PDFs that already have some text
    text_in_metadata: bool = False       # also copy the full OCR text into an "OCRText" info entry
    reocr: bool = False                  # redo scanned pages that already have an (old) OCR text layer
    output_subfolder_name: str = "OCR"


@dataclass
class FileResult:
    path: str
    status: str                 # "done", "skipped", "error"
    message: str = ""
    pages_ocrd: int = 0
    output_path: Optional[str] = None


@dataclass
class RunSummary:
    results: list[FileResult] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for r in self.results if r.status == status)


# --------------------------------------------------------------------------- #
# OCR engine (loaded lazily, it takes a couple of seconds)
# --------------------------------------------------------------------------- #

_engine = None
_engine_lock = threading.Lock()


def get_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR
            _engine = RapidOCR()
        return _engine


# --------------------------------------------------------------------------- #
# Discovery / classification
# --------------------------------------------------------------------------- #

def find_pdfs(folder: str, include_subfolders: bool, skip_dir_name: str) -> Iterator[str]:
    if include_subfolders:
        for root, dirs, files in os.walk(folder):
            # never descend into our own output folder
            dirs[:] = [d for d in dirs if d.lower() != skip_dir_name.lower()]
            for name in sorted(files):
                if name.lower().endswith(".pdf"):
                    yield os.path.join(root, name)
    else:
        for name in sorted(os.listdir(folder)):
            full = os.path.join(folder, name)
            if os.path.isfile(full) and name.lower().endswith(".pdf"):
                yield full


def find_pdfs_in_folders(folders: list[str],
                         include_subfolders: bool,
                         skip_dir_name: str) -> Iterator[tuple[str, str]]:
    """
    Yields (root_folder, pdf_path) across several folders. A file reachable from
    more than one selected folder (e.g. a folder inside another) is listed once.
    """
    seen: set[str] = set()
    for root in folders:
        if not os.path.isdir(root):
            continue
        for path in find_pdfs(folder=root, include_subfolders=include_subfolders,
                              skip_dir_name=skip_dir_name):
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                seen.add(key)
                yield root, path


def display_name(root: str, path: str) -> str:
    """Name shown in the log / results: the selected folder's name plus the path inside it."""
    return os.path.join(os.path.basename(os.path.normpath(root)) or root,
                        os.path.relpath(path, root))


def page_has_text(page: pymupdf.Page) -> bool:
    return bool(page.get_text("text").strip())


def page_has_images(page: pymupdf.Page) -> bool:
    if page.get_images(full=True):
        return True
    # Some scanners wrap the image in a form XObject or use inline images;
    # fall back to checking for image blocks on the page.
    blocks = page.get_text("dict").get("blocks", [])
    return any(block.get("type") == 1 for block in blocks)


# A page counts as "scanned" when images cover at least this share of it.
SCANNED_IMAGE_COVERAGE = 0.5
# On a scanned page, this much visible text or less is treated as a stamp
# (page number, date) rather than real typed content.
MAX_STAMP_CHARACTERS = 40


def is_invisible_span(span: dict) -> bool:
    return span.get("type") == 3 or span.get("opacity", 1.0) == 0


def page_is_scanned(page: pymupdf.Page) -> bool:
    page_area = abs(page.rect)
    if page_area <= 0:
        return False
    covered = 0.0
    for info in page.get_image_info():
        covered += abs(pymupdf.Rect(info["bbox"]) & page.rect)
    return covered / page_area >= SCANNED_IMAGE_COVERAGE


def page_qualifies_for_reocr(page: pymupdf.Page) -> bool:
    """
    A scanned page that already has text, where that text is an old OCR layer
    (invisible) or just a small visible stamp. Pages with real typed text are
    never touched.
    """
    if not page_is_scanned(page=page):
        return False
    visible_chars = 0
    has_invisible = False
    for span in page.get_texttrace():
        if is_invisible_span(span=span):
            has_invisible = True
        else:
            visible_chars += sum(1 for ch in span.get("chars", ()) if chr(ch[0]).strip())
    return has_invisible or visible_chars <= MAX_STAMP_CHARACTERS


def ocrd_by_this_app(doc: pymupdf.Document) -> bool:
    info_ref = doc.xref_get_key(-1, "Info")
    if info_ref[0] != "xref":
        return False
    info_xref = int(info_ref[1].split()[0])
    value = doc.xref_get_key(info_xref, OCR_MARKER_KEY)
    # "SimpleOCR" was this tool's earlier name.
    return value[0] == "string" and value[1].startswith((APP_NAME, "SimpleOCR"))


@dataclass
class OcrPlan:
    pages: list[int]            # pages to OCR, in order
    redo_pages: set[int]        # subset whose old invisible text must be removed first
    reason: str = ""            # why nothing is planned, when pages is empty


def plan_ocr(doc: pymupdf.Document, options: Options) -> OcrPlan:
    # Every scanned page in a file this app has saved was already tried once. Pages
    # still without text there had nothing readable (blank pages, photos), so
    # trying them again would only repeat the same work.
    if ocrd_by_this_app(doc=doc):
        return OcrPlan(pages=[], redo_pages=set(), reason=f"already OCR'd by {APP_NAME}")

    text_pages = []
    image_only_pages = []
    for page in doc:
        if page_has_text(page=page):
            text_pages.append(page.number)
        elif page_has_images(page=page):
            image_only_pages.append(page.number)

    redo_pages: list[int] = []
    if options.reocr and text_pages:
        redo_pages = [n for n in text_pages if page_qualifies_for_reocr(page=doc[n])]

    if redo_pages:
        # Re-OCR implies handling the file's image-only pages too.
        pages = sorted(set(image_only_pages) | set(redo_pages))
        return OcrPlan(pages=pages, redo_pages=set(redo_pages))

    if not image_only_pages:
        if text_pages:
            return OcrPlan(pages=[], redo_pages=set(), reason="already has text")
        return OcrPlan(pages=[], redo_pages=set(), reason="no text and no images (blank?)")

    if text_pages and not options.include_mixed:
        return OcrPlan(pages=[], redo_pages=set(),
                       reason="has some text already (mixed file; turn on the mixed-file option to OCR its scanned pages)")

    return OcrPlan(pages=image_only_pages, redo_pages=set())


def remove_invisible_text(page: pymupdf.Page) -> None:
    """Deletes an old OCR layer (invisible text) while keeping the image and any visible text."""
    if hasattr(pymupdf, "PDF_REDACT_TEXT_REMOVE_INVISIBLE"):
        # Cover the whole page in every coordinate convention (rotated pages differ).
        whole_page = pymupdf.Rect(page.rect) | (page.rect * page.derotation_matrix) | page.mediabox
        whole_page = whole_page + (-1000, -1000, 1000, 1000)   # also catch text hanging off the edges
        page.add_redact_annot(quad=whole_page, fill=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE_INVISIBLE)
        return
    # Older PyMuPDF: redact just the areas of the invisible spans.
    rects = [pymupdf.Rect(span["bbox"]) for span in page.get_texttrace() if is_invisible_span(span=span)]
    if not rects:
        return
    for rect in rects:
        page.add_redact_annot(quad=rect, fill=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=getattr(pymupdf, "PDF_REDACT_LINE_ART_NONE", 0))


# --------------------------------------------------------------------------- #
# OCR + text layer
# --------------------------------------------------------------------------- #

def render_page(page: pymupdf.Page) -> tuple[bytes, float]:
    """Render the page (rotation applied) to PNG. Returns (png_bytes, zoom)."""
    zoom = OCR_DPI / 72.0
    longest = max(page.rect.width, page.rect.height) * zoom
    if longest > MAX_RENDER_EDGE:
        zoom = zoom * (MAX_RENDER_EDGE / longest)
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom),
        colorspace=pymupdf.csRGB,
        alpha=False,
    )
    return pix.tobytes(output="png"), zoom


def ocr_page(page: pymupdf.Page) -> list[tuple[list[tuple[float, float]], str]]:
    """Returns a list of (quad_points_in_rendered_page_points, text) in reading order."""
    png, zoom = render_page(page=page)
    result, _elapsed = get_engine()(png)
    lines = []
    for item in result or []:
        box, text = item[0], str(item[1]).strip()
        if not text:
            continue
        points = [(float(x) / zoom, float(y) / zoom) for x, y in box]
        lines.append((points, text))

    # Sort top-to-bottom, then left-to-right, grouping lines whose tops are close.
    def sort_key(line):
        pts = line[0]
        top = min(p[1] for p in pts)
        left = min(p[0] for p in pts)
        return (round(top / 8.0), left)

    lines.sort(key=sort_key)
    return lines


def add_invisible_text(page: pymupdf.Page,
                       lines: list[tuple[list[tuple[float, float]], str]]) -> None:
    """
    Writes each OCR line as invisible text (PDF render mode 3) positioned over the
    matching spot in the image, so selecting / searching highlights the right area
    and screen readers can read it.
    """
    font = pymupdf.Font(fontname="helv")
    # Coordinates from OCR are in the *displayed* (rotated) page space.
    to_unrotated = page.derotation_matrix
    rotation = page.rotation

    for points, text in lines:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        left, right = min(xs), max(xs)
        top, bottom = min(ys), max(ys)
        box_width = max(right - left, 1.0)
        box_height = max(bottom - top, 1.0)

        # Helvetica only covers Latin-1; replace anything else so nothing fails.
        safe_text = text.encode(encoding="latin-1", errors="replace").decode(encoding="latin-1")

        fontsize = box_height * 0.85
        natural_width = font.text_length(safe_text, fontsize=fontsize)
        if natural_width <= 0:
            continue
        horizontal_scale = box_width / natural_width

        # Baseline point in displayed space, then mapped to the page's own space.
        baseline_displayed = pymupdf.Point(left, bottom - box_height * 0.18)
        baseline = baseline_displayed * to_unrotated

        # Stretch horizontally (in displayed space) so the text spans the box.
        # On 90/270-degree pages the displayed horizontal is the page's vertical.
        if rotation in (90, 270):
            stretch = pymupdf.Matrix(1.0, horizontal_scale)
        else:
            stretch = pymupdf.Matrix(horizontal_scale, 1.0)

        page.insert_text(
            baseline,
            safe_text,
            fontsize=fontsize,
            fontname="helv",
            render_mode=3,          # invisible
            rotate=rotation,
            morph=(baseline, stretch),
        )


def write_metadata(doc: pymupdf.Document, full_text: str, file_path: str,
                   include_text: bool) -> None:
    meta = dict(doc.metadata or {})
    if not (meta.get("title") or "").strip():
        meta["title"] = os.path.splitext(os.path.basename(file_path))[0]
    meta["producer"] = (meta.get("producer") or "").strip() or f"{APP_NAME} {APP_VERSION}"
    doc.set_metadata(meta)

    # Custom Info-dictionary entries: a marker, plus (optionally) the recognized text.
    info_ref = doc.xref_get_key(-1, "Info")
    if info_ref[0] == "xref":
        info_xref = int(info_ref[1].split()[0])
        doc.xref_set_key(info_xref, OCR_MARKER_KEY, pymupdf.get_pdf_str(f"{APP_NAME} {APP_VERSION}"))
        if include_text:
            doc.xref_set_key(info_xref, OCR_TEXT_KEY, pymupdf.get_pdf_str(full_text))

    # Document language helps screen readers pick the right voice.
    catalog = doc.pdf_catalog()
    if doc.xref_get_key(catalog, "Lang")[0] == "null":
        doc.xref_set_key(catalog, "Lang", pymupdf.get_pdf_str("en-US"))


def output_path_for(file_path: str, options: Options) -> str:
    if options.replace_originals:
        return file_path
    relative = os.path.relpath(file_path, options.folder)
    return os.path.join(options.folder, options.output_subfolder_name, relative)


def existing_ocr_copy(file_path: str, options: Options) -> Optional[str]:
    """In OCR-subfolder mode, an OCR copy at least as new as the original means the work is done."""
    if options.replace_originals:
        return None
    copy_path = output_path_for(file_path=file_path, options=options)
    try:
        if os.path.isfile(copy_path) and os.path.getmtime(copy_path) >= os.path.getmtime(file_path):
            return copy_path
    except OSError:
        pass
    return None


# Files whose scans held no readable text at all are never saved (there is nothing
# to add), so remember them by size + modified time to avoid re-OCR'ing every run.
_no_text_cache: Optional[dict] = None


def _file_signature(path: str) -> list:
    info = os.stat(path)
    return [info.st_size, int(info.st_mtime)]


def _load_no_text_cache() -> dict:
    global _no_text_cache
    if _no_text_cache is None:
        try:
            with open(NO_TEXT_CACHE_PATH, mode="r", encoding="utf-8") as handle:
                data = json.load(handle)
            _no_text_cache = data if isinstance(data, dict) else {}
        except Exception:
            _no_text_cache = {}
    return _no_text_cache


def known_no_text(path: str) -> bool:
    try:
        key = os.path.normcase(os.path.abspath(path))
        return _load_no_text_cache().get(key) == _file_signature(path=path)
    except OSError:
        return False


def remember_no_text(path: str) -> None:
    try:
        cache = _load_no_text_cache()
        cache[os.path.normcase(os.path.abspath(path))] = _file_signature(path=path)
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(NO_TEXT_CACHE_PATH, mode="w", encoding="utf-8") as handle:
            json.dump(cache, handle)
    except Exception:
        pass  # a cache miss only costs time, never correctness


def process_file(file_path: str,
                 options: Options,
                 cancel_event: threading.Event,
                 on_page: Callable[[int, int], None] = lambda done, total: None) -> FileResult:
    copy_path = existing_ocr_copy(file_path=file_path, options=options)
    if copy_path:
        return FileResult(path=file_path, status="skipped",
                          message=f"already OCR'd (copy in the {options.output_subfolder_name} folder)",
                          output_path=copy_path)
    if known_no_text(path=file_path):
        return FileResult(path=file_path, status="skipped",
                          message="no readable text found in the images (checked on an earlier run)")

    try:
        doc = pymupdf.open(file_path)
    except Exception as exc:  # corrupt / not really a PDF
        return FileResult(path=file_path, status="error", message=f"could not open: {exc}")

    try:
        if doc.needs_pass:
            return FileResult(path=file_path, status="skipped", message="password protected")
        if doc.is_encrypted:
            return FileResult(path=file_path, status="skipped", message="encrypted")

        plan = plan_ocr(doc=doc, options=options)
        pages = plan.pages
        if not pages:
            return FileResult(path=file_path, status="skipped", message=plan.reason)

        texts = []
        for index, page_number in enumerate(pages):
            if cancel_event.is_set():
                return FileResult(path=file_path, status="skipped", message="cancelled")
            page = doc[page_number]
            # Rendering shows only visible content, so OCR first, then drop any old layer.
            lines = ocr_page(page=page)
            if page_number in plan.redo_pages:
                remove_invisible_text(page=page)
                page = doc[page_number]   # reload after redaction
            if lines:
                add_invisible_text(page=page, lines=lines)
                texts.append("\n".join(text for _pts, text in lines))
            on_page(index + 1, len(pages))

        full_text = "\n\n".join(texts).strip()
        if not full_text:
            doc.close()
            remember_no_text(path=file_path)
            return FileResult(path=file_path, status="skipped",
                              message="no readable text found in the images")

        write_metadata(doc=doc, full_text=full_text, file_path=file_path,
                       include_text=options.text_in_metadata)

        destination = output_path_for(file_path=file_path, options=options)
        os.makedirs(os.path.dirname(destination), exist_ok=True)

        # Always save to a temp file first so a crash never leaves a half-written PDF.
        # Back up the original before anything is written. Re-OCR removes existing
        # text, so it always gets a backup, whatever the "keep a .bak" setting says.
        backup_note = ""
        if options.replace_originals and (options.keep_backup or plan.redo_pages):
            backup = file_path + ".bak"
            if not os.path.exists(backup):   # never overwrite an older, truer original
                shutil.copy2(src=file_path, dst=backup)
            backup_note = ", original saved as .bak"

        # Save to a temp file first so a crash never leaves a half-written PDF.
        fd, temp_path = tempfile.mkstemp(suffix=".pdf", dir=os.path.dirname(destination))
        os.close(fd)
        try:
            doc.save(temp_path, garbage=3, deflate=True)
            doc.close()
            os.replace(src=temp_path, dst=destination)
        except Exception:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise

        redone = len(plan.redo_pages)
        detail = f", {redone} of them re-OCR'd" if redone else ""
        return FileResult(path=file_path, status="done", pages_ocrd=len(pages),
                          message=f"{len(pages)} page(s){detail}, {len(full_text):,} characters{backup_note}",
                          output_path=destination)
    except Exception as exc:
        return FileResult(path=file_path, status="error", message=str(exc))
    finally:
        if not doc.is_closed:
            doc.close()


def run(folders: list[str],
        options: Options,
        cancel_event: threading.Event,
        on_log: Callable[[str], None] = print,
        on_progress: Callable[[int, int, str], None] = lambda i, n, name: None) -> RunSummary:
    """OCR every PDF that needs it in the given folders. options.folder is set per file."""
    summary = RunSummary()
    files = list(find_pdfs_in_folders(folders=folders,
                                      include_subfolders=options.include_subfolders,
                                      skip_dir_name=options.output_subfolder_name))
    on_log(f"Found {len(files)} PDF file(s) in {len(folders)} folder(s).")
    if not files:
        return summary

    on_log("Loading OCR engine...")
    get_engine()

    for index, (root, path) in enumerate(files):
        if cancel_event.is_set():
            on_log("Cancelled.")
            break
        name = display_name(root=root, path=path)
        on_progress(index, len(files), name)

        def page_cb(done, total, _name=name):
            on_progress(index, len(files), f"{_name}  (page {done} of {total})")

        result = process_file(file_path=path, options=replace(options, folder=root),
                              cancel_event=cancel_event, on_page=page_cb)
        summary.results.append(result)
        label = {"done": "OCR'd ", "skipped": "Skipped", "error": "ERROR  "}[result.status]
        on_log(f"{label}  {name}  -  {result.message}")

    on_progress(len(files), len(files), "")
    on_log(f"Finished: {summary.count('done')} OCR'd, {summary.count('skipped')} skipped, "
           f"{summary.count('error')} error(s).")
    return summary

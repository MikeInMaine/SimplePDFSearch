"""
Searching PDFs for words, OCR'ing scanned files on the way when needed.
No GUI code here.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace
from typing import Callable, Optional

import pymupdf

from simplepdfsearch import core

MODE_ALL = "All of the words"
MODE_ANY = "Any of the words"
MODE_PHRASE = "Exact phrase"
MODES = (MODE_ALL, MODE_ANY, MODE_PHRASE)

SNIPPET_RADIUS = 70


@dataclass
class SearchOptions:
    query: str
    mode: str = MODE_ALL
    whole_words: bool = True
    match_case: bool = False
    ocr_missing: bool = True     # OCR scanned PDFs that have no text layer


@dataclass
class Hit:
    original_path: str           # the file the user has
    display_name: str            # selected folder's name + path inside it
    searched_path: str           # the file actually read (may be the OCR copy)
    page_number: int             # 1-based
    snippet: str
    match_count: int


def build_patterns(search: SearchOptions) -> list[re.Pattern]:
    flags = 0 if search.match_case else re.IGNORECASE
    query = " ".join(search.query.split())
    if not query:
        return []
    terms = [query] if search.mode == MODE_PHRASE else query.split(" ")
    patterns = []
    for term in terms:
        # A phrase matches across any run of whitespace / line breaks.
        body = r"\s+".join(re.escape(part) for part in term.split(" "))
        if search.whole_words:
            body = rf"(?<!\w){body}(?!\w)"
        patterns.append(re.compile(body, flags))
    return patterns


def match_page(text: str, patterns: list[re.Pattern], mode: str) -> tuple[int, Optional[re.Match]]:
    """Returns (number_of_matches, first_match) or (0, None) when the page doesn't qualify."""
    found = [list(p.finditer(text)) for p in patterns]
    if mode == MODE_ANY:
        if not any(found):
            return 0, None
    elif not all(found):  # ALL words, or the single phrase pattern
        return 0, None
    all_matches = [m for group in found for m in group]
    first = min(all_matches, key=lambda m: m.start())
    return len(all_matches), first


def make_snippet(text: str, match: re.Match) -> str:
    start = max(0, match.start() - SNIPPET_RADIUS)
    end = min(len(text), match.end() + SNIPPET_RADIUS)
    snippet = " ".join(text[start:end].split())
    if start > 0:
        snippet = "..." + snippet
    if end < len(text):
        snippet = snippet + "..."
    return snippet


def file_to_search(file_path: str,
                   options: core.Options,
                   search: SearchOptions,
                   cancel_event: threading.Event,
                   on_log: Callable[[str], None],
                   on_page: Callable[[int, int], None]) -> Optional[str]:
    """
    Decide which file to read for this PDF, OCR'ing it first if needed and allowed.
    Returns None when the file can't be searched.
    """
    name = core.display_name(root=options.folder, path=file_path)

    copy_path = core.existing_ocr_copy(file_path=file_path, options=options)
    if copy_path:
        return copy_path
    if core.known_no_text(path=file_path):
        return file_path            # scanned, but nothing readable (found on an earlier run)

    try:
        with pymupdf.open(file_path) as doc:
            if doc.needs_pass:
                on_log(f"Skipped  {name}  -  password protected")
                return None
            plan = core.plan_ocr(doc=doc, options=options)
    except Exception as exc:
        on_log(f"ERROR    {name}  -  could not open: {exc}")
        return None

    if not plan.pages:
        return file_path            # already has text (or nothing to OCR)

    if not search.ocr_missing:
        on_log(f"Not searched  {name}  -  scanned, no text layer (OCR is turned off)")
        return file_path            # still search whatever text it has (mixed files)

    redo = f" ({len(plan.redo_pages)} re-OCR)" if plan.redo_pages else ""
    on_log(f"OCR...   {name}  -  {len(plan.pages)} scanned page(s){redo}, adding a text layer")
    result = core.process_file(file_path=file_path, options=options,
                               cancel_event=cancel_event, on_page=on_page)
    if result.status == "done":
        on_log(f"OCR'd    {name}  -  {result.message}")
        return result.output_path
    if result.status == "error":
        on_log(f"ERROR    {name}  -  {result.message}")
    else:
        on_log(f"Skipped  {name}  -  {result.message}")
    return None if result.message == "cancelled" else file_path


def run_search(folders: list[str],
               options: core.Options,
               search: SearchOptions,
               cancel_event: threading.Event,
               on_hit: Callable[[Hit], None],
               on_log: Callable[[str], None] = print,
               on_progress: Callable[[int, int, str], None] = lambda i, n, name: None) -> int:
    """Returns the number of matching pages."""
    patterns = build_patterns(search=search)
    if not patterns:
        on_log("Nothing to search for.")
        return 0

    files = list(core.find_pdfs_in_folders(folders=folders,
                                           include_subfolders=options.include_subfolders,
                                           skip_dir_name=options.output_subfolder_name))
    on_log(f"Searching {len(files)} PDF file(s) in {len(folders)} folder(s) for: "
           f"{search.query!r} ({search.mode.lower()})")

    hit_pages = 0
    hit_files = 0
    for index, (root, path) in enumerate(files):
        if cancel_event.is_set():
            on_log("Cancelled.")
            break
        name = core.display_name(root=root, path=path)
        file_options = replace(options, folder=root)
        on_progress(index, len(files), name)

        def page_cb(done, total, _name=name):
            on_progress(index, len(files), f"{_name}  (OCR page {done} of {total})")

        target = file_to_search(file_path=path, options=file_options, search=search,
                                cancel_event=cancel_event, on_log=on_log, on_page=page_cb)
        if not target:
            continue

        try:
            with pymupdf.open(target) as doc:
                file_had_hit = False
                for page in doc:
                    text = page.get_text("text")
                    count, first = match_page(text=text, patterns=patterns, mode=search.mode)
                    if count:
                        hit_pages += 1
                        file_had_hit = True
                        on_hit(Hit(original_path=path, display_name=name, searched_path=target,
                                   page_number=page.number + 1,
                                   snippet=make_snippet(text=text, match=first),
                                   match_count=count))
                hit_files += int(file_had_hit)
        except Exception as exc:
            on_log(f"ERROR    {name}  -  could not read: {exc}")

    on_progress(len(files), len(files), "")
    on_log(f"Finished: {hit_pages} matching page(s) in {hit_files} file(s).")
    return hit_pages

"""
Copying / moving the files behind search hits to one destination folder.
No GUI code here.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import threading
from dataclasses import dataclass
from typing import Callable, Optional



@dataclass
class TransferItem:
    original_path: str              # the user's file
    ocr_copy_path: Optional[str]    # its searchable copy in an OCR subfolder, if there is one


@dataclass
class TransferResult:
    original_path: str
    new_path: Optional[str]         # None when it failed
    new_ocr_copy_path: Optional[str] = None
    message: str = ""


def unique_destination(folder: str, file_name: str, taken: set[str]) -> str:
    """folder/file_name, or 'name (2).pdf', 'name (3).pdf'... if that name is in use."""
    stem, extension = os.path.splitext(file_name)
    candidate = os.path.join(folder, file_name)
    number = 2
    while os.path.exists(candidate) or os.path.normcase(candidate) in taken:
        candidate = os.path.join(folder, f"{stem} ({number}){extension}")
        number += 1
    taken.add(os.path.normcase(candidate))
    return candidate


def same_file(path_a: str, path_b: str) -> bool:
    return os.path.normcase(os.path.abspath(path_a)) == os.path.normcase(os.path.abspath(path_b))


def transfer(items: list[TransferItem],
             destination: str,
             move: bool,
             cancel_event: threading.Event,
             on_log: Callable[[str], None] = print,
             on_progress: Callable[[int, int, str], None] = lambda i, n, name: None,
             ocr_subfolder_name: str = "OCR") -> list[TransferResult]:
    verb = "Moved" if move else "Copied"
    results: list[TransferResult] = []
    taken: set[str] = set()
    ocr_taken: set[str] = set()
    os.makedirs(destination, exist_ok=True)

    for index, item in enumerate(items):
        if cancel_event.is_set():
            on_log("Cancelled.")
            break
        name = os.path.basename(item.original_path)
        shown = os.path.join(os.path.basename(os.path.dirname(item.original_path)), name)
        on_progress(index, len(items), shown)

        if same_file(os.path.dirname(item.original_path), destination):
            results.append(TransferResult(original_path=item.original_path, new_path=None,
                                          message="already in that folder"))
            on_log(f"Skipped  {shown}  -  already in that folder")
            continue
        if not os.path.isfile(item.original_path):
            results.append(TransferResult(original_path=item.original_path, new_path=None,
                                          message="file no longer exists"))
            on_log(f"ERROR    {shown}  -  file no longer exists")
            continue

        try:
            target = unique_destination(folder=destination, file_name=name, taken=taken)
            if move:
                shutil.move(src=item.original_path, dst=target)
            else:
                shutil.copy2(src=item.original_path, dst=target)

            note = ""
            ocr_target = None
            if item.ocr_copy_path and os.path.isfile(item.ocr_copy_path):
                # Keep the OCR work: put the searchable copy in the destination's OCR
                # subfolder under the same name, where searches of that folder find it.
                ocr_folder = os.path.join(destination, ocr_subfolder_name)
                os.makedirs(ocr_folder, exist_ok=True)
                ocr_target = os.path.join(ocr_folder, os.path.basename(target))
                if os.path.exists(ocr_target):
                    ocr_target = unique_destination(folder=ocr_folder, file_name=os.path.basename(target),
                                                    taken=ocr_taken)
                if move:
                    shutil.move(src=item.ocr_copy_path, dst=ocr_target)
                    try:   # tidy up an OCR folder left empty by the move
                        os.rmdir(os.path.dirname(item.ocr_copy_path))
                    except OSError:
                        pass
                else:
                    shutil.copy2(src=item.ocr_copy_path, dst=ocr_target)
                note = f" (searchable copy in {ocr_subfolder_name}\\)"

            backup = item.original_path + ".bak"
            if move and os.path.isfile(backup):
                shutil.move(src=backup, dst=target + ".bak")
                note += " (.bak moved too)"

            renamed = "" if os.path.basename(target) == name else f" as {os.path.basename(target)}"
            results.append(TransferResult(original_path=item.original_path, new_path=target,
                                          new_ocr_copy_path=ocr_target))
            on_log(f"{verb:<8} {shown}{renamed}{note}")
        except Exception as exc:
            results.append(TransferResult(original_path=item.original_path, new_path=None, message=str(exc)))
            on_log(f"ERROR    {shown}  -  {exc}")

    on_progress(len(items), len(items), "")
    done = sum(1 for r in results if r.new_path)
    on_log(f"Finished: {verb.lower()} {done} of {len(items)} file(s) to {destination}")
    return results


def items_from_hits(hits: list) -> list[TransferItem]:
    """One TransferItem per distinct file, in the order the hits are listed."""
    seen: set[str] = set()
    items = []
    for hit in hits:
        key = os.path.normcase(os.path.abspath(hit.original_path))
        if key in seen:
            continue
        seen.add(key)
        ocr_copy = None
        if not same_file(hit.searched_path, hit.original_path):
            ocr_copy = hit.searched_path
        items.append(TransferItem(original_path=hit.original_path, ocr_copy_path=ocr_copy))
    return items



# --------------------------------------------------------------------------- #
# Deleting (to the Recycle Bin)
# --------------------------------------------------------------------------- #

DRIVE_FIXED = 3


def goes_to_recycle_bin(path: str) -> bool:
    """
    Windows only keeps a Recycle Bin for local fixed drives. Files on network
    shares or removable drives are deleted permanently even when undo is asked for.
    """
    if sys.platform != "win32":
        return True
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive or drive.startswith("\\\\"):      # UNC path \\server\share
        return False
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive + "\\")) == DRIVE_FIXED


def _recycle_windows(path: str) -> None:
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    operation = SHFILEOPSTRUCTW()
    operation.wFunc = FO_DELETE
    operation.pFrom = os.path.abspath(path) + "\0"     # list must end with two NULs
    operation.pTo = None
    operation.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if result != 0 or operation.fAnyOperationsAborted:
        raise OSError(f"Windows could not delete it (code {result}) - is it open in another program?")


def recycle(path: str) -> None:
    if sys.platform == "win32":
        _recycle_windows(path=path)
    else:  # Linux/macOS (development): a simple trash folder
        trash = os.path.join(os.path.expanduser("~"), ".local", "share", "Trash", "files")
        os.makedirs(trash, exist_ok=True)
        shutil.move(src=path, dst=unique_destination(folder=trash, file_name=os.path.basename(path),
                                                     taken=set()))


def delete_files(items: list[TransferItem],
                 cancel_event: threading.Event,
                 on_log: Callable[[str], None] = print,
                 on_progress: Callable[[int, int, str], None] = lambda i, n, name: None) -> list[TransferResult]:
    """
    Sends each file to the Recycle Bin, together with its OCR copy and .bak backup.
    TransferResult.new_path is "" for success, None for failure.
    """
    results: list[TransferResult] = []
    for index, item in enumerate(items):
        if cancel_event.is_set():
            on_log("Cancelled.")
            break
        shown = os.path.join(os.path.basename(os.path.dirname(item.original_path)),
                             os.path.basename(item.original_path))
        on_progress(index, len(items), shown)
        if not os.path.isfile(item.original_path):
            results.append(TransferResult(original_path=item.original_path, new_path=None,
                                          message="file no longer exists"))
            on_log(f"ERROR    {shown}  -  file no longer exists")
            continue
        try:
            recycle(path=item.original_path)
            extras = []
            for companion, label in ((item.ocr_copy_path, "OCR copy"), (item.original_path + ".bak", ".bak")):
                if companion and os.path.isfile(companion):
                    try:
                        recycle(path=companion)
                        extras.append(label)
                        if companion == item.ocr_copy_path:
                            try:   # tidy up an OCR folder left empty
                                os.rmdir(os.path.dirname(companion))
                            except OSError:
                                pass
                    except Exception as exc:
                        on_log(f"ERROR    {shown}  -  its {label} could not be deleted: {exc}")
            where = "Recycle Bin" if goes_to_recycle_bin(path=item.original_path) else "deleted permanently"
            note = f" (with its {' and '.join(extras)})" if extras else ""
            results.append(TransferResult(original_path=item.original_path, new_path=""))
            on_log(f"Deleted  {shown}{note}  -  {where}")
        except Exception as exc:
            results.append(TransferResult(original_path=item.original_path, new_path=None, message=str(exc)))
            on_log(f"ERROR    {shown}  -  {exc}")

    on_progress(len(items), len(items), "")
    done = sum(1 for r in results if r.new_path is not None)
    on_log(f"Finished: deleted {done} of {len(items)} file(s).")
    return results

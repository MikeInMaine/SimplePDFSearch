"""
Windows "pick folders" dialog with multi-select (the modern Explorer-style dialog).

tkinter's askdirectory() can only return one folder, so this talks to the Windows
IFileOpenDialog COM interface directly through ctypes (no extra packages).
pick_folders() returns None when the dialog isn't available, so callers can fall
back to askdirectory().
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from typing import Optional

HRESULT = ctypes.c_long

# Options (FILEOPENDIALOGOPTIONS)
FOS_PICKFOLDERS = 0x00000020
FOS_FORCEFILESYSTEM = 0x00000040
FOS_ALLOWMULTISELECT = 0x00000200
FOS_PATHMUSTEXIST = 0x00000800

SIGDN_FILESYSPATH = ctypes.c_int(0x80058000 - (1 << 32))  # signed 32-bit enum value
ERROR_CANCELLED_HRESULT = ctypes.c_long(0x800704C7 - (1 << 32)).value
RPC_E_CHANGED_MODE = ctypes.c_long(0x80010106 - (1 << 32)).value
COINIT_APARTMENTTHREADED = 0x2
CLSCTX_INPROC_SERVER = 0x1

# vtable slots (IUnknown = 0..2)
SLOT_RELEASE = 2
SLOT_SHOW = 3                 # IModalWindow::Show
SLOT_SET_OPTIONS = 9          # IFileDialog::SetOptions
SLOT_GET_OPTIONS = 10         # IFileDialog::GetOptions
SLOT_SET_FOLDER = 12          # IFileDialog::SetFolder
SLOT_SET_TITLE = 17           # IFileDialog::SetTitle
SLOT_GET_RESULTS = 27         # IFileOpenDialog::GetResults
SLOT_ARRAY_GET_COUNT = 7      # IShellItemArray::GetCount
SLOT_ARRAY_GET_ITEM = 8       # IShellItemArray::GetItemAt
SLOT_ITEM_GET_DISPLAY_NAME = 5  # IShellItem::GetDisplayName


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_string(cls, text: str) -> "GUID":
        guid = cls()
        _check(ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid)),
               "CLSIDFromString")
        return guid


CLSID_FILE_OPEN_DIALOG = "{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}"
IID_IFILE_OPEN_DIALOG = "{D57C7288-D4AD-4768-BE02-9D969532D960}"
IID_ISHELL_ITEM = "{43826D1E-E718-42EE-BC55-A1E261C37BFE}"


def _method(pointer: ctypes.c_void_p, slot: int, *arg_types):
    """Return a callable for COM method `slot` of the object at `pointer`."""
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *arg_types)
    function = prototype(vtable[slot])
    return lambda *args: function(pointer, *args)


def _release(pointer: Optional[ctypes.c_void_p]) -> None:
    if pointer and pointer.value:
        vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[SLOT_RELEASE])(pointer)


def _check(hresult: int, what: str) -> None:
    if hresult < 0:
        raise OSError(f"{what} failed (HRESULT 0x{hresult & 0xFFFFFFFF:08X})")


def pick_folders(title: str, owner_hwnd: int = 0, start_folder: str = "") -> Optional[list[str]]:
    """
    Shows the Windows folder picker with multi-select.
    Returns the chosen folders ([] if cancelled), or None if the dialog can't be used here.
    """
    if sys.platform != "win32":
        return None

    try:
        init_result = ctypes.windll.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    except Exception:
        return None
    if init_result == RPC_E_CHANGED_MODE:
        return None
    should_uninit = init_result in (0, 1)  # S_OK or S_FALSE both need a matching CoUninitialize

    dialog = ctypes.c_void_p()
    results = ctypes.c_void_p()
    try:
        clsid = GUID.from_string(CLSID_FILE_OPEN_DIALOG)
        iid = GUID.from_string(IID_IFILE_OPEN_DIALOG)
        hr = ctypes.windll.ole32.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_INPROC_SERVER,
                                                  ctypes.byref(iid), ctypes.byref(dialog))
        _check(hr, "Creating the folder dialog")

        options = wintypes.DWORD()
        _check(_method(dialog, SLOT_GET_OPTIONS, ctypes.POINTER(wintypes.DWORD))(ctypes.byref(options)),
               "GetOptions")
        new_options = (options.value | FOS_PICKFOLDERS | FOS_ALLOWMULTISELECT
                       | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST)
        _check(_method(dialog, SLOT_SET_OPTIONS, wintypes.DWORD)(new_options), "SetOptions")
        _method(dialog, SLOT_SET_TITLE, wintypes.LPCWSTR)(title)

        if start_folder and os.path.isdir(start_folder):
            item = ctypes.c_void_p()
            item_iid = GUID.from_string(IID_ISHELL_ITEM)
            hr = ctypes.windll.shell32.SHCreateItemFromParsingName(
                ctypes.c_wchar_p(start_folder), None, ctypes.byref(item_iid), ctypes.byref(item))
            if hr >= 0 and item.value:
                _method(dialog, SLOT_SET_FOLDER, ctypes.c_void_p)(item)
                _release(item)

        hr = _method(dialog, SLOT_SHOW, wintypes.HWND)(owner_hwnd)
        if hr == ERROR_CANCELLED_HRESULT:
            return []
        _check(hr, "Showing the folder dialog")

        _check(_method(dialog, SLOT_GET_RESULTS, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(results)),
               "GetResults")
        count = wintypes.DWORD()
        _check(_method(results, SLOT_ARRAY_GET_COUNT, ctypes.POINTER(wintypes.DWORD))(ctypes.byref(count)),
               "GetCount")

        folders = []
        for index in range(count.value):
            item = ctypes.c_void_p()
            _check(_method(results, SLOT_ARRAY_GET_ITEM, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
                index, ctypes.byref(item)), "GetItemAt")
            try:
                name_pointer = ctypes.c_void_p()
                hr = _method(item, SLOT_ITEM_GET_DISPLAY_NAME, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                    SIGDN_FILESYSPATH, ctypes.byref(name_pointer))
                if hr >= 0 and name_pointer.value:
                    folders.append(ctypes.wstring_at(name_pointer.value))
                    ctypes.windll.ole32.CoTaskMemFree(name_pointer)
            finally:
                _release(item)
        return folders
    except Exception:
        return None
    finally:
        _release(results)
        _release(dialog)
        if should_uninit:
            ctypes.windll.ole32.CoUninitialize()

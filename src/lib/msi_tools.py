"""
msi_tools - the few Windows Installer facts the app needs before and while it runs an application's .msi.

Why: BandMaster's installer is a Visual Studio setup wizard that keeps the SAME ProductCode for every version. If any copy is
still registered as installed (the old folder was deleted, the uninstall step could not find its .msi, it was installed by hand
from somewhere else ...) Windows does not install: it opens a "Repair / Remove" screen or says "a newer version is already
installed" and waits for a click. The wizard window may also open behind other windows, or Windows Installer may be busy with
another installation - and the app just said "waiting for completion" for as long as it took.

Everything here is plain ctypes on msi.dll / user32 (no extra packages) and degrades to "don't know" on any failure.
"""

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Dict, List, Optional

_WIN = sys.platform == "win32"
ERROR_SUCCESS, ERROR_NO_MORE_ITEMS = 0, 259
INSTALLSTATE_DEFAULT = 5          # "installed" for MsiQueryProductState


if _WIN:
    _msi = ctypes.windll.msi
    _MSIHANDLE = wintypes.DWORD
    _msi.MsiOpenDatabaseW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_MSIHANDLE)]
    _msi.MsiDatabaseOpenViewW.argtypes = [_MSIHANDLE, wintypes.LPCWSTR, ctypes.POINTER(_MSIHANDLE)]
    _msi.MsiViewExecute.argtypes = [_MSIHANDLE, _MSIHANDLE]
    _msi.MsiViewFetch.argtypes = [_MSIHANDLE, ctypes.POINTER(_MSIHANDLE)]
    _msi.MsiRecordGetStringW.argtypes = [_MSIHANDLE, wintypes.UINT, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _msi.MsiCloseHandle.argtypes = [_MSIHANDLE]
    _msi.MsiQueryProductStateW.argtypes = [wintypes.LPCWSTR]
    _msi.MsiQueryProductStateW.restype = ctypes.c_int
    _msi.MsiEnumRelatedProductsW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPWSTR]
    _msi.MsiGetProductInfoW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]


def read_properties(msi_path, names=("ProductCode", "UpgradeCode", "ProductName", "ProductVersion")) -> Dict[str, str]:
    """Values from the Property table of an .msi file ({} if it cannot be read)."""
    out: Dict[str, str] = {}
    if not _WIN:
        return out
    db, view = _MSIHANDLE(0), _MSIHANDLE(0)
    try:
        if _msi.MsiOpenDatabaseW(str(msi_path), None, ctypes.byref(db)) != ERROR_SUCCESS:   # None = MSIDBOPEN_READONLY
            return out
        if _msi.MsiDatabaseOpenViewW(db, "SELECT `Property`, `Value` FROM `Property`", ctypes.byref(view)) != ERROR_SUCCESS:
            return out
        _msi.MsiViewExecute(view, 0)
        while True:
            rec = _MSIHANDLE(0)
            if _msi.MsiViewFetch(view, ctypes.byref(rec)) != ERROR_SUCCESS:
                break
            try:
                values = []
                for field in (1, 2):
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(len(buf))
                    _msi.MsiRecordGetStringW(rec, field, buf, ctypes.byref(size))
                    values.append(buf.value)
                if values[0] in names:
                    out[values[0]] = values[1]
            finally:
                _msi.MsiCloseHandle(rec)
    except Exception:
        return out
    finally:
        for h in (view, db):
            if h.value:
                _msi.MsiCloseHandle(h)
    return out


def installed_product_codes(product_code: str = "", upgrade_code: str = "") -> List[str]:
    """ProductCodes of every installed product that is this package or belongs to the same product family (same UpgradeCode,
    any version) - exactly the ones that would make Windows open a Repair/Remove or "newer version" screen."""
    found: List[str] = []
    if not _WIN:
        return found
    try:
        if upgrade_code:
            index = 0
            while True:
                buf = ctypes.create_unicode_buffer(39)
                if _msi.MsiEnumRelatedProductsW(upgrade_code, 0, index, buf) != ERROR_SUCCESS:
                    break
                if buf.value and buf.value not in found:
                    found.append(buf.value)
                index += 1
        if product_code and product_code not in found and _msi.MsiQueryProductStateW(product_code) == INSTALLSTATE_DEFAULT:
            found.append(product_code)
    except Exception:
        pass
    return found


def _product_info(code: str, prop: str) -> str:
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        return buf.value if _msi.MsiGetProductInfoW(code, prop, buf, ctypes.byref(size)) == ERROR_SUCCESS else ""
    except Exception:
        return ""


def stage_removal_package(code: str, dest_dir: Path) -> Optional[Path]:
    """Windows needs the installed product's own .msi to uninstall it. It remembers where that came from (the folder the
    developer built it in ...); when that folder is gone or now holds a different build, Windows asks "the feature you are
    trying to use is on a network resource that is unavailable ... Use source" and the app waits for a click that never comes
    (Error 1706). Windows also keeps its own copy of every package it installed (C:\\Windows\\Installer\\xxxx.msi): copy that one
    next to nothing else, under the name Windows expects, so `msiexec /x <this file>` has a valid source. None if unavailable."""
    if not _WIN:
        return None
    local = _product_info(code, "LocalPackage")
    if not local or not Path(local).is_file():
        return None
    name = _product_info(code, "PackageName") or "package.msi"
    try:
        import shutil
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / name
        shutil.copyfile(local, target)
        return target
    except OSError:
        return None


def installer_busy() -> bool:
    """True while another installation holds Windows Installer (its global mutex): a second one has to wait for it."""
    if not _WIN:
        return False
    try:
        SYNCHRONIZE = 0x00100000
        k32 = ctypes.windll.kernel32
        k32.OpenMutexW.restype = wintypes.HANDLE
        handle = k32.OpenMutexW(SYNCHRONIZE, False, "Global\\_MSIExecute")
        if not handle:
            return False                                  # nobody owns it: free
        try:
            return k32.WaitForSingleObject(handle, 0) == 0x102      # WAIT_TIMEOUT -> somebody is holding it
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


def force_foreground(hwnd: int) -> bool:
    """Put a window in front of the others even when Windows would rather keep another program's window on top.
    Windows only lets the program that last received input take the foreground, so a plain SetForegroundWindow is often
    refused. The usual ways round that are tried in turn: the plain call; a synthetic Alt key press (which counts as input);
    attaching to the input queue of the window that is in front. True if the window is in front afterwards."""
    if not _WIN:
        return False
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    h = wintypes.HWND(hwnd)
    if user32.IsIconic(h):
        user32.ShowWindow(h, 9)                           # SW_RESTORE
    user32.BringWindowToTop(h)
    if user32.SetForegroundWindow(h) and user32.GetForegroundWindow() == hwnd:
        return True
    user32.keybd_event(0x12, 0, 0, 0)                     # Alt down ...
    user32.keybd_event(0x12, 0, 2, 0)                     # ... and up: Windows now treats this program as having had input
    user32.SetForegroundWindow(h)
    if user32.GetForegroundWindow() == hwnd:
        return True
    front = user32.GetForegroundWindow()
    front_thread = user32.GetWindowThreadProcessId(front, None) if front else 0
    mine = kernel32.GetCurrentThreadId()
    if front_thread and front_thread != mine:
        user32.AttachThreadInput(mine, front_thread, True)
        try:
            user32.BringWindowToTop(h)
            user32.SetForegroundWindow(h)
        finally:
            user32.AttachThreadInput(mine, front_thread, False)
    return user32.GetForegroundWindow() == hwnd


def bring_installer_forward(pid: int) -> bool:
    """Raise the window of the installer that was started with *pid* (or something it started), and a UAC prompt that opened
    behind. It often opens BEHIND the launcher or other windows. If it still cannot be raised its taskbar button is flashed.
    True if a window was found."""
    if not _WIN or not pid:
        return False
    try:
        from .launch_feedback import process_tree, visible_windows
        family = process_tree(pid)
        user32 = ctypes.windll.user32
        found = False
        for w in visible_windows():
            uac = w["cls"] == "Credential Dialog Xaml Host" or w["title"] == "User Account Control"
            if w["pid"] in family or uac:
                found = True
                if not force_foreground(w["hwnd"]):
                    class FLASHWINFO(ctypes.Structure):
                        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
                    info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), wintypes.HWND(w["hwnd"]), 0x0000000F, 5, 0)    # FLASHW_ALL | TIMERNOFG
                    user32.FlashWindowEx(ctypes.byref(info))
        return found
    except Exception:
        return False

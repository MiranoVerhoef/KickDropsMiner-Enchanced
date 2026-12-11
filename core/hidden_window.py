"""Keep a real Chrome window out of sight on Windows.

Kick refuses headless Chrome (its "please wait" check never finishes), so the
hidden player is a normal window that is moved past the edge of every monitor
and dropped from the taskbar and Alt+Tab. Chrome is started with flags that
keep rendering windows it considers occluded, so the stream keeps playing.
"""
import ctypes
import os
import sys

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    SW_HIDE = 0
    SW_SHOWNOACTIVATE = 4
    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    TH32CS_SNAPPROCESS = 0x00000002

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]


def offscreen_position(width=1280, height=800):
    """A top-left corner that puts the whole window left of and above every monitor."""
    if not _IS_WINDOWS:
        return -(width + 4000), -(height + 4000)
    left = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    top = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    return left - width - 200, top - height - 200


def _process_tree(root_pids):
    """root_pids plus all their descendants."""
    snapshot = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (0, -1, ctypes.c_void_p(-1).value):
        return set(root_pids)
    children = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
            ok = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    found, stack = set(), [pid for pid in root_pids if pid]
    while stack:
        pid = stack.pop()
        if pid in found:
            continue
        found.add(pid)
        stack.extend(children.get(pid, []))
    return found


def _driver_pids(driver):
    pids = []
    for value in (getattr(driver, "browser_pid", None), getattr(getattr(driver, "service", None), "process", None)):
        pid = getattr(value, "pid", value)
        if isinstance(pid, int) and pid > 0:
            pids.append(pid)
    return pids


def chrome_windows(driver):
    """Top-level windows that belong to this driver's Chrome."""
    if not _IS_WINDOWS:
        return []
    pids = _process_tree(_driver_pids(driver))
    if not pids:
        return []
    found = []

    def callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and _user32.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(64)
            _user32.GetClassNameW(hwnd, name, 64)
            if name.value.startswith("Chrome_WidgetWin"):
                found.append(hwnd)
        return True

    _user32.EnumWindows(_EnumWindowsProc(callback), 0)
    return found


def hide_from_taskbar(driver):
    """Drop the driver's Chrome windows from the taskbar and Alt+Tab. Returns how many."""
    count = 0
    for hwnd in chrome_windows(driver):
        style = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        wanted = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if wanted != style:
            # The taskbar only notices the new style when the window is shown again.
            _user32.ShowWindow(hwnd, SW_HIDE)
            _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, wanted)
            _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        count += 1
    return count


def hide_window(driver, width=1280, height=800):
    """Move the driver's window off every monitor and out of the taskbar."""
    try:
        x, y = offscreen_position(width, height)
        driver.set_window_rect(x=x, y=y, width=width, height=height)
    except Exception:
        pass
    try:
        return hide_from_taskbar(driver)
    except Exception:
        return 0

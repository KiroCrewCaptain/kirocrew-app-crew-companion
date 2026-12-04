"""macOS permission checks for the notifications panel.

Standard library only.

- Accessibility: ``AXIsProcessTrusted()`` through ctypes (see ``dock_ax``).
- Full Disk Access: there is no API to query or request it. The check is
  ``os.access(db, R_OK)``; when it fails the UI shows a message and asks the backend
  to open the pane (:func:`open_settings`). The desktop shell only forwards https
  links (``petBridge.ts`` ``openExternal``), so the page cannot open the
  ``x-apple.systempreferences:`` scheme itself.

The permission is held by the app that launched the process (``KiroCrew.app``), not
by Crew Companion, and the UI says so.

:func:`request_accessibility` shows the NATIVE macOS dialog. It is called only from
an owner-authenticated route a person triggered, and at most once per backend
session. Tests must never call it.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import dock_ax
from .notif_db import DB_PATH

AX_SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
FDA_SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"
#: The only URLs :func:`open_settings` will ever open, chosen by ``kind``. Never built from input.
SETTINGS_URLS = {"accessibility": AX_SETTINGS_URL, "full_disk": FDA_SETTINGS_URL}
_OPEN = "/usr/bin/open"

GRANTED = "granted"
MISSING = "missing"
UNKNOWN = "unknown"
UNAVAILABLE = "unavailable"

_prompted = False


def accessibility_state() -> str:
    """``granted``, ``missing`` or ``unavailable`` (not macOS / frameworks not loadable)."""
    try:
        return GRANTED if dock_ax.accessibility_trusted() else MISSING
    except dock_ax.AxUnavailable:
        return UNAVAILABLE


def full_disk_access_state(db_path: Path = DB_PATH) -> str:
    """``granted`` when the notification database is readable, ``missing`` when it is
    there but not readable, ``unknown`` when it is not there to test (not macOS)."""
    if sys.platform != "darwin":
        return UNKNOWN
    if os.access(db_path, os.R_OK):
        return GRANTED
    # The container directory can exist while the file is hidden by TCC, so an
    # existing parent is enough to say "missing" rather than "unknown".
    return MISSING if db_path.parent.parent.exists() else UNKNOWN


def was_prompted() -> bool:
    """Whether this backend session already showed the native Accessibility dialog."""
    return _prompted


def request_accessibility() -> bool:
    """Show the native Accessibility dialog once per session.

    Returns True when this call showed it. Does nothing (returns False) when it was
    already shown, when the permission is already granted, or off macOS. The user
    can still reach the pane with :data:`AX_SETTINGS_URL`.
    """
    global _prompted
    if _prompted or accessibility_state() != MISSING:
        return False
    app, cf = dock_ax.load_libraries()
    key = ctypes.c_void_p.in_dll(app, "kAXTrustedCheckOptionPrompt").value
    true_value = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue").value
    key_callbacks = ctypes.addressof((ctypes.c_byte * 1).in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
    value_callbacks = ctypes.addressof(
        (ctypes.c_byte * 1).in_dll(cf, "kCFTypeDictionaryValueCallBacks")
    )
    keys = (ctypes.c_void_p * 1)(key)
    values = (ctypes.c_void_p * 1)(true_value)
    options = cf.CFDictionaryCreate(None, keys, values, 1, key_callbacks, value_callbacks)
    if not options:
        return False
    _prompted = True
    try:
        app.AXIsProcessTrustedWithOptions(options)
    finally:
        cf.CFRelease(options)
    return True


def open_settings(kind: str, run: Any = subprocess.run) -> bool:
    """Open the System Settings pane for ``kind`` (``accessibility`` or ``full_disk``).

    Fixed argv, a constant URL from :data:`SETTINGS_URLS`, no shell, 5 s timeout.
    Returns False for an unknown ``kind`` or when ``open`` fails; nothing from the
    caller reaches the command line.
    """
    url = SETTINGS_URLS.get(kind)
    if url is None or sys.platform != "darwin":
        return False
    try:
        done = run([_OPEN, url], shell=False, capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def reset_for_tests() -> None:
    """Forget that the dialog was shown. Tests only."""
    global _prompted
    _prompted = False

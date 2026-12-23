"""Dock badge reader: the Dock's accessibility tree, through ``ctypes`` only.

Reads each Dock item's title and ``AXStatusLabel`` (the red badge: "3", "•") with
``AXUIElement*`` and CoreFoundation, the standard library only. No ``osascript``,
no pyobjc and no Automation permission: only Accessibility, which macOS grants to
the process (here, ``KiroCrew.app`` and its children).

Memory: every value a ``Copy`` call returns is released with ``CFRelease``. Array
elements are borrowed from their array, so they are never released on their own.

Nothing here logs: titles and labels are never written anywhere by this module.
The walk is written against a small :class:`Ax` interface so the part that has
logic is tested with a fake tree and no macOS.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import re
import subprocess
import sys
from typing import Any, Protocol, Sequence

_PGREP = "/usr/bin/pgrep"
_APPSVC_PATH = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_UTF8 = 0x08000100  # kCFStringEncodingUTF8
_BUF = 512
#: AXError.h: kAXErrorAttributeUnsupported and kAXErrorNoValue, "there is no such value".
_NO_VALUE_ERRORS = (-25205, -25212)
_BADGE_NUMBER = re.compile(r"^(\d{1,4})(\+?)$")
_MAX_NAME = 80


class AxError(Exception):
    """Base for the reader's expected failures."""


class AxUnavailable(AxError):
    """Not macOS, or the system frameworks could not be loaded."""


class AxDenied(AxError):
    """The process is not trusted for Accessibility."""


class Ax(Protocol):
    """What the walk needs from the accessibility layer (a fake in tests)."""

    def create_app(self, pid: int) -> Any: ...
    def copy_attr(self, elem: Any, name: str) -> Any | None: ...
    def to_str(self, value: Any) -> str | None: ...
    def array_items(self, array: Any) -> Sequence[Any]: ...
    def release(self, value: Any) -> None: ...


# ── pure helpers ────────────────────────────────────────────────────────────


def parse_badge(label: str) -> tuple[int, bool] | None:
    """``(count, plus)`` for a Dock label, or ``None`` for no badge.

    "3" is ``(3, False)`` and "99+" is ``(99, True)``: the count is the number shown
    and ``plus`` says "or more", so going from "99" to "99+" is not a drop. The dot
    "•" and any other non-empty text is an indicator without a count, which counts as
    ``(1, False)``. Assumption: the formats are from the design, not observed.
    """
    text = label.strip()
    if not text:
        return None
    match = _BADGE_NUMBER.match(text)
    if match:
        return int(match.group(1)), bool(match.group(2))
    return 1, False


def clean_name(title: str) -> str:
    """A display name bounded to 80 characters, control characters removed."""
    return "".join(ch for ch in title if ch.isprintable()).strip()[:_MAX_NAME]


def read_badges(ax: Ax, pid: int) -> list[tuple[str, str]]:
    """Walk root -> ``AXList`` -> items and return ``(title, label)`` for labelled items.

    Raises :class:`AxError` when the Dock stops answering on the way: a shorter list
    would read as badges gone.
    """
    root = ax.create_app(pid)
    out: list[tuple[str, str]] = []
    try:
        children = _children(ax, root)
        try:
            for element in ax.array_items(children):
                if _text(ax, element, "AXRole") == "AXList":
                    out.extend(_list_items(ax, element))
        finally:
            ax.release(children)
    finally:
        ax.release(root)
    return out


def _children(ax: Ax, element: Any) -> Any:
    children = ax.copy_attr(element, "AXChildren")
    if children is None:
        raise AxError("the Dock did not answer")
    return children


def _list_items(ax: Ax, dock_list: Any) -> list[tuple[str, str]]:
    items = _children(ax, dock_list)
    found: list[tuple[str, str]] = []
    try:
        for item in ax.array_items(items):
            label = _text(ax, item, "AXStatusLabel")
            if label:
                found.append((_text(ax, item, "AXTitle") or "", label))
    finally:
        ax.release(items)
    return found


def _text(ax: Ax, element: Any, attribute: str) -> str | None:
    value = ax.copy_attr(element, attribute)
    if value is None:
        return None
    try:
        return ax.to_str(value)
    finally:
        ax.release(value)


# ── the real accessibility layer ────────────────────────────────────────────


def load_libraries() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    """``(ApplicationServices, CoreFoundation)`` with every signature declared.

    Declared ``argtypes``/``restype`` matter: without them ctypes passes and returns
    32-bit ints and truncates pointers.
    """
    if sys.platform != "darwin":
        raise AxUnavailable("not macOS")
    try:
        app = ctypes.CDLL(ctypes.util.find_library("ApplicationServices") or _APPSVC_PATH)
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation") or _CF_PATH)
    except OSError as exc:
        raise AxUnavailable("system frameworks not loadable") from exc
    vp, lng = ctypes.c_void_p, ctypes.c_long
    app.AXIsProcessTrusted.argtypes = []
    app.AXIsProcessTrusted.restype = ctypes.c_ubyte
    app.AXUIElementCreateApplication.argtypes = [ctypes.c_int32]
    app.AXUIElementCreateApplication.restype = vp
    app.AXUIElementCopyAttributeValue.argtypes = [vp, vp, ctypes.POINTER(vp)]
    app.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
    app.AXIsProcessTrustedWithOptions.argtypes = [vp]
    app.AXIsProcessTrustedWithOptions.restype = ctypes.c_ubyte
    cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = vp
    cf.CFStringGetCString.argtypes = [vp, ctypes.c_char_p, lng, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_ubyte
    cf.CFStringGetTypeID.argtypes = []
    cf.CFStringGetTypeID.restype = ctypes.c_ulong
    cf.CFArrayGetTypeID.argtypes = []
    cf.CFArrayGetTypeID.restype = ctypes.c_ulong
    cf.CFGetTypeID.argtypes = [vp]
    cf.CFGetTypeID.restype = ctypes.c_ulong
    cf.CFArrayGetCount.argtypes = [vp]
    cf.CFArrayGetCount.restype = lng
    cf.CFArrayGetValueAtIndex.argtypes = [vp, lng]
    cf.CFArrayGetValueAtIndex.restype = vp
    cf.CFRelease.argtypes = [vp]
    cf.CFRelease.restype = None
    cf.CFDictionaryCreate.argtypes = [vp, ctypes.POINTER(vp), ctypes.POINTER(vp), lng, vp, vp]
    cf.CFDictionaryCreate.restype = vp
    return app, cf


def accessibility_trusted() -> bool:
    """``AXIsProcessTrusted()``; raises :class:`AxUnavailable` off macOS."""
    app, _ = load_libraries()
    return bool(app.AXIsProcessTrusted())


class CtypesAx:
    """The :class:`Ax` interface over the real frameworks."""

    def __init__(self) -> None:
        self._app, self._cf = load_libraries()

    def create_app(self, pid: int) -> Any:
        return self._app.AXUIElementCreateApplication(pid)

    def copy_attr(self, elem: Any, name: str) -> Any | None:
        """The value, or ``None`` when there is none; a read that failed raises
        :class:`AxError`, so it never passes for a missing badge."""
        key = self._cf.CFStringCreateWithCString(None, name.encode("ascii"), _UTF8)
        if not key:
            raise AxError("no attribute name")
        try:
            out = ctypes.c_void_p()
            err = self._app.AXUIElementCopyAttributeValue(elem, key, ctypes.byref(out))
            if err == 0:
                return out.value
            if err in _NO_VALUE_ERRORS:
                return None
            raise AxError(f"attribute not read ({err})")
        finally:
            self._cf.CFRelease(key)

    def to_str(self, value: Any) -> str | None:
        if self._cf.CFGetTypeID(value) != self._cf.CFStringGetTypeID():
            return None
        buf = ctypes.create_string_buffer(_BUF)
        if not self._cf.CFStringGetCString(value, buf, _BUF, _UTF8):
            return None
        return buf.value.decode("utf-8", errors="replace")

    def array_items(self, array: Any) -> Sequence[Any]:
        if self._cf.CFGetTypeID(array) != self._cf.CFArrayGetTypeID():
            return []
        count = self._cf.CFArrayGetCount(array)
        return [self._cf.CFArrayGetValueAtIndex(array, i) for i in range(count)]

    def release(self, value: Any) -> None:
        if value:
            self._cf.CFRelease(value)


def dock_pid(run: Any = subprocess.run) -> int | None:
    """The Dock's pid from ``pgrep -x Dock`` (fixed argv, no shell, 2 s timeout)."""
    try:
        done = run(
            [_PGREP, "-x", "Dock"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in (done.stdout or "").splitlines():
        if line.strip().isdigit():
            return int(line.strip())
    return None


_cached_pid: int | None = None


def read_dock_badges() -> list[tuple[str, str]]:
    """``(app title, badge label)`` for every Dock item that has a badge.

    Raises :class:`AxUnavailable` off macOS and :class:`AxDenied` without the
    Accessibility permission (nothing is read then). A Dock that restarted gets
    its pid looked up again once. A Dock that is not there or does not answer raises
    :class:`AxError`: an empty list would read as every badge gone.
    """
    global _cached_pid
    if not accessibility_trusted():
        raise AxDenied("accessibility not granted")
    ax = CtypesAx()
    for attempt in (0, 1):
        if _cached_pid is None or attempt == 1:
            _cached_pid = dock_pid()
        if _cached_pid is None:
            raise AxError("no Dock process")
        try:
            return read_badges(ax, _cached_pid)
        except AxError:
            if attempt == 1:
                raise
    raise AxError("the Dock did not answer")

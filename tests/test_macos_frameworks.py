"""``dock_ax`` against the real macOS frameworks, on macOS only.

Every other test uses fakes, which cannot catch a wrong ctypes signature or a value
released twice: either ends the whole gateway process. Without the Accessibility
permission ``copy_attr`` gets an error code and macOS shows no dialog, so nothing here
needs the permission, and ``request_accessibility`` is never called.
"""

from __future__ import annotations

import ctypes
import os
import sys

import pytest

from backend import dock_ax

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the real frameworks are macOS only")


def _cf_string(cf: ctypes.CDLL, text: str) -> int:
    value = cf.CFStringCreateWithCString(None, text.encode("utf-8"), dock_ax._UTF8)
    assert value
    return value


def test_the_signatures_hold_against_the_real_frameworks():
    _, cf = dock_ax.load_libraries()
    assert dock_ax.accessibility_trusted() in (True, False)
    ax = dock_ax.CtypesAx()

    for text in ("Mail", "99+", "Café •"):
        value = _cf_string(cf, text)
        assert ax.to_str(value) == text
        assert ax.array_items(value) == []  # a string is not an array
        ax.release(value)

    # A real CFArray of two strings; it does not retain them (no callbacks).
    vp = ctypes.c_void_p
    cf.CFArrayCreate.argtypes = [vp, ctypes.POINTER(vp), ctypes.c_long, vp]
    cf.CFArrayCreate.restype = vp
    strings = [_cf_string(cf, "Mail"), _cf_string(cf, "3")]
    array = cf.CFArrayCreate(None, (vp * 2)(*strings), 2, None)
    assert [ax.to_str(item) for item in ax.array_items(array)] == ["Mail", "3"]
    for value in (array, *strings):
        ax.release(value)

    element = ax.create_app(os.getpid())
    assert element
    assert ax.to_str(element) is None  # an element is not a string
    for name in ("AXRole", "AXChildren"):
        value = ax.copy_attr(element, name)
        if value is not None:
            ax.release(value)
    ax.release(element)

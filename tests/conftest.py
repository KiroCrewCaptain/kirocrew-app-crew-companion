"""Test session setup: the app root on ``sys.path``, and a fake gateway.

The gateway loads hook files into a synthetic package named after the app, so
the backend never needs to be on ``sys.path`` there. A plain pytest run has no
such loader, so the app root is put on the path for the test session only.

Every test runs against :class:`fakehost.FakeHost` (the host modules
``backend/_host.py`` resolves), so none needs Kiro Crew installed, and the
process-wide runtime the hooks keep is reset around each test.
"""

from __future__ import annotations

import asyncio
import sys
import warnings
from pathlib import Path
from typing import Iterator

import pytest

TESTS = Path(__file__).resolve().parent
APP_ROOT = TESTS.parent
for entry in (str(APP_ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from backend import _host, hooks  # noqa: E402
from fakehost import FakeHost  # noqa: E402


@pytest.fixture(autouse=True)
def fake_host(monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    """The fake gateway every ``_host`` lookup answers from."""
    host = FakeHost()
    monkeypatch.setattr(_host, "_host_attr", host.attr)
    return host


@pytest.fixture(autouse=True)
def _no_real_notification_poller(monkeypatch: pytest.MonkeyPatch) -> None:
    """hooks must never start a poll of the real Dock in a test."""
    from backend.notifications import NotificationMonitor

    monkeypatch.setattr(NotificationMonitor, "start", lambda self: None)


@pytest.fixture(autouse=True)
def _clean_runtime() -> Iterator[None]:
    """No test may inherit another's process-global runtime."""
    hooks._reset_for_tests()
    yield
    hooks._reset_for_tests()


@pytest.fixture(autouse=True)
def _close_stray_event_loop() -> Iterator[None]:
    """Close the loop pytest-asyncio 0.21 leaves installed after an async test.

    Its event_loop finalizer installs a fresh loop and never closes it, so the
    garbage collector later reports an unclosed loop and its self-pipe sockets
    as unraisable warnings, which ``filterwarnings = error`` turns into a failure
    of whichever unrelated test happens to run when it is collected.
    """
    yield
    policy = asyncio.get_event_loop_policy()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            loop = policy.get_event_loop()
        except RuntimeError:
            return
    if not loop.is_running():
        loop.close()
        policy.set_event_loop(None)

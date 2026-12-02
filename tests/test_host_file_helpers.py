"""The store's file helpers call the backend SDK's names, or the standard library.

``backend/_host.py`` resolves ``read_bytes_with_retry``, ``replace_with_retry``
and ``restrict_to_owner`` from ``kiro_crew.apps.backend_sdk`` (App Kit level 21)
at call time. On a gateway that publishes them, the store's reads and renames get
the gateway's Windows sharing-violation retries and its owner-only lockdown; on
one that does not, the plain call runs, as it did before the SDK had them.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from backend import _host

#: The real resolver; the autouse fake host replaces ``_host._host_attr`` per test.
REAL_HOST_ATTR = _host._host_attr


def test_each_helper_calls_the_sdk_name_when_the_gateway_publishes_it(fake_host, tmp_path):
    calls: list[tuple[str, tuple[object, ...]]] = []
    fake_host.provide("read_bytes_with_retry", lambda p: calls.append(("read", (p,))) or b"{}")
    fake_host.provide("replace_with_retry", lambda s, d: calls.append(("replace", (s, d))))
    fake_host.provide("restrict_to_owner", lambda p: calls.append(("restrict", (p,))))
    src, dst = tmp_path / "a.tmp", tmp_path / "a.json"

    assert _host.read_bytes_with_retry(dst) == b"{}"
    _host.replace_with_retry(src, dst)
    _host.restrict_file_to_owner_soft(src)

    assert calls == [("read", (dst,)), ("replace", (src, dst)), ("restrict", (src,))]


def test_without_the_sdk_names_the_plain_calls_run(tmp_path):
    src, dst = tmp_path / "a.tmp", tmp_path / "a.json"
    src.write_bytes(b'{"x": 1}')

    _host.restrict_file_to_owner_soft(src)
    _host.replace_with_retry(src, dst)

    assert not src.exists()
    assert _host.read_bytes_with_retry(dst) == b'{"x": 1}'
    if sys.platform != "win32":
        assert os.stat(dst).st_mode & 0o777 == 0o600


def test_an_owner_only_lockdown_that_fails_does_not_stop_the_save(fake_host, tmp_path, caplog):
    """Best effort, as the gateway's soft lockdown the built-in called was."""

    def refuse(path: Path) -> None:
        raise PermissionError("no SID")

    fake_host.provide("restrict_to_owner", refuse)
    with caplog.at_level("WARNING", logger="kirocrew.app.crew-companion"):
        _host.restrict_file_to_owner_soft(tmp_path / "a.tmp")
    assert "could not make the store owner-only" in caplog.text


def test_a_name_that_is_not_callable_counts_as_absent(fake_host, tmp_path):
    fake_host.provide("replace_with_retry", "not a function")
    src, dst = tmp_path / "a.tmp", tmp_path / "a.json"
    src.write_text("{}", "utf-8")
    _host.replace_with_retry(src, dst)
    assert dst.read_text("utf-8") == "{}"


def test_a_gateway_whose_sdk_name_fails_to_bind_counts_as_absent(monkeypatch):
    """The SDK binds each name on first access; a failure there is "not provided"."""

    class Unbindable(types.ModuleType):
        def __getattr__(self, name: str) -> object:
            raise ImportError(name)

    monkeypatch.setitem(sys.modules, "crew_companion_unbindable_probe", Unbindable("probe"))
    assert REAL_HOST_ATTR("crew_companion_unbindable_probe", "replace_with_retry") is None
    assert REAL_HOST_ATTR("crew_companion_no_such_module_probe", "replace_with_retry") is None


@pytest.mark.parametrize("text", ['{"a": 1}', '\ufeff{"a": 1}'])
def test_user_json_drops_a_leading_byte_order_mark(text):
    assert _host.loads_user_json(text) == {"a": 1}

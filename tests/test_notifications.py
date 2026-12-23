"""the notifications panel's backend, against fake sources.

Nothing here reads the real Dock, the real Notification Center database or the real
permissions: the Dock is a fake accessibility tree, the database is a sqlite file
built in a temp directory, and the monitor gets fake readers. The native
Accessibility dialog is never called.

Written with ``unittest`` so it also runs with the standard library alone
(``python3 -m unittest tests.test_notifications`` from the app root); pytest collects it too.
"""

from __future__ import annotations

import asyncio
import json
import os
import plistlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from typing import Any

TESTS = Path(__file__).resolve().parent
APP_ROOT = TESTS.parent
for entry in (str(APP_ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from backend import dock_ax, notif_db, notifications, permissions  # noqa: E402
from backend.notifications import NotificationMonitor  # noqa: E402

HOUR = 3600.0


# ── source A: the Dock walk ─────────────────────────────────────────────────


class FakeAx:
    """A tree of dicts standing in for the accessibility layer; records releases."""

    def __init__(self, tree: dict[str, Any]) -> None:
        self.tree = tree
        self.created: list[Any] = []
        self.released: list[Any] = []
        self._values: dict[Any, Any] = {}

    def create_app(self, pid: int) -> Any:
        handle = ("root", pid)
        self.created.append(handle)
        return handle

    def copy_attr(self, elem: Any, name: str) -> Any | None:
        node = self.tree["root"] if elem == ("root", 1) else elem
        value = node.get(name) if isinstance(node, dict) else None
        if value is None:
            return None
        handle = ("copy", id(value), len(self.created) + len(self.released))
        self.created.append(handle)
        self._values[handle] = value
        return handle

    def to_str(self, value: Any) -> str | None:
        raw = self._values.get(value)
        return raw if isinstance(raw, str) else None

    def array_items(self, array: Any) -> list[Any]:
        return list(self._values[array])

    def release(self, value: Any) -> None:
        self.released.append(value)


def dock_tree(items: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "root": {
            "AXChildren": [
                {"AXRole": "AXWindow"},
                {"AXRole": "AXList", "AXChildren": items},
            ]
        }
    }


class TestDockAx(unittest.TestCase):
    def test_parse_badge(self) -> None:
        self.assertEqual(dock_ax.parse_badge("3"), (3, False))
        self.assertEqual(dock_ax.parse_badge("1234"), (1234, False))
        self.assertEqual(dock_ax.parse_badge("99+"), (99, True))
        self.assertEqual(dock_ax.parse_badge("•"), (1, False))
        self.assertEqual(dock_ax.parse_badge("12345"), (1, False))
        self.assertEqual(dock_ax.parse_badge("+5"), (1, False))
        self.assertIsNone(dock_ax.parse_badge(""))
        self.assertIsNone(dock_ax.parse_badge("   "))

    def test_clean_name_bounds_and_strips_control_characters(self) -> None:
        self.assertEqual(dock_ax.clean_name("Sl\x00ack\n"), "Slack")
        self.assertEqual(len(dock_ax.clean_name("x" * 500)), 80)

    def test_read_badges_returns_only_labelled_items(self) -> None:
        ax = FakeAx(
            dock_tree(
                [
                    {"AXTitle": "Finder"},
                    {"AXTitle": "Mail", "AXStatusLabel": "3"},
                    {"AXTitle": "Slack", "AXStatusLabel": "•"},
                ]
            )
        )
        got = dock_ax.read_badges(ax, 1)
        self.assertEqual(got, [("Mail", "3"), ("Slack", "•")])

    def test_every_copied_value_is_released(self) -> None:
        ax = FakeAx(dock_tree([{"AXTitle": "Mail", "AXStatusLabel": "3"}]))
        dock_ax.read_badges(ax, 1)
        copies = [h for h in ax.created if h[0] == "copy"]
        self.assertTrue(copies)
        for handle in copies + [("root", 1)]:
            self.assertIn(handle, ax.released)

    def test_only_no_value_reads_as_missing(self) -> None:
        for code, missing in ((-25212, True), (-25205, True), (-25204, False), (-25202, False), (-25200, False)):
            ax = object.__new__(dock_ax.CtypesAx)
            ax._cf = mock.Mock()
            ax._app = mock.Mock()
            ax._app.AXUIElementCopyAttributeValue.return_value = code
            with self.subTest(code=code):
                if missing:
                    self.assertIsNone(ax.copy_attr(1, "AXStatusLabel"))
                else:
                    with self.assertRaises(dock_ax.AxError):
                        ax.copy_attr(1, "AXStatusLabel")
                ax._cf.CFRelease.assert_called_once()

    def test_an_empty_dock_gives_nothing(self) -> None:
        self.assertEqual(dock_ax.read_badges(FakeAx({"root": {"AXChildren": []}}), 1), [])
        self.assertEqual(dock_ax.read_badges(FakeAx(dock_tree([])), 1), [])

    def test_a_tile_without_a_title_or_label_is_harmless(self) -> None:
        ax = FakeAx(dock_tree([{}, {"AXStatusLabel": "2"}, {"AXTitle": "Mail", "AXStatusLabel": "3"}]))
        self.assertEqual(dock_ax.read_badges(ax, 1), [("", "2"), ("Mail", "3")])

    def test_a_dock_that_stops_answering_during_the_walk_raises(self) -> None:
        class Quits(FakeAx):
            """Answers every attribute read but number ``reads``, counted from 0."""

            reads = 0

            def copy_attr(self, elem: Any, name: str) -> Any | None:
                self.reads -= 1
                if self.reads == -1:
                    raise dock_ax.AxError("cannot complete")
                return super().copy_attr(elem, name)

        tree = dock_tree([{"AXTitle": "Mail", "AXStatusLabel": "3"}])
        # Reads in order: root children, two roles, list children, label, title.
        for reads in range(6):
            ax = Quits(tree)
            ax.reads = reads
            with self.subTest(reads=reads), self.assertRaises(dock_ax.AxError):
                dock_ax.read_badges(ax, 1)
            self.assertEqual(sorted(map(str, ax.released)), sorted(map(str, ax.created)))
        ax = Quits(tree)
        ax.reads = 6
        self.assertEqual(dock_ax.read_badges(ax, 1), [("Mail", "3")])

    def test_dock_pid_uses_a_fixed_argv_without_a_shell(self) -> None:
        seen: dict[str, Any] = {}

        class Done:
            stdout = "724\n"

        def run(argv: list[str], **kwargs: Any) -> Done:
            seen["argv"], seen["kwargs"] = argv, kwargs
            return Done()

        self.assertEqual(dock_ax.dock_pid(run), 724)
        self.assertEqual(seen["argv"], ["/usr/bin/pgrep", "-x", "Dock"])
        self.assertIs(seen["kwargs"]["shell"], False)
        self.assertEqual(seen["kwargs"]["timeout"], 2)

    def test_dock_pid_is_none_when_pgrep_fails(self) -> None:
        def run(argv: list[str], **kwargs: Any) -> Any:
            raise OSError("no pgrep")

        self.assertIsNone(dock_ax.dock_pid(run))


# ── source B: a database built in the test ──────────────────────────────────


def build_db(path: Path, records: list[tuple[int, int, float, bytes]] | None = None) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE app (app_id INTEGER PRIMARY KEY, identifier VARCHAR, badge INTEGER);
        CREATE TABLE record (rec_id INTEGER PRIMARY KEY, app_id INTEGER, uuid BLOB, data BLOB,
            request_date REAL, request_last_date REAL, delivered_date REAL, presented Bool,
            style INTEGER, snooze_fire_date REAL);
        CREATE TABLE dbinfo (key VARCHAR, value VARCHAR);
        INSERT INTO app VALUES (1, 'com.apple.mail', 4), (2, 'com.tinyspeck.slackmacgap', 0);
        """
    )
    for rec_id, app_id, delivered, blob in records or []:
        conn.execute(
            "INSERT INTO record (rec_id, app_id, data, delivered_date) VALUES (?, ?, ?, ?)",
            (rec_id, app_id, blob, delivered),
        )
    conn.commit()
    conn.close()


def plist_blob(title: str, body: str) -> bytes:
    return plistlib.dumps({"req": {"titl": title, "body": body, "other": "dropped"}}, fmt=plistlib.FMT_BINARY)


class TestNotifDb(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "db"

    def test_badges_are_read_without_touching_records(self) -> None:
        build_db(self.path)
        conn = notif_db.open_readonly(self.path)
        self.addCleanup(conn.close)
        notif_db.check_schema(conn)
        self.assertEqual(notif_db.read_app_badges(conn), [("com.apple.mail", 4)])

    def test_the_connection_is_read_only(self) -> None:
        build_db(self.path)
        conn = notif_db.open_readonly(self.path)
        self.addCleanup(conn.close)
        with self.assertRaises(sqlite3.Error):
            conn.execute("DELETE FROM app")

    def test_a_missing_file_is_source_unavailable(self) -> None:
        with self.assertRaises(notif_db.SourceUnavailable):
            notif_db.open_readonly(Path(self._tmp.name) / "nope")

    def test_a_different_schema_is_refused(self) -> None:
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE app (app_id INTEGER, identifier VARCHAR)")
        conn.execute("CREATE TABLE record (rec_id INTEGER)")
        conn.commit()
        conn.close()
        ro = sqlite3.connect(self.path)
        self.addCleanup(ro.close)
        with self.assertRaises(notif_db.SchemaMismatch):
            notif_db.check_schema(ro)

    def test_content_is_decoded_only_on_request_and_trimmed(self) -> None:
        long_title, long_body = "T" * 500, "B" * 900
        build_db(self.path, [(7, 1, 100.0, plist_blob(long_title, long_body))])
        conn = notif_db.open_readonly(self.path)
        self.addCleanup(conn.close)
        plain, _ = notif_db.read_new_records(conn, 0, with_content=False)
        self.assertEqual((plain[0].title, plain[0].body), (None, None))
        full, skipped = notif_db.read_new_records(conn, 0, with_content=True)
        self.assertEqual(skipped, 0)
        self.assertEqual(len(full[0].title or ""), notif_db.TITLE_MAX)
        self.assertEqual(len(full[0].body or ""), notif_db.BODY_MAX)
        self.assertEqual(full[0].delivered_at, 100.0 + 978_307_200)

    def test_only_records_after_the_watermark_are_returned(self) -> None:
        blob = plist_blob("a", "b")
        build_db(self.path, [(1, 1, 1.0, blob), (2, 1, 2.0, blob)])
        conn = notif_db.open_readonly(self.path)
        self.addCleanup(conn.close)
        self.assertEqual(notif_db.max_record_id(conn), 2)
        rows, _ = notif_db.read_new_records(conn, 1, with_content=False)
        self.assertEqual([r.rec_id for r in rows], [2])

    def test_an_undecodable_row_is_skipped_not_raised(self) -> None:
        build_db(self.path, [(1, 1, 1.0, b"not a plist")])
        conn = notif_db.open_readonly(self.path)
        self.addCleanup(conn.close)
        rows, skipped = notif_db.read_new_records(conn, 0, with_content=True)
        self.assertEqual((rows[0].title, rows[0].body, skipped), (None, None, 0))

    def test_extract_text_ignores_other_keys(self) -> None:
        self.assertEqual(notif_db.extract_text(plist_blob("hi", "there")), ("hi", "there"))
        self.assertEqual(notif_db.extract_text(b"junk"), (None, None))

    def test_wal_is_empty(self) -> None:
        build_db(self.path)
        self.assertTrue(notif_db.wal_is_empty(self.path))
        Path(f"{self.path}-wal").write_bytes(b"x")
        self.assertFalse(notif_db.wal_is_empty(self.path))


# ── the monitor ─────────────────────────────────────────────────────────────


class Clock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t


class MonitorCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.clock = Clock()
        self.dock: list[tuple[str, str]] = []
        self.dock_error: Exception | None = None
        self.alerts: list[str] = []
        self.ax = permissions.GRANTED
        self.fda = permissions.MISSING
        self.monitor = self.make()
        self.monitor.update_config({"watch": True})

    def make(self) -> NotificationMonitor:
        return NotificationMonitor(
            self.dir,
            self.alerts.append,
            read_dock=self._read_dock,
            db_path=self.dir / "db",
            ax_state=lambda: self.ax,
            fda_state=lambda _path: self.fda,
            now=self.clock,
        )

    def _read_dock(self) -> list[tuple[str, str]]:
        if self.dock_error is not None:
            raise self.dock_error
        return list(self.dock)

    def poll(self, advance: float = 5.0) -> None:
        self.clock.t += advance
        self.monitor.poll_once()

    def apps(self) -> dict[str, dict[str, Any]]:
        return {a["app"]: a for a in self.monitor.panel_payload()["apps"]}


class TestChangeDetectionAndAlerts(MonitorCase):
    def test_a_new_badge_appears_in_the_list_and_history(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.assertEqual(self.apps()["Mail"]["count"], 3)
        history = self.monitor.panel_payload()["history"]
        self.assertEqual((history[0]["app"], history[0]["count"]), ("Mail", 3))

    def test_an_app_nobody_marked_never_raises_a_bubble(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.dock = [("Mail", "5")]
        self.poll()
        self.assertEqual(self.alerts, [])

    def test_an_interest_app_raises_a_bubble_when_the_count_rises(self) -> None:
        self.dock = [("Mail", "1")]
        self.poll()
        self.assertTrue(self.monitor.set_interest("Mail", True))
        self.dock = [("Mail", "2")]
        self.poll()
        self.assertEqual(self.alerts, ["Mail: 2"])

    def test_a_falling_count_does_not_alert(self) -> None:
        self.dock = [("Mail", "5")]
        self.poll()
        self.monitor.set_interest("Mail", True)
        self.dock = [("Mail", "2")]
        self.poll()
        self.assertEqual(self.alerts, [])

    def test_at_most_one_alert_per_app_every_thirty_seconds(self) -> None:
        self.dock = [("Mail", "1")]
        self.poll()
        self.monitor.set_interest("Mail", True)
        self.dock = [("Mail", "2")]
        self.poll(5)
        self.dock = [("Mail", "3")]
        self.poll(5)
        self.assertEqual(self.alerts, ["Mail: 2"])
        self.dock = [("Mail", "4")]
        self.poll(30)
        self.assertEqual(self.alerts, ["Mail: 2", "Mail: 4"])

    def test_the_alert_never_carries_content(self) -> None:
        self.dock = [("Mail", "1")]
        self.poll()
        self.monitor.set_interest("Mail", True)
        self.dock = [("Mail", "2")]
        self.poll()
        self.assertEqual(self.alerts, ["Mail: 2"])

    def test_set_interest_on_an_unseen_app_is_refused(self) -> None:
        self.assertFalse(self.monitor.set_interest("Ghost", True))

    def test_a_failing_source_does_not_clear_the_counts(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.dock_error = RuntimeError("boom")
        self.poll()
        self.assertEqual(self.apps()["Mail"]["count"], 3)
        self.assertEqual(self.monitor.panel_payload()["source"]["dock"], notifications.DOCK_ERROR)

    def test_a_dock_that_cannot_be_read_keeps_the_counts_and_announces_nothing(self) -> None:
        ax = FakeAx(dock_tree([{"AXTitle": "Mail", "AXStatusLabel": "3"}]))
        up = ax.tree
        pid: list[int | None] = [1]
        patched = mock.patch.multiple(
            dock_ax,
            accessibility_trusted=lambda: True,
            CtypesAx=lambda: ax,
            dock_pid=lambda: pid[0],
            _cached_pid=None,
        )
        patched.start()
        self.addCleanup(patched.stop)
        self.monitor._read_dock = dock_ax.read_dock_badges
        self.poll()
        self.monitor.set_interest("Mail", True)
        # No Dock process, then a process whose children cannot be read.
        for lost_pid in (None, 1):
            ax.tree, pid[0] = {"root": {}}, lost_pid
            self.poll()
            self.assertEqual(self.monitor.panel_payload()["source"]["dock"], notifications.DOCK_ERROR)
            self.assertEqual(self.apps()["Mail"]["count"], 3)
            ax.tree, pid[0] = up, 1
            self.poll()
            self.assertEqual(self.monitor.panel_payload()["source"]["dock"], notifications.DOCK_OK)
        self.assertEqual(self.alerts, [])

    def test_a_cleared_badge_goes_to_zero(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.dock = []
        self.poll()
        self.assertEqual(self.apps()["Mail"]["count"], 0)


class TestPermissionsStatus(MonitorCase):
    def test_missing_accessibility_reads_nothing_and_says_so(self) -> None:
        self.ax = permissions.MISSING
        self.dock = [("Mail", "3")]
        self.poll()
        payload = self.monitor.panel_payload()
        self.assertEqual(payload["source"]["dock"], notifications.DOCK_DENIED)
        self.assertEqual(payload["apps"], [])
        self.assertEqual(payload["permissions"]["accessibility"], permissions.MISSING)
        self.assertNotIn("settingsUrls", payload["permissions"])

    def test_the_db_is_off_by_default(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.assertEqual(self.monitor.panel_payload()["source"]["db"], notifications.DB_OFF)

    def test_content_without_full_disk_access_reports_it(self) -> None:
        self.monitor.update_config({"showContent": True})
        self.poll()
        self.assertEqual(self.monitor.panel_payload()["source"]["db"], notifications.DB_FDA_MISSING)

    def test_the_db_stands_in_for_the_dock_when_accessibility_is_missing(self) -> None:
        """Only while Show content is on; while it is off the database is never opened."""
        build_db(self.dir / "db")
        self.fda = permissions.GRANTED
        real = notif_db.open_readonly
        opened: list[Path] = []

        def spy(path: Path) -> sqlite3.Connection:
            opened.append(path)
            return real(path)

        notif_db.open_readonly = spy  # type: ignore[assignment]
        self.addCleanup(setattr, notif_db, "open_readonly", real)

        self.ax = permissions.MISSING
        self.poll()
        self.assertEqual(
            self.monitor.panel_payload()["source"],
            {"dock": notifications.DOCK_DENIED, "db": notifications.DB_OFF},
        )
        self.ax, self.dock_error = permissions.GRANTED, RuntimeError("boom")
        self.poll()
        self.assertEqual(
            self.monitor.panel_payload()["source"],
            {"dock": notifications.DOCK_ERROR, "db": notifications.DB_OFF},
        )
        self.assertEqual((opened, self.apps()), ([], {}))

        self.ax = permissions.MISSING
        self.monitor.update_config({"showContent": True})
        self.poll()
        self.assertEqual(opened, [self.dir / "db"])
        self.assertEqual(self.monitor.panel_payload()["source"]["db"], notifications.DB_OK)
        self.assertEqual(self.apps()["com.apple.mail"]["count"], 4)

    def test_a_schema_mismatch_degrades_with_a_status(self) -> None:
        conn = sqlite3.connect(self.dir / "db")
        conn.execute("CREATE TABLE app (app_id INTEGER)")
        conn.execute("CREATE TABLE record (rec_id INTEGER)")
        conn.commit()
        conn.close()
        self.monitor.update_config({"showContent": True})
        self.ax, self.fda = permissions.MISSING, permissions.GRANTED
        self.poll()
        self.assertEqual(self.monitor.panel_payload()["source"]["db"], notifications.DB_SCHEMA)


class TestContentOptIn(MonitorCase):
    def test_content_is_recorded_only_after_opt_in_and_not_back_filled(self) -> None:
        blob = plist_blob("Hello", "World")
        build_db(self.dir / "db", [(1, 1, 5.0, blob)])
        self.fda = permissions.GRANTED
        self.monitor.update_config({"showContent": True})
        self.poll()  # first read: only sets the watermark
        self.assertEqual(self.monitor.panel_payload()["history"], [])
        conn = sqlite3.connect(self.dir / "db")
        conn.execute("INSERT INTO record (rec_id, app_id, data, delivered_date) VALUES (2, 1, ?, 9.0)", (blob,))
        conn.commit()
        conn.close()
        self.poll()
        history = self.monitor.panel_payload()["history"]
        self.assertEqual((history[0]["title"], history[0]["body"]), ("Hello", "World"))

    def test_turning_content_off_erases_what_was_stored(self) -> None:
        self.dock = [("Mail", "1")]
        self.poll()
        self.monitor._history.append({"app": "x", "count": None, "at": self.clock.t, "title": "t", "body": "b"})
        self.monitor.update_config({"showContent": True})
        self.monitor.update_config({"showContent": False})
        self.assertTrue(all(h.get("title") is None for h in self.monitor._history))
        self.assertTrue(all(h["count"] is not None for h in self.monitor._history))

    def test_the_panel_hides_content_while_the_opt_in_is_off(self) -> None:
        self.monitor._history.append({"app": "x", "count": 1, "at": self.clock.t, "title": "t", "body": "b"})
        entry = self.monitor.panel_payload()["history"][0]
        self.assertNotIn("title", entry)
        self.assertNotIn("body", entry)


class TestRetentionAndPersistence(MonitorCase):
    def test_history_is_capped_by_count(self) -> None:
        self.monitor.update_config({"retentionMax": 20})
        for n in range(1, 60):
            self.dock = [("Mail", str(n))]
            self.poll(1)
        self.assertEqual(len(self.monitor.panel_payload()["history"]), 20)

    def test_history_is_capped_by_age(self) -> None:
        self.monitor.update_config({"retentionHours": 1})
        self.dock = [("Mail", "1")]
        self.poll()
        self.dock = [("Mail", "2")]
        self.poll(2 * HOUR)
        history = self.monitor.panel_payload()["history"]
        self.assertEqual([h["count"] for h in history], [2])

    def test_state_survives_a_restart_and_the_file_is_private(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.monitor.set_interest("Mail", True)
        again = self.make()
        again.load()
        self.assertTrue(again.panel_payload()["apps"][0]["interest"])
        path = self.dir / notifications.FILE_NAME
        if sys.platform != "win32":  # Windows has no owner-only permission bit
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text())["apps"]["Mail"]["count"], 3)

    def test_clear_history(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        self.monitor.clear_history()
        self.assertEqual(self.monitor.panel_payload()["history"], [])

    def test_a_damaged_file_starts_empty(self) -> None:
        path = self.dir / notifications.FILE_NAME
        path.write_text("{not json")
        self.monitor.load()
        self.assertEqual(self.monitor.panel_payload()["apps"], [])


def disk_full() -> Any:
    """Every rename in the monitor's save fails, as on a full or read-only disk."""
    return mock.patch.object(notifications.os, "replace", side_effect=OSError(28, "No space left on device"))


class TestWatchIsOffUntilTurnedOn(MonitorCase):
    def unwatched(self, name: str) -> tuple[NotificationMonitor, list[str]]:
        """A monitor on its own data directory that records every source it touches."""
        touched: list[str] = []

        def source(label: str, answer: Any) -> Any:
            return lambda *_: (touched.append(label), answer)[1]

        monitor = NotificationMonitor(
            self.dir / name,
            self.alerts.append,
            read_dock=source("dock", [("Mail", "3")]),
            db_path=self.dir / "db",
            ax_state=source("accessibility", permissions.GRANTED),
            fda_state=source("disk", permissions.GRANTED),
            now=self.clock,
        )
        return monitor, touched

    def test_nothing_is_read_until_it_is_turned_on(self) -> None:
        monitor, touched = self.unwatched("new")
        monitor.poll_once()
        payload = monitor.panel_payload()
        self.assertIs(payload["config"]["watch"], False)
        self.assertEqual((touched, payload["apps"]), ([], []))
        monitor.update_config({"watch": True})
        monitor.poll_once()
        self.assertEqual(set(touched), {"accessibility", "disk", "dock"})
        self.assertEqual([a["app"] for a in monitor.panel_payload()["apps"]], ["Mail"])

    def test_a_config_without_the_key_is_off_and_keeps_no_content(self) -> None:
        monitor, touched = self.unwatched("old")
        path = self.dir / "old" / notifications.FILE_NAME
        path.parent.mkdir(parents=True)
        entry = {"app": "x", "count": None, "at": self.clock.t, "title": "Secret", "body": "Text"}
        path.write_text(json.dumps({"config": {"showContent": True}, "history": [entry]}))
        monitor.poll_once()
        config = monitor.panel_payload()["config"]
        self.assertEqual((config["watch"], config["showContent"]), (False, False))
        self.assertEqual((touched, monitor._history), ([], []))

    def test_content_needs_watch(self) -> None:
        monitor, _ = self.unwatched("new")
        with self.assertRaises(notifications.ConfigError) as caught:
            monitor.update_config({"showContent": True})
        self.assertEqual(caught.exception.code, "watch_off")
        self.assertIs(monitor.update_config({"watch": True, "showContent": True})["showContent"], True)

    def test_turning_it_off_stops_and_erases_even_when_not_saved(self) -> None:
        for save_fails in (False, True):
            self.monitor.update_config({"watch": True, "showContent": True})
            self.monitor._history.append(
                {"app": "x", "count": None, "at": self.clock.t, "title": "Secret", "body": "Text"}
            )
            if save_fails:
                with disk_full(), self.assertRaises(OSError):
                    self.monitor.update_config({"watch": False})
            else:
                self.monitor.update_config({"watch": False})
            config = self.monitor.panel_payload()["config"]
            self.assertEqual((config["watch"], config["showContent"]), (False, False))
            self.assertNotIn("Secret", json.dumps(self.monitor._history))
            self.dock = [("Mail", "9")]
            self.poll()
            self.assertEqual(self.apps(), {})

    def test_a_pass_that_was_running_when_it_was_turned_off_stores_nothing(self) -> None:
        def read_then_user_turns_it_off() -> list[tuple[str, str]]:
            self.monitor.update_config({"watch": False})
            return [("Mail", "3")]

        self.monitor._read_dock = read_then_user_turns_it_off
        self.poll()
        self.assertEqual(self.apps(), {})


class TestAFailedSaveIsNotSuccess(MonitorCase):
    def setUp(self) -> None:
        super().setUp()
        self.dock = [("Mail", "3")]
        self.poll()

    def test_an_owner_write_raises_and_memory_matches_the_file(self) -> None:
        before = self.monitor.panel_payload()
        writes = [
            lambda: self.monitor.set_interest("Mail", True),
            self.monitor.clear_history,
            lambda: self.monitor.update_config({"pollSec": 30}),
            lambda: self.monitor.update_config({"showContent": True}),
        ]
        for write in writes:
            with disk_full(), self.assertRaises(OSError):
                write()
            self.assertEqual(self.monitor.panel_payload(), before)
        again = self.make()
        again.load()
        self.assertEqual(again.panel_payload()["history"], before["history"])
        self.assertEqual(again.panel_payload()["apps"], before["apps"])

    def test_content_stays_off_when_turning_it_off_could_not_be_saved(self) -> None:
        self.monitor.update_config({"showContent": True})
        self.monitor._history.append(
            {"app": "x", "count": None, "at": self.clock.t, "title": "Secret", "body": "Text"}
        )
        self.monitor._save_locked()
        with disk_full(), self.assertRaises(OSError):
            self.monitor.update_config({"showContent": False, "pollSec": 30})
        config = self.monitor.panel_payload()["config"]
        self.assertEqual((config["showContent"], config["pollSec"]), (False, 5))
        self.assertNotIn("Secret", json.dumps(self.monitor._history))
        # The disk heals: the next save of any kind carries the choice to the file.
        self.dock = [("Mail", "4")]
        self.poll()
        stored = json.loads((self.dir / notifications.FILE_NAME).read_text())
        self.assertIs(stored["config"]["showContent"], False)
        self.assertNotIn("Secret", json.dumps(stored))

    def keep_content(self) -> None:
        """Content on, with one stored text in the file."""
        self.monitor.update_config({"watch": True, "showContent": True})
        self.monitor._history.append(
            {"app": "x", "count": None, "at": self.clock.t, "title": "Secret", "body": "Text"}
        )
        self.monitor._save_locked()

    def assert_off_after_a_restart(self, key: str) -> None:
        again = self.make()
        again.load()
        self.assertIs(again._config[key], False)
        self.assertIs(again._config["showContent"], False)
        self.assertNotIn("Secret", json.dumps(again._history))
        for path in (self.dir / notifications.FILE_NAME).parent.iterdir():
            self.assertNotIn("Secret", path.read_text(encoding="utf-8"))

    def test_an_unsaved_switch_off_survives_a_restart_with_no_later_save(self) -> None:
        for key in ("showContent", "watch"):
            with self.subTest(key=key):
                self.keep_content()
                with disk_full(), self.assertRaises(OSError):
                    self.monitor.update_config({key: False})
                self.assert_off_after_a_restart(key)

    def test_an_unsaved_switch_off_is_saved_once_the_disk_heals(self) -> None:
        """The old file could not be deleted either, and no count changes afterwards."""
        self.monitor.set_interest("Mail", True)
        for key in ("showContent", "watch"):
            with self.subTest(key=key):
                self.keep_content()
                stuck = mock.patch.object(notifications.os, "unlink", side_effect=OSError(30, "read-only"))
                with disk_full(), stuck, self.assertRaises(OSError):
                    self.monitor.update_config({key: False})
                self.assertIn("Secret", (self.dir / notifications.FILE_NAME).read_text(encoding="utf-8"))
                self.monitor.poll_once()
                self.assert_off_after_a_restart(key)
                # The full state is back in the file, not the switch alone.
                stored = json.loads((self.dir / notifications.FILE_NAME).read_text(encoding="utf-8"))
                self.assertIs(stored["apps"]["Mail"]["interest"], True)

    def test_stop_tries_an_owed_save_once(self) -> None:
        self.keep_content()
        stuck = mock.patch.object(notifications.os, "unlink", side_effect=OSError(30, "read-only"))
        with disk_full(), stuck, self.assertRaises(OSError):
            self.monitor.update_config({"watch": False})
        asyncio.run(self.monitor.stop())
        self.assert_off_after_a_restart("watch")

    def test_a_pass_still_running_at_stop_stores_nothing(self) -> None:
        path = self.dir / notifications.FILE_NAME
        before = path.read_text(encoding="utf-8")

        def read_while_the_app_is_disabled() -> list[tuple[str, str]]:
            asyncio.run(self.monitor.stop())
            return [("Mail", "9")]

        self.monitor._read_dock = read_while_the_app_is_disabled
        self.poll()
        self.assertEqual(self.apps()["Mail"]["count"], 3)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_leftover_temp_files_are_removed_at_load_and_when_switching_off(self) -> None:
        leftover = (self.dir / notifications.FILE_NAME).parent / ".notifications-abc.tmp"
        leftover.write_text("Secret", encoding="utf-8")
        self.make().load()
        self.assertFalse(leftover.exists())
        for key in ("showContent", "watch"):
            self.monitor.update_config({"watch": True, "showContent": True})
            leftover.write_text("Secret", encoding="utf-8")
            self.monitor.update_config({key: False})
            self.assertFalse(leftover.exists(), key)

    @unittest.skipIf(sys.platform == "win32", "a link needs a privilege on Windows")
    def test_deleting_the_old_file_never_follows_a_link(self) -> None:
        self.keep_content()
        path = self.dir / notifications.FILE_NAME
        target = self.dir / "someone-elses-file"
        target.write_text("keep", encoding="utf-8")
        path.unlink()
        os.symlink(target, path)
        with disk_full(), self.assertRaises(OSError):
            self.monitor.update_config({"watch": False})
        self.assertFalse(path.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_the_background_poll_goes_on_when_it_cannot_save(self) -> None:
        self.dock = [("Mail", "4")]
        with disk_full():
            self.poll()
        self.assertEqual(self.apps()["Mail"]["count"], 4)


class TestConfigValidation(unittest.TestCase):
    def test_accepts_the_documented_ranges(self) -> None:
        self.assertEqual(notifications.validate_config({"pollSec": 3}), {"pollSec": 3})
        self.assertEqual(notifications.validate_config({"pollSec": 60, "showContent": True})["pollSec"], 60)

    def test_rejects_out_of_range_wrong_type_and_unknown_keys(self) -> None:
        bad: list[Any] = [
            {"pollSec": 2},
            {"pollSec": 61},
            {"pollSec": "5"},
            {"pollSec": True},
            {"retentionMax": 19},
            {"retentionMax": 1001},
            {"retentionHours": 0},
            {"retentionHours": 169},
            {"showContent": "yes"},
            {"nope": 1},
            {},
            [],
            None,
        ]
        for patch in bad:
            with self.assertRaises(notifications.ConfigError, msg=repr(patch)):
                notifications.validate_config(patch)


class TestPermissionsModule(unittest.TestCase):
    def test_full_disk_access_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "db2" / "db"
            if sys.platform != "darwin":
                self.assertEqual(permissions.full_disk_access_state(db), permissions.UNKNOWN)
                return
            self.assertEqual(permissions.full_disk_access_state(db), permissions.MISSING)
            db.parent.mkdir()
            db.write_bytes(b"x")
            self.assertEqual(permissions.full_disk_access_state(db), permissions.GRANTED)

    def test_the_settings_urls_are_the_documented_panes(self) -> None:
        self.assertTrue(permissions.FDA_SETTINGS_URL.endswith("Privacy_AllFiles"))
        self.assertTrue(permissions.AX_SETTINGS_URL.endswith("Privacy_Accessibility"))
        self.assertEqual(set(permissions.SETTINGS_URLS), {"accessibility", "full_disk"})

    def test_open_settings_runs_a_fixed_argv_with_a_constant_url(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("open_settings is macOS only")
        seen: list[tuple[list[str], dict[str, Any]]] = []

        class Done:
            returncode = 0

        def run(argv: list[str], **kwargs: Any) -> Done:
            seen.append((argv, kwargs))
            return Done()

        self.assertTrue(permissions.open_settings("full_disk", run))
        argv, kwargs = seen[0]
        self.assertEqual(argv, ["/usr/bin/open", permissions.FDA_SETTINGS_URL])
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(kwargs["timeout"], 5)

    def test_open_settings_refuses_any_kind_outside_the_allowlist(self) -> None:
        calls: list[Any] = []
        for kind in ("", "other", "accessibility; ls", "x-apple.systempreferences:evil"):
            self.assertFalse(permissions.open_settings(kind, lambda *a, **k: calls.append(a)))
        self.assertEqual(calls, [])

    def test_the_prompt_is_not_shown_off_macos_or_without_the_need(self) -> None:
        permissions.reset_for_tests()
        if sys.platform != "darwin":
            self.assertFalse(permissions.request_accessibility())
        self.assertFalse(permissions.was_prompted() and sys.platform != "darwin")


class TestReviewFixes(MonitorCase):
    """A1 (content race), A2 (source namespaces), A3 (save only on change), A4 ("99+")."""

    def test_a1_content_turned_off_during_a_read_is_not_stored(self) -> None:
        blob = plist_blob("Secret", "Text")
        build_db(self.dir / "db", [(1, 1, 5.0, blob)])
        self.fda = permissions.GRANTED
        self.monitor.update_config({"showContent": True})
        self.poll()  # sets the watermark
        conn = sqlite3.connect(self.dir / "db")
        conn.execute("INSERT INTO record (rec_id, app_id, data, delivered_date) VALUES (2, 1, ?, 9.0)", (blob,))
        conn.commit()
        conn.close()
        real = notif_db.read_new_records

        def read_then_user_turns_content_off(*args: Any, **kwargs: Any) -> Any:
            result = real(*args, **kwargs)
            self.monitor.update_config({"showContent": False})  # between the read and the append
            return result

        notif_db.read_new_records = read_then_user_turns_content_off  # type: ignore[assignment]
        self.addCleanup(setattr, notif_db, "read_new_records", real)
        self.poll()
        self.assertTrue(all(h.get("title") is None and h.get("body") is None for h in self.monitor._history))
        stored = json.loads((self.dir / notifications.FILE_NAME).read_text())
        self.assertNotIn("Secret", json.dumps(stored))

    def test_a1_content_turned_off_during_the_first_read_leaves_no_mark(self) -> None:
        blob = plist_blob("Secret", "Text")
        build_db(self.dir / "db", [(1, 1, 5.0, blob)])
        self.fda = permissions.GRANTED
        self.monitor.update_config({"showContent": True})
        real = notif_db.max_record_id

        def read_then_user_turns_content_off(conn: sqlite3.Connection) -> int:
            newest = real(conn)
            self.monitor.update_config({"showContent": False})
            return newest

        notif_db.max_record_id = read_then_user_turns_content_off  # type: ignore[assignment]
        self.addCleanup(setattr, notif_db, "max_record_id", real)
        self.poll()
        notif_db.max_record_id = real  # type: ignore[assignment]
        conn = sqlite3.connect(self.dir / "db")
        conn.execute("INSERT INTO record (rec_id, app_id, data, delivered_date) VALUES (2, 1, ?, 9.0)", (blob,))
        conn.commit()
        conn.close()
        self.monitor.update_config({"showContent": True})
        self.poll()  # a first read again: only sets the mark
        self.poll()
        self.assertEqual(self.monitor._last_rec_id, 2)
        self.assertEqual(self.monitor._history, [])

    def test_a2_switching_source_does_not_fake_drops_rises_or_alerts(self) -> None:
        build_db(self.dir / "db")  # com.apple.mail badge 4
        self.dock = [("Mail", "3")]
        self.poll()
        self.monitor.set_interest("Mail", True)
        self.monitor.update_config({"showContent": True})
        before = len(self.monitor.panel_payload()["history"])
        self.ax, self.fda = permissions.MISSING, permissions.GRANTED  # Dock source lost
        self.poll()
        self.ax = permissions.GRANTED  # and back
        self.poll()
        self.assertEqual(self.apps()["Mail"]["count"], 3)
        self.assertEqual(self.alerts, [])
        # Only the db-sourced row was added by the switch; the Dock row never moved.
        history = self.monitor.panel_payload()["history"]
        self.assertEqual([h["app"] for h in history if h["app"] == "Mail"], ["Mail"])
        self.assertEqual(len(history) - before, 1)

    def test_the_list_holds_only_apps_of_the_source_that_answers(self) -> None:
        build_db(self.dir / "db")
        self.monitor.update_config({"showContent": True})
        self.ax, self.fda = permissions.MISSING, permissions.GRANTED
        self.poll()
        self.assertEqual(list(self.apps()), ["com.apple.mail"])
        self.ax, self.dock = permissions.GRANTED, [("Mail", "3")]
        self.poll()
        self.assertEqual(list(self.apps()), ["Mail"])

    def test_a2_a_db_row_with_an_empty_name_is_never_created(self) -> None:
        conn = sqlite3.connect(self.dir / "db")
        conn.executescript(
            "CREATE TABLE app (app_id INTEGER, identifier VARCHAR, badge INTEGER);"
            "CREATE TABLE record (rec_id INTEGER, app_id INTEGER, data BLOB, delivered_date REAL);"
            "INSERT INTO app VALUES (1, char(1, 2), 5), (2, 'com.ok.app', 2);"
        )
        conn.commit()
        conn.close()
        self.monitor.update_config({"showContent": True})
        self.ax, self.fda = permissions.MISSING, permissions.GRANTED
        self.poll()
        self.assertEqual(list(self.apps()), ["com.ok.app"])

    def test_a3_nothing_changed_means_nothing_is_written(self) -> None:
        self.dock = [("Mail", "3")]
        self.poll()
        saves: list[int] = []
        original = self.monitor._save_locked
        self.monitor._save_locked = lambda: (saves.append(1), original())[1]  # type: ignore[method-assign]
        self.poll()
        self.poll()
        self.assertEqual(saves, [])
        self.dock = [("Mail", "4")]
        self.poll()
        self.assertEqual(saves, [1])

    def test_a4_99_plus_is_99_with_a_flag_and_is_not_a_drop(self) -> None:
        self.dock = [("Mail", "99")]
        self.poll()
        self.monitor.set_interest("Mail", True)
        self.dock = [("Mail", "99+")]
        self.poll()
        mail = self.apps()["Mail"]
        self.assertEqual((mail["count"], mail["plus"]), (99, True))
        self.assertEqual(self.alerts, [])
        self.dock = [("Mail", "100")]
        self.poll(60)
        self.assertEqual(self.alerts, ["Mail: 100"])


class TestNoShellAnywhere(unittest.TestCase):
    def test_the_new_modules_never_use_a_shell_or_osascript(self) -> None:
        for name in ("dock_ax", "notif_db", "permissions", "notifications"):
            text = (APP_ROOT / "backend" / f"{name}.py").read_text(encoding="utf-8")
            code = "\n".join(
                line for line in text.splitlines() if not line.lstrip().startswith(("#", '"', "'"))
            )
            self.assertNotIn("shell=True", code, name)
            self.assertNotIn("os.system", code, name)
            self.assertNotIn("osascript", code.replace("No ``osascript``", ""), name)


if __name__ == "__main__":
    unittest.main()

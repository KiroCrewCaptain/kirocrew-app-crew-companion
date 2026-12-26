"""the notifications routes: owner gate, closed schemas, answers.

Runs with ``unittest`` (``python3 -m unittest tests.test_notification_routes``) or pytest.
The monitor gets fake readers; the real Dock, database and permissions are never touched
and the native Accessibility dialog is never requested.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

TESTS = Path(__file__).resolve().parent
APP_ROOT = TESTS.parent
for entry in (str(APP_ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from fakehost import OWNER, TEAMMATE, FakeCtx  # noqa: E402

from backend import dock_ax, hooks, notifications, permissions, routes, runtime  # noqa: E402
from backend.notifications import NotificationMonitor  # noqa: E402
from backend.store import CompanionStore  # noqa: E402

BASE = "/api/apps/crew-companion"
NON_OWNER = "someone-else"


class RouteCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        data = Path(self._tmp.name)
        self.store = CompanionStore(data)
        self.store.load()
        self.dock = [("Mail", "2")]
        self.monitor = NotificationMonitor(
            data,
            self.store.queue_external,
            self.store.drop_mac_lines,
            read_dock=lambda: list(self.dock),
            db_path=data / "db",
            ax_state=lambda: permissions.GRANTED,
            fda_state=lambda _p: permissions.MISSING,
        )
        self.monitor.update_config({"watch": True})
        runtime.store, runtime.notifier = self.store, self.monitor
        self.addCleanup(self._reset)

        @web.middleware
        async def identity(request: web.Request, handler: Any) -> web.StreamResponse:
            request["user"] = request.headers.get("X-Test-User", OWNER)
            request["app"] = request.headers.get("X-Test-App", "")
            return await handler(request)

        self.ctx = ctx = FakeCtx(data_dir=data)
        app = web.Application(middlewares=[identity])
        for route in routes.register_routes(ctx):

            async def dispatch(request: web.Request, _h: Any = route.handler) -> web.StreamResponse:
                return await _h(request, ctx)

            app.router.add_route(route.method, BASE + route.path, dispatch)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _reset(self) -> None:
        runtime.store = None
        runtime.notifier = None

    async def post(self, path: str, body: Any = None, user: str = OWNER) -> tuple[int, Any]:
        r = await self.client.post(BASE + path, json=body, headers={"X-Test-User": user})
        return r.status, await r.json()


class TestReads(RouteCase):
    async def test_get_returns_permissions_sources_config_and_apps(self) -> None:
        self.monitor.poll_once()
        r = await self.client.get(f"{BASE}/notifications")
        body = await r.json()
        self.assertEqual(r.status, 200)
        self.assertEqual(
            set(body), {"supported", "permissions", "source", "config", "apps", "history"}
        )
        self.assertEqual(body["permissions"]["accessibility"], permissions.GRANTED)
        self.assertEqual(body["permissions"]["fullDiskAccess"], permissions.MISSING)
        self.assertEqual(body["apps"][0]["app"], "Mail")

    async def test_b1_the_whole_answer_goes_to_the_owner_only(self) -> None:
        self.monitor._config["showContent"] = True
        self.monitor._history.append(
            {"app": "Mail", "count": None, "at": 1.0, "title": "Secret title", "body": "Secret body"}
        )
        as_owner = await (await self.client.get(f"{BASE}/notifications")).json()
        self.assertEqual(as_owner["history"][0]["title"], "Secret title")
        self.assertEqual(as_owner["history"][0]["body"], "Secret body")
        r = await self.client.get(f"{BASE}/notifications", headers={"X-Test-User": NON_OWNER})
        self.assertEqual(r.status, 403)
        self.assertEqual(await r.json(), {"error": "owner authorization required", "code": "owner_only"})

    async def test_503_before_the_monitor_exists(self) -> None:
        runtime.notifier = None
        r = await self.client.get(f"{BASE}/notifications")
        self.assertEqual(r.status, 503)
        self.assertEqual((await r.json())["code"], "monitor_not_started")


CARD_ROUTES: list[tuple[str, str, Any]] = [
    ("GET", "/notifications", None),
    ("POST", "/notifications/interest", {"app": "Mail", "interest": True}),
    ("POST", "/notifications/clear", {"what": "history"}),
    ("POST", "/notifications/config", {"pollSec": 10}),
    ("POST", "/permissions/request-accessibility", {}),
    ("POST", "/permissions/open-settings", {"kind": "accessibility"}),
]


class TestOwnerGate(RouteCase):
    async def answers(self, **headers: str) -> set[tuple[int, Any]]:
        """Status and code of every route of the card, for one caller."""
        self.monitor.poll_once()
        out = set()
        with mock.patch.object(permissions, "request_accessibility", return_value=True), \
                mock.patch.object(permissions, "open_settings", return_value=True):
            for method, path, body in CARD_ROUTES:
                r = await self.client.request(method, BASE + path, json=body, headers=headers)
                out.add((r.status, (await r.json()).get("code")))
        return out

    async def test_the_card_is_for_this_computers_owner_alone(self) -> None:
        self.assertEqual(await self.answers(**{"X-Test-User": OWNER}), {(200, None)})
        refused = {(403, "owner_only")}
        self.assertEqual(await self.answers(**{"X-Test-User": TEAMMATE}), refused)
        self.assertEqual(await self.answers(**{"X-Test-User": NON_OWNER}), refused)
        self.assertEqual(
            await self.answers(**{"X-Test-User": OWNER, "X-Test-App": "crew-companion"}), refused
        )

    async def test_a_teammate_still_changes_the_rest_of_the_app(self) -> None:
        status, _ = await self.post("/reminders/config", {"roamEnabled": True}, user=TEAMMATE)
        self.assertEqual(status, 200)

    async def test_an_older_gateway_has_no_card_for_anybody(self) -> None:
        self.ctx.sdk_level = 114
        self.assertEqual(await self.answers(**{"X-Test-User": OWNER}), {(403, "owner_only")})
        self.store.queue_external("Mail: 2")
        r = await self.client.get(f"{BASE}/pending?since=0")
        self.assertEqual((await r.json())["fires"], [])

    async def test_the_monitor_is_built_only_where_the_card_is(self) -> None:
        for level, built in ((114, False), (115, True)):
            hooks._reset_for_tests()
            with tempfile.TemporaryDirectory() as tmp:
                ctx = FakeCtx(data_dir=Path(tmp), sdk_level=level)
                with mock.patch.object(NotificationMonitor, "start") as start:
                    await hooks.on_startup(ctx)
                    self.assertEqual(runtime.notifier is not None, built, level)
                    self.assertEqual(start.called, built, level)
                    await hooks.on_shutdown(ctx)
        hooks._reset_for_tests()


class TestAFailedSave(RouteCase):
    async def test_every_write_the_disk_refused_answers_503(self) -> None:
        self.monitor.poll_once()
        for path, body in [
            ("/notifications/interest", {"app": "Mail", "interest": True}),
            ("/notifications/clear", {"what": "history"}),
            ("/notifications/config", {"showContent": False}),
        ]:
            with mock.patch.object(notifications.os, "replace", side_effect=OSError(28, "full")):
                status, answer = await self.post(path, body)
            self.assertEqual((status, answer["code"]), (503, "store_write_failed"), path)


class TestClosedSchemas(RouteCase):
    async def test_interest_rejects_bad_bodies(self) -> None:
        self.monitor.poll_once()
        cases: list[tuple[Any, str]] = [
            ({"app": "Mail", "interest": True, "extra": 1}, "unknown_keys"),
            ({"interest": True}, "app_required"),
            ({"app": "", "interest": True}, "app_required"),
            ({"app": "x" * 81, "interest": True}, "app_required"),
            ({"app": "Mail", "interest": "yes"}, "invalid_interest"),
            ({"app": "Mail"}, "invalid_interest"),
            ([], "invalid_body"),
        ]
        for body, code in cases:
            status, answer = await self.post("/notifications/interest", body)
            self.assertEqual((status, answer["code"]), (400, code), repr(body))

    async def test_interest_on_an_unseen_app_is_404(self) -> None:
        status, answer = await self.post("/notifications/interest", {"app": "Ghost", "interest": True})
        self.assertEqual((status, answer["code"]), (404, "app_not_found"))

    async def test_interest_is_stored_and_drives_a_bubble(self) -> None:
        self.monitor.poll_once()
        status, _ = await self.post("/notifications/interest", {"app": "Mail", "interest": True})
        self.assertEqual(status, 200)
        self.dock = [("Mail", "5")]
        self.monitor.poll_once()
        fires = self.store.drain(0)["fires"]
        self.assertEqual([(f["kind"], f["text"]) for f in fires], [("macapp", "Mail: 5")])

    async def test_clear_rejects_bad_targets_and_extra_keys(self) -> None:
        for body, code in [
            ({}, "invalid_target"),
            ({"what": "everything"}, "invalid_target"),
            ({"what": "read"}, "invalid_target"),
            ({"what": "history", "x": 1}, "unknown_keys"),
        ]:
            status, answer = await self.post("/notifications/clear", body)
            self.assertEqual((status, answer["code"]), (400, code), repr(body))
        status, _ = await self.post("/notifications/clear", {"what": "history"})
        self.assertEqual(status, 200)

    async def test_config_rejects_unknown_keys_and_out_of_range_values(self) -> None:
        for body, code in [
            ({"pollSec": 2}, "invalid_config"),
            ({"pollSec": "5"}, "invalid_config"),
            ({"showContent": 1}, "invalid_config"),
            ({"bogus": 1}, "unknown_keys"),
            ({}, "config_required"),
        ]:
            status, answer = await self.post("/notifications/config", body)
            self.assertEqual((status, answer["code"]), (400, code), repr(body))

    async def test_config_accepts_a_valid_patch(self) -> None:
        status, answer = await self.post("/notifications/config", {"pollSec": 10, "showContent": True})
        self.assertEqual(status, 200)
        self.assertEqual(answer["config"]["pollSec"], 10)
        self.assertTrue(answer["config"]["showContent"])

    async def test_request_accessibility_takes_no_fields(self) -> None:
        status, answer = await self.post("/permissions/request-accessibility", {"kind": "x"})
        self.assertEqual((status, answer["code"]), (400, "unknown_keys"))


class TestWatchOff(RouteCase):
    async def test_no_route_loads_a_system_library(self) -> None:
        # The real permission checks, over a loader that must not be reached.
        runtime.notifier = NotificationMonitor(Path(self._tmp.name) / "off", self.store.queue_external)
        with mock.patch.object(dock_ax, "load_libraries") as load:
            r = await self.client.get(f"{BASE}/notifications")
            self.assertEqual((r.status, (await r.json())["config"]["watch"]), (200, False))
            status, answer = await self.post("/permissions/request-accessibility", {})
            self.assertEqual((status, answer["code"]), (409, "watch_off"))
            status, answer = await self.post("/notifications/config", {"showContent": True})
            self.assertEqual((status, answer["code"]), (400, "watch_off"))
        load.assert_not_called()


class TestOpenSettings(RouteCase):
    async def test_rejects_unknown_kinds_and_extra_keys_without_running_anything(self) -> None:
        for body, code in [
            ({}, "invalid_kind"),
            ({"kind": "https://evil"}, "invalid_kind"),
            ({"kind": "accessibility; ls"}, "invalid_kind"),
            ({"kind": "full_disk", "url": "x"}, "unknown_keys"),
        ]:
            status, answer = await self.post("/permissions/open-settings", body)
            self.assertEqual((status, answer["code"]), (400, code), repr(body))

    async def test_an_allowed_kind_calls_open_settings_with_that_kind_only(self) -> None:
        seen: list[str] = []
        original = permissions.open_settings
        permissions.open_settings = lambda kind, *a, **k: (seen.append(kind), True)[1]  # type: ignore[assignment]
        self.addCleanup(setattr, permissions, "open_settings", original)
        status, answer = await self.post("/permissions/open-settings", {"kind": "full_disk"})
        self.assertEqual((status, answer), (200, {"ok": True, "opened": True}))
        self.assertEqual(seen, ["full_disk"])


class TestQueueExternal(unittest.TestCase):
    def test_the_fire_is_bounded_and_uses_the_existing_queue_and_doorbell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rang: list[bool] = []
            store = CompanionStore(Path(tmp), on_fire=lambda: rang.append(True))
            store.load()
            store.queue_external("x" * 1000)
            fire = store.drain(0)["fires"][0]
            self.assertEqual(fire["kind"], "macapp")
            self.assertEqual(len(fire["text"]), 200)
            self.assertEqual(rang, [True])


class TestWaitingMacLines(RouteCase):
    """At most one line per app waits, and only while it is true."""

    def texts(self, since: int = 0) -> list[str]:
        return [f["text"] for f in self.store.drain(since)["fires"]]

    def test_rising_counts_leave_the_newest_line_of_each_app(self) -> None:
        self.store.queue_external("tea", kind="reminder")
        for count in range(1, 11):
            self.store.queue_external(f"Mail: {count}")
            if count == 5:
                self.store.queue_external("Slack: 1")
                self.store.queue_external("panel", kind="command")
        self.assertEqual(self.texts(), ["tea", "Slack: 1", "panel", "Mail: 10"])
        self.assertEqual(self.store.drain(0)["cursor"], 13)

    def test_a_line_goes_when_its_count_falls_to_zero_or_watch_goes_off(self) -> None:
        self.dock = [("Mail", "1"), ("Slack", "1")]
        self.monitor.poll_once()
        self.store.queue_external("tea", kind="reminder")
        for app in ("Mail", "Slack"):
            self.monitor.set_interest(app, True)
        self.dock = [("Mail", "2"), ("Slack", "2")]
        self.monitor.poll_once()
        self.assertEqual(sorted(self.texts()), ["Mail: 2", "Slack: 2", "tea"])
        self.dock = [("Slack", "2")]
        self.monitor.poll_once()
        self.assertEqual(self.texts(), ["tea", "Slack: 2"])
        self.monitor.update_config({"watch": False})
        self.assertEqual(self.texts(), ["tea"])

    def test_a_line_kept_over_a_restart_is_still_replaced(self) -> None:
        self.store.queue_external("Mail: 1")
        self.store.stop()
        again = CompanionStore(Path(self._tmp.name))
        again.load()
        again.queue_external("Mail: 2")
        self.assertEqual([f["text"] for f in again.drain(0)["fires"]], ["Mail: 2"])


if __name__ == "__main__":
    unittest.main()

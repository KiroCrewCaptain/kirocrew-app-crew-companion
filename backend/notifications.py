"""The macOS notifications monitor behind the panel.

Standard library only.

It does nothing until the user turns ``watch`` on: no source is read, no permission is
checked and no system library is loaded. A native fault in ``dock_ax`` would end the
gateway, so only a person's own choice starts it.

While ``watch`` is on it polls two sources and keeps, per app, a count, a last-change
time and an ``interest`` flag the user sets:

- source A, the Dock badges (``dock_ax``, Accessibility permission);
- source B, Notification Center's database (``notif_db``, Full Disk Access). B is OFF
  by default. When the user turns on "show content" it also records the title and
  body of new notifications (trimmed), and B's per-app badge counts stand in for A
  when A is not available. While it is off the database is never opened.
  Assumption: apps are named by their Dock title under A and by their bundle id under
  B, so the two namespaces are not merged.

Only apps with ``interest`` raise a bubble, through ``CompanionStore.queue_external``,
at most once per app every 30 s and only when the count went up. The bubble says the
app name and the count, never the content.

Privacy: nothing here logs an app name, a count or any notification text. Errors are
logged as their class name only. Nothing is sent anywhere. History lives in
``notifications/`` in the app's data directory (mode 0600), 200 entries / 72 h
by default, and turning content or ``watch`` off erases the stored content.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import dock_ax, notif_db, permissions

logger = logging.getLogger(__name__)

#: In a directory of its own, which ``credentialMasks`` in app.json hides whole from
#: agents: a mask on the file alone would miss the temp file and end at each rename.
FILE_NAME = "notifications/notifications.json"
ALERT_GAP_SECONDS = 30.0
POLL_RANGE = (3, 60)
RETENTION_MAX_RANGE = (20, 1000)
RETENTION_HOURS_RANGE = (1, 168)
DEFAULTS: dict[str, Any] = {
    "watch": False,
    "pollSec": 5,
    "retentionMax": 200,
    "retentionHours": 72,
    "showContent": False,
}
_MAX_APPS = 300
_PANEL_HISTORY = 100

DOCK_OK = "ok"
DOCK_DENIED = "ax_denied"
DOCK_UNAVAILABLE = "unavailable"
DOCK_ERROR = "error"
DB_OFF = "off"
DB_OK = "ok"
DB_FDA_MISSING = "fda_missing"
DB_SCHEMA = "schema_mismatch"
DB_ERROR = "error"


class ConfigError(ValueError):
    """A config patch the closed schema rejects. ``code`` is machine-readable."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _in_range(value: Any, bounds: tuple[int, int]) -> bool:
    return (
        isinstance(value, int) and not isinstance(value, bool) and bounds[0] <= value <= bounds[1]
    )


def validate_config(patch: Any) -> dict[str, Any]:
    """The accepted subset of a config patch; unknown keys and bad values are refused."""
    if not isinstance(patch, dict) or not patch:
        raise ConfigError("a config object is required", "config_required")
    unknown = set(patch) - set(DEFAULTS)
    if unknown:
        raise ConfigError("unknown config keys", "unknown_keys")
    ranges = {
        "pollSec": POLL_RANGE,
        "retentionMax": RETENTION_MAX_RANGE,
        "retentionHours": RETENTION_HOURS_RANGE,
    }
    for key, value in patch.items():
        if key in ("watch", "showContent"):
            if not isinstance(value, bool):
                raise ConfigError(f"{key} must be a boolean", "invalid_config")
        elif not _in_range(value, ranges[key]):
            raise ConfigError(f"{key} is out of range", "invalid_config")
    return dict(patch)


def _clean_app(name: Any) -> str:
    return dock_ax.clean_name(name) if isinstance(name, str) else ""


class NotificationMonitor:
    """Polls the sources, keeps the per-app state and history, raises bubbles."""

    def __init__(
        self,
        data_dir: Path,
        queue_external: Callable[[str], None],
        drop_lines: Callable[[str | None], None] = lambda app: None,
        *,
        read_dock: Callable[[], list[tuple[str, str]]] = dock_ax.read_dock_badges,
        db_path: Path = notif_db.DB_PATH,
        ax_state: Callable[[], str] = permissions.accessibility_state,
        fda_state: Callable[[Path], str] = permissions.full_disk_access_state,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._path = Path(data_dir) / FILE_NAME
        self._queue = queue_external
        self._drop_lines = drop_lines
        self._read_dock = read_dock
        self._db_path = db_path
        self._ax_state = ax_state
        self._fda_state = fda_state
        self._now = now
        self._lock = threading.RLock()
        self._config: dict[str, Any] = dict(DEFAULTS)
        self._apps: dict[str, dict[str, Any]] = {}
        self._history: list[dict[str, Any]] = []
        self._last_rec_id: int | None = None
        self._status = {"dock": DOCK_UNAVAILABLE, "db": DB_OFF}
        self._perms = {"accessibility": permissions.UNKNOWN, "fullDiskAccess": permissions.UNKNOWN}
        self._task: asyncio.Task[None] | None = None
        self._loaded = False
        #: Memory is ahead of the file: the next tick of the poll loop saves the full state,
        #: whether or not a count changed. The loop also ticks while ``watch`` is off, where
        #: this is all it does. :meth:`stop` tries once too, and so does the next write.
        self._save_owed = False
        #: Set by :meth:`stop`: a pass still running in its thread stores nothing more.
        self._stopped = False

    # ── persistence ─────────────────────────────────────────────────────────

    def load(self) -> None:
        """Read the file; a missing or unreadable one starts empty."""
        with self._lock:
            self._loaded = True
            self._remove_leftovers_locked()
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if not isinstance(raw, dict):
                return
            cfg = raw.get("config")
            if isinstance(cfg, dict):
                try:
                    self._config.update(validate_config(cfg))
                except ConfigError:
                    pass
            apps = raw.get("apps")
            if isinstance(apps, dict):
                for name, rec in list(apps.items())[:_MAX_APPS]:
                    if isinstance(name, str) and isinstance(rec, dict):
                        self._apps[name] = _app_from_dict(rec)
            hist = raw.get("history")
            if isinstance(hist, list):
                self._history = [h for h in hist if _history_ok(h)][-RETENTION_MAX_RANGE[1]:]
            last = raw.get("lastRecId")
            self._last_rec_id = last if isinstance(last, int) and not isinstance(last, bool) else None
            self._settle_off_locked()

    def _save_locked(self) -> None:
        payload = {
            "config": self._config,
            "apps": self._apps,
            "history": self._history,
            "lastRecId": self._last_rec_id,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".notifications-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._path)
        except OSError:
            _unlink_quietly(tmp)
            raise
        self._save_owed = False
        if not self._config["showContent"]:
            self._remove_leftovers_locked()

    def _remove_leftovers_locked(self) -> None:
        """Delete temp files an interrupted save left: they can hold notification text."""
        if self._path.parent.is_symlink():
            return
        try:
            leftovers = list(self._path.parent.glob(".notifications-*.tmp"))
        except OSError:
            return
        for path in leftovers:
            _unlink_quietly(path)

    def _discard_file_locked(self) -> None:
        """Delete the file a switch-off could not replace, so a restart cannot undo it: no
        file means the defaults, and both switches are off there. The interest marks and
        counts go with it until the owed save. A link is removed, never followed."""
        if not self._path.parent.is_symlink():
            _unlink_quietly(self._path)
        self._remove_leftovers_locked()

    # ── the poll ────────────────────────────────────────────────────────────

    def refresh_permissions(self) -> dict[str, str]:
        """Re-check both permissions (cheap) and remember the answer."""
        perms = {
            "accessibility": self._ax_state(),
            "fullDiskAccess": self._fda_state(self._db_path),
        }
        with self._lock:
            self._perms = perms
        return perms

    def poll_once(self) -> None:
        """One pass over the sources. Blocking: call it from a thread."""
        if not self._loaded:
            self.load()
        with self._lock:
            if self._stopped:
                return
            if self._save_owed:
                self._try_save_locked()
        if not self.watching:
            return
        perms = self.refresh_permissions()
        counts: dict[str, int] = {}
        plus: set[str] = set()
        dock = self._poll_dock(perms, counts, plus)
        use_badges = dock != DOCK_OK
        db, content_changed = self._poll_db(perms, counts, use_badges=use_badges)
        # The Dock names apps by title and the database by bundle id. Each app row
        # remembers which source it came from, and a pass only updates rows of the
        # source that answered, so a switch of source never reads as a drop or a rise.
        source = "dock" if dock == DOCK_OK else "db" if use_badges and db == DB_OK else None
        with self._lock:
            if not self.watching or self._stopped:  # turned off during this pass
                return
            self._status = {"dock": dock, "db": db}
            changed = content_changed
            if source is not None:
                changed = self._apply_counts(counts, plus, source) or changed
            changed = self._trim_locked() or changed
            if changed:
                self._try_save_locked()

    def _poll_dock(self, perms: dict[str, str], counts: dict[str, int], plus: set[str]) -> str:
        if perms["accessibility"] != permissions.GRANTED:
            return DOCK_DENIED if perms["accessibility"] == permissions.MISSING else DOCK_UNAVAILABLE
        try:
            for title, label in self._read_dock():
                name, badge = _clean_app(title), dock_ax.parse_badge(label)
                if name and badge is not None:
                    counts[name] = counts.get(name, 0) + badge[0]
                    if badge[1]:
                        plus.add(name)
        except dock_ax.AxDenied:
            return DOCK_DENIED
        except dock_ax.AxUnavailable:
            return DOCK_UNAVAILABLE
        except Exception as exc:  # noqa: BLE001 — a source failure must not stop the loop
            logger.warning("crew-companion: dock source failed (%s)", type(exc).__name__)
            return DOCK_ERROR
        return DOCK_OK

    def _poll_db(
        self, perms: dict[str, str], counts: dict[str, int], *, use_badges: bool
    ) -> tuple[str, bool]:
        """``(status, history_changed)``."""
        with self._lock:
            with_content = bool(self._config["showContent"])
        if not with_content:
            return DB_OFF, False
        if perms["fullDiskAccess"] != permissions.GRANTED:
            return DB_FDA_MISSING, False
        changed = False
        try:
            conn = notif_db.open_readonly(self._db_path)
            try:
                notif_db.check_schema(conn)
                if use_badges:
                    for ident, badge in notif_db.read_app_badges(conn):
                        name = _clean_app(ident)
                        if name:  # never a row without a label
                            counts[name] = badge
                changed = self._ingest_records(conn)
            finally:
                conn.close()
        except notif_db.SchemaMismatch:
            return DB_SCHEMA, changed
        except notif_db.SourceUnavailable:
            return DB_FDA_MISSING, changed
        except Exception as exc:  # noqa: BLE001
            logger.warning("crew-companion: notification db source failed (%s)", type(exc).__name__)
            return DB_ERROR, changed
        return DB_OK, changed

    def _ingest_records(self, conn: Any) -> bool:
        """Append new records; True when anything was stored."""
        with self._lock:
            last = self._last_rec_id
        if last is None:
            # First read: start from now, never back-fill what was already delivered.
            newest = notif_db.max_record_id(conn)
            with self._lock:
                # Turned off during the read: keep the cleared mark, or turning it on
                # later would read in what arrived while it was off.
                if not self._config["showContent"] or self._stopped:
                    return False
                self._last_rec_id = newest
            return True
        records, _skipped = notif_db.read_new_records(conn, last, with_content=True)
        with self._lock:
            # The user may have turned content off while the rows were being read;
            # their choice wins, so nothing is appended after update_config erased it.
            if not self._config["showContent"] or self._stopped:
                return False
            for rec in records:
                self._last_rec_id = max(self._last_rec_id or 0, rec.rec_id)
                self._history.append(
                    {
                        "app": _clean_app(rec.identifier),
                        "count": None,
                        "at": rec.delivered_at,
                        "title": rec.title,
                        "body": rec.body,
                    }
                )
            return bool(records)

    def _apply_counts(self, counts: dict[str, int], plus: set[str], source: str) -> bool:
        """Per-app change detection for one source. The caller holds the lock.

        Returns True when anything changed (so the caller saves only then).
        """
        now = self._now()
        changed = False
        for name in set(counts) | {n for n, a in self._apps.items() if a["src"] == source}:
            new = counts.get(name, 0)
            app = self._apps.get(name)
            if app is None:
                if len(self._apps) >= _MAX_APPS:
                    continue
                app = self._apps[name] = _app_from_dict({"src": source})
                changed = True
            elif app["src"] != source:
                continue
            is_plus = name in plus
            if is_plus != app["plus"]:
                app["plus"] = is_plus
                changed = True
            old = app["count"]
            if new == old:
                continue
            changed = True
            app["count"] = new
            app["lastChange"] = now
            if new == 0:
                self._drop_lines(name)
            if new < app["seen"]:
                app["seen"] = new
            self._history.append({"app": name, "count": new, "at": now, "title": None, "body": None})
            if app["interest"] and new > old and now - app["lastAlert"] >= ALERT_GAP_SECONDS:
                app["lastAlert"] = now
                self._raise_bubble(name, new)
        return changed

    def _raise_bubble(self, name: str, count: int) -> None:
        try:
            self._queue(f"{name}: {count}")
        except Exception as exc:  # noqa: BLE001 — a bubble failure must not stop the poll
            logger.warning("crew-companion: could not queue a bubble (%s)", type(exc).__name__)

    def _trim_locked(self) -> bool:
        """Apply the retention limits; True when something was dropped."""
        cutoff = self._now() - self._config["retentionHours"] * 3600
        kept = [h for h in self._history if h["at"] >= cutoff]
        kept = kept[-self._config["retentionMax"]:]
        dropped = len(kept) != len(self._history)
        self._history = kept
        return dropped

    def _snapshot_locked(self) -> tuple[Any, ...]:
        """What an owner write puts back when it cannot be saved."""
        apps = {name: dict(rec) for name, rec in self._apps.items()}
        return dict(self._config), apps, list(self._history), self._last_rec_id

    def _save_or_restore_locked(self, before: tuple[Any, ...]) -> None:
        """Save an owner write; on failure restore *before* and raise the ``OSError``,
        which the route wrapper answers with 503 ``store_write_failed``."""
        try:
            self._save_locked()
        except OSError:
            self._config, self._apps, self._history, self._last_rec_id = before
            raise

    def _settle_off_locked(self) -> None:
        """Content needs ``watch``, and none is kept while it is off; nor is a bubble
        that still waits."""
        if not self._config["watch"]:
            self._config["showContent"] = False
            self._drop_lines(None)
        if self._config["showContent"]:
            return
        kept = [h for h in self._history if h.get("count") is not None]
        self._history = [{**h, "title": None, "body": None} for h in kept]
        self._last_rec_id = None

    def _try_save_locked(self) -> None:
        """The background save: a failure is logged and stays owed."""
        try:
            self._save_locked()
        except OSError as exc:
            self._save_owed = True
            logger.warning("crew-companion: notifications not saved (%s)", type(exc).__name__)

    # ── what the routes use ─────────────────────────────────────────────────

    @property
    def watching(self) -> bool:
        """Whether the user turned the monitor on."""
        return bool(self._config["watch"])

    def panel_payload(self) -> dict[str, Any]:
        """Everything the panel draws, for the owner. Re-checks the permissions first,
        but only while watching: the check loads the system libraries.

        ``title``/``body`` are included only while the user has content on.
        """
        unread = {"accessibility": permissions.UNKNOWN, "fullDiskAccess": permissions.UNKNOWN}
        perms = self.refresh_permissions() if self.watching else unread
        with self._lock:
            show = bool(self._config["showContent"])
            apps = sorted(self._apps.items(), key=lambda kv: -kv[1]["lastChange"])
            history = [_history_view(h, show) for h in reversed(self._history[-_PANEL_HISTORY:])]
            return {
                "permissions": {
                    **perms,
                    "prompted": permissions.was_prompted(),
                },
                "source": dict(self._status),
                "config": dict(self._config),
                "apps": [_app_view(name, rec) for name, rec in apps],
                "history": history,
            }

    def set_interest(self, app: str, interest: bool) -> bool:
        """Set the flag for a known app; False when the app has not been seen."""
        with self._lock:
            rec = self._apps.get(app)
            if rec is None:
                return False
            before = self._snapshot_locked()
            rec["interest"] = interest
            self._save_or_restore_locked(before)
            return True

    def clear(self, what: str) -> None:
        """``history`` empties the history; ``read`` marks every current count as seen."""
        with self._lock:
            before = self._snapshot_locked()
            if what == "history":
                self._history = []
            elif what == "read":
                for rec in self._apps.values():
                    rec["seen"] = rec["count"]
            self._save_or_restore_locked(before)

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Apply a validated patch. Turning content or ``watch`` off erases stored content,
        and holds even when it could not be saved: the old file is deleted instead, the
        save stays owed and the error is still raised."""
        clean = validate_config(patch)
        with self._lock:
            if clean.get("showContent") and not clean.get("watch", self._config["watch"]):
                raise ConfigError("showContent needs watch", "watch_off")
            before = self._snapshot_locked()
            self._config.update(clean)
            self._settle_off_locked()
            self._trim_locked()
            try:
                self._save_or_restore_locked(before)
            except OSError:
                off = {key: False for key in ("watch", "showContent") if clean.get(key) is False}
                if off:
                    self._config.update(off)
                    self._settle_off_locked()
                    self._save_owed = True
                    self._discard_file_locked()
                raise
            return dict(self._config)

    # ── lifecycle ───────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the poll loop on the running event loop. Idempotent; macOS only."""
        self._stopped = False
        if sys.platform != "darwin" or (self._task is not None and not self._task.done()):
            return
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        """Stop the loop and try an owed save once. A pass that is still running in its
        thread is not waited for: ``_stopped`` keeps it from storing anything."""
        self._stopped = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await asyncio.to_thread(self._save_owed_once)

    def _save_owed_once(self) -> None:
        with self._lock:  # also waits for a save that had already begun
            if self._save_owed:
                self._try_save_locked()

    async def _run(self) -> None:
        await asyncio.to_thread(self.load)
        while True:
            try:
                await asyncio.to_thread(self.poll_once)
            except Exception as exc:  # noqa: BLE001 — the loop must outlive one bad pass
                logger.warning("crew-companion: notifications poll failed (%s)", type(exc).__name__)
            await asyncio.sleep(self._config["pollSec"])


def _unlink_quietly(path: str | Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _app_from_dict(rec: dict[str, Any]) -> dict[str, Any]:
    def num(key: str) -> float:
        v = rec.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0

    count = rec.get("count")
    seen = rec.get("seen")
    return {
        "src": rec.get("src") if rec.get("src") in ("dock", "db") else "dock",
        "plus": rec.get("plus") is True,
        "count": count if isinstance(count, int) and not isinstance(count, bool) else 0,
        "seen": seen if isinstance(seen, int) and not isinstance(seen, bool) else 0,
        "interest": rec.get("interest") is True,
        "lastChange": num("lastChange"),
        "lastAlert": num("lastAlert"),
    }


def _history_ok(h: Any) -> bool:
    return isinstance(h, dict) and isinstance(h.get("app"), str) and isinstance(h.get("at"), (int, float))


def _app_view(name: str, rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "app": name,
        "count": rec["count"],
        "plus": rec["plus"],
        "seen": rec["seen"],
        "interest": rec["interest"],
        "lastChange": rec["lastChange"],
    }


def _history_view(h: dict[str, Any], show_content: bool) -> dict[str, Any]:
    view = {"app": h["app"], "count": h.get("count"), "at": h["at"]}
    if show_content:
        view["title"], view["body"] = h.get("title"), h.get("body")
    return view

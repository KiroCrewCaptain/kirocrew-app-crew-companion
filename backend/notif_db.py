"""Optional source B: macOS Notification Center's database, read-only.

Off unless the user turns it on.

``~/Library/Group Containers/group.com.apple.usernoted/db2/db`` is a sqlite file
that needs Full Disk Access. This module:

- opens it ``mode=ro`` with ``PRAGMA query_only=1`` and a short timeout. It does
  NOT use ``immutable=1`` unless the ``-wal`` file is empty (``immutable`` ignores
  the WAL, so recent rows would be missed), and then only as a retry;
- always reads the per-app badge counts (``app.badge``), which need no content;
- decodes ``record.data`` (a binary plist, ``plistlib``) ONLY when the caller asks
  for content, and keeps title <= 120 and body <= 300 characters;
- checks the schema first and raises :class:`SchemaMismatch` when it differs;
- never logs, and never puts a row's content in an exception message.

Assumption: the layout of ``record.data`` and the 2001-01-01 epoch of
``delivered_date`` come from the design (v3 section 6) and were not observed,
because ``record`` was empty when the schema was inspected. A row that does not
decode is skipped and counted, never raised.
"""

from __future__ import annotations

import os
import plistlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

DB_PATH = Path.home() / "Library" / "Group Containers" / "group.com.apple.usernoted" / "db2" / "db"
TITLE_MAX = 120
BODY_MAX = 300
_COCOA_EPOCH_OFFSET = 978_307_200  # 2001-01-01 in Unix seconds
_RECORD_LIMIT = 50
_REQUIRED_COLUMNS = {
    "app": {"app_id", "identifier", "badge"},
    "record": {"rec_id", "app_id", "data", "delivered_date"},
}


class SourceUnavailable(Exception):
    """The file cannot be opened or read (permission, missing, locked)."""


class SchemaMismatch(Exception):
    """The tables or columns are not the ones this reader was written for."""


@dataclass(frozen=True)
class NcRecord:
    """One delivered notification. ``title``/``body`` stay ``None`` without opt-in."""

    rec_id: int
    identifier: str
    delivered_at: float
    title: str | None = None
    body: str | None = None


def wal_is_empty(path: Path) -> bool:
    """True when the ``-wal`` file is absent or has zero bytes."""
    try:
        return os.path.getsize(f"{path}-wal") == 0
    except OSError:
        return True


def _uri(path: Path, immutable: bool) -> str:
    return f"file:{quote(str(path))}?mode=ro" + ("&immutable=1" if immutable else "")


def open_readonly(path: Path = DB_PATH) -> sqlite3.Connection:
    """A read-only connection, or :class:`SourceUnavailable`."""
    attempts = [False] + ([True] if wal_is_empty(path) else [])
    last: Exception | None = None
    for immutable in attempts:
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(_uri(path, immutable), uri=True, timeout=1.0)
            conn.execute("PRAGMA query_only=1")
            conn.execute("SELECT 1 FROM app LIMIT 1")  # fails here if unreadable
            return conn
        except sqlite3.Error as exc:
            last = exc
            if conn is not None:
                conn.close()
    raise SourceUnavailable(type(last).__name__) from last


def check_schema(conn: sqlite3.Connection) -> None:
    """Raise :class:`SchemaMismatch` unless the tables have the columns we read."""
    for table, needed in _REQUIRED_COLUMNS.items():
        # `table` comes from the constant above, never from input.
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not needed <= columns:
            raise SchemaMismatch(table)


def _bounded(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = "".join(ch for ch in value if ch.isprintable() or ch in "\n\t").strip()
    return text[:limit] or None


def extract_text(blob: bytes) -> tuple[str | None, str | None]:
    """``(title, body)`` from a record's plist, from a closed set of keys.

    Anything else in the plist is ignored. A plist that does not parse, or an
    ``NSKeyedArchiver`` one (``$objects``), gives ``(None, None)``.
    """
    try:
        data = plistlib.loads(blob)
    except (plistlib.InvalidFileException, ValueError, OverflowError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    req = data.get("req")
    source = req if isinstance(req, dict) else data
    return _bounded(source.get("titl"), TITLE_MAX), _bounded(source.get("body"), BODY_MAX)


def read_app_badges(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """``(bundle id, badge)`` for apps with a positive badge. No notification content."""
    rows = conn.execute("SELECT identifier, badge FROM app WHERE badge > ?", (0,)).fetchall()
    return [(str(ident), int(badge)) for ident, badge in rows if isinstance(ident, str)]


def max_record_id(conn: sqlite3.Connection) -> int:
    """The newest ``rec_id`` (0 when the table is empty)."""
    row = conn.execute("SELECT COALESCE(MAX(rec_id), 0) FROM record").fetchone()
    return int(row[0])


def read_new_records(
    conn: sqlite3.Connection, after_rec_id: int, *, with_content: bool
) -> tuple[list[NcRecord], int]:
    """Records newer than ``after_rec_id``, and how many rows could not be decoded."""
    rows = conn.execute(
        "SELECT r.rec_id, a.identifier, r.delivered_date, r.data "
        "FROM record r JOIN app a ON a.app_id = r.app_id "
        "WHERE r.rec_id > ? ORDER BY r.rec_id LIMIT ?",
        (int(after_rec_id), _RECORD_LIMIT),
    ).fetchall()
    out: list[NcRecord] = []
    skipped = 0
    for rec_id, identifier, delivered, blob in rows:
        if not isinstance(identifier, str) or not isinstance(delivered, (int, float)):
            skipped += 1
            continue
        title = body = None
        if with_content:
            if not isinstance(blob, (bytes, bytearray)):
                skipped += 1
                continue
            title, body = extract_text(bytes(blob))
        out.append(
            NcRecord(int(rec_id), identifier, float(delivered) + _COCOA_EPOCH_OFFSET, title, body)
        )
    return out, skipped

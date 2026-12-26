"""Every place Crew Companion reaches into the Kiro Crew gateway, in one module.

An installed app's Python runs inside the gateway process. Crew Companion uses
only the gateway's public App Kit surface, of two kinds:

1. **The App Kit context** handed to its hooks (``ctx``): the data directory,
   the owner gate (``ctx.require_owner``), the event bus (``ctx.events``) and the
   appearance-pack library (``ctx.appearance_packs``, App Kit level 21). They are
   read off the context with ``getattr``. A missing owner gate refuses every
   write; a missing event bus leaves the overlay's two-second poll as the only
   delivery, slower and never broken; a missing pack library leaves the gallery
   answering 503 ``appearances_unavailable`` while reminders keep working.

   The pack library is the gateway's own (the code the dashboard's crew
   appearance library runs), by reference: it validates attacker-authored bundles
   and art and pins the one host PetDex lookups may reach, so a copy here would be
   a second validator that drifts from the one the gateway enforces.

2. **The backend SDK** (``kiro_crew.apps.backend_sdk``): the reminder store's
   Windows sharing-violation retries (``read_bytes_with_retry``,
   ``replace_with_retry``) and the owner-only lockdown of its temp file
   (``restrict_to_owner``), all App Kit level 21. Each is resolved at call time
   through :func:`_host_attr`; on a gateway without it, the plain standard library
   call runs instead.

``tests/test_no_host_imports.py`` pins that nothing else in ``backend/`` imports
the gateway, and that this module names no gateway module but the backend SDK.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger("kirocrew.app.crew-companion")

APP_NAME = "crew-companion"

#: The App Kit level from which the owner gate can ask for the owner of this computer
#: alone (``host_only``). An older gateway cannot tell that person from a Shared Crew
#: teammate, so the Mac notifications card is not there at all.
MACHINE_OWNER_SDK_LEVEL = 115

#: The gateway's public backend SDK, the only gateway module this app names.
BACKEND_SDK = "kiro_crew.apps.backend_sdk"

#: Shown when the gateway lacks the appearance-pack library.
NO_APPEARANCES = (
    "This Kiro Crew does not provide the avatar library Crew Companion uses, "
    "so the gallery cannot list or change avatars. Update Kiro Crew."
)


# ── host resolution ─────────────────────────────────────────────────────────


def _host_attr(module: str, name: str) -> Any | None:
    """``module.name`` from the running gateway, or ``None`` when it has none.

    The one seam tests replace: a fake host answers here, so no test needs a
    Kiro Crew install.
    """
    try:
        mod = importlib.import_module(module)
        return getattr(mod, name, None)
    except Exception:  # noqa: BLE001 - any import or binding failure means "not provided"
        return None


def _sdk(name: str) -> Any | None:
    """A backend SDK name, or ``None`` on a gateway that does not publish it."""
    value = _host_attr(BACKEND_SDK, name)
    return value if callable(value) else None


# ── route records ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Route:
    """One ``hooks.routes`` record, accepted structurally by the gateway.

    ``path`` is relative to ``/api/apps/crew-companion``; ``handler`` is
    ``async (request, ctx) -> response``.
    """

    method: str
    path: str
    handler: Callable[[Any, Any], Awaitable[Any]]


# ── owner gate ──────────────────────────────────────────────────────────────


async def require_owner(ctx: Any, request: Any, operation: str) -> Any | None:
    """``None`` when the caller is the dashboard owner, else the refusal to return.

    *operation* is bare (``"reminders_add"``): the host prefixes the app name when
    it audits a denial. A gateway without the seam refuses everyone.
    """
    gate = getattr(ctx, "require_owner", None)
    if not callable(gate):
        return _owner_only()
    return await gate(request, operation)


def _owner_only() -> Any:
    from aiohttp import web

    return web.json_response(
        {"error": "owner authorization required", "code": "owner_only"}, status=403
    )


def knows_machine_owner(ctx: Any) -> bool:
    """Whether this gateway can ask for the owner of this computer alone."""
    level = getattr(ctx, "sdk_level", 0)
    return isinstance(level, int) and level >= MACHINE_OWNER_SDK_LEVEL


async def require_machine_owner(ctx: Any, request: Any, operation: str) -> Any | None:
    """:func:`require_owner` for what this computer's desktop shows: a teammate is refused.

    A gateway below :data:`MACHINE_OWNER_SDK_LEVEL` refuses everyone, the owner included.
    """
    if not knows_machine_owner(ctx) or not callable(getattr(ctx, "require_owner", None)):
        return _owner_only()
    return await ctx.require_owner(request, operation, host_only=True)


# ── appearance packs ────────────────────────────────────────────────────────

#: The ``ctx.appearance_packs`` methods the gallery routes call.
APPEARANCE_METHODS = (
    "load",
    "list_packs",
    "pack_detail",
    "set_colour_map",
    "delete_pack",
    "save_pack",
    "export_bundle",
    "import_bundle",
    "save_sprite_pack",
    "fetch_petdex_pet",
)


def appearance_library(ctx: Any) -> Any | None:
    """``ctx.appearance_packs``, or ``None`` on a gateway without the library.

    The handle builds its store on first use and keeps it, so the startup hook
    takes it once and the routes reuse it.
    """
    packs = getattr(ctx, "appearance_packs", None)
    if packs is None:
        return None
    if not all(callable(getattr(packs, name, None)) for name in APPEARANCE_METHODS):
        return None
    return packs


# ── file helpers ────────────────────────────────────────────────────────────


def read_bytes_with_retry(path: Path) -> bytes:
    """The gateway's read, which retries a Windows sharing violation."""
    read = _sdk("read_bytes_with_retry")
    if read is not None:
        data: bytes = read(path)
        return data
    return Path(path).read_bytes()


def replace_with_retry(src: Path, dst: Path) -> None:
    """The gateway's rename-over, which retries a Windows sharing violation."""
    replace = _sdk("replace_with_retry")
    if replace is not None:
        replace(src, dst)
        return
    os.replace(src, dst)


def restrict_file_to_owner_soft(path: Path) -> None:
    """Owner-only permissions on *path* (a DACL on Windows), best effort.

    The SDK's ``restrict_to_owner`` raises when it cannot apply them; the save
    goes ahead anyway, as it did when the built-in called the gateway's soft
    variant of the same lockdown.
    """
    restrict = _sdk("restrict_to_owner")
    try:
        if restrict is not None:
            restrict(path)
        else:
            os.chmod(path, 0o600)
    except OSError:
        logger.warning("crew-companion: could not make the store owner-only", exc_info=True)


def loads_user_json(text: str) -> Any:
    """JSON from a file a person may have edited: a leading byte-order mark is dropped."""
    # A file saved by a Windows editor may start with one.
    return json.loads(text[1:] if text.startswith("\ufeff") else text)

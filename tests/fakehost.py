"""A stand-in for the Kiro Crew gateway, so the tests need no Kiro Crew install.

``backend/_host.py`` reads two kinds of host surface. The App Kit context's
``appearance_packs`` handle is :class:`FakeAppearancePacks` on :class:`FakeCtx`;
a test that needs a gateway without the library builds the context with
``appearance_packs=None``. The backend SDK names are resolved through one
function, ``_host._host_attr(module, name)``, which :class:`FakeHost` answers
from a table; it starts empty, so the store's file helpers take their standard
library fallbacks unless a test puts a name in it.

These fakes stand in for the host's code, they do not re-implement it: the pack
library keeps packs in a dict and records what each transfer call was handed.
What the tests check is that Crew Companion routes every gallery call through
the host and answers as the built-in did with the host's result. The pack
validation itself is tested in Kiro Crew.

:class:`FakeCtx` is the ``AppContext`` the gateway hands the hooks, with the
fields Crew Companion reads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from aiohttp import web

OWNER = "owner-1"
#: Somebody the owner shares the Crew with: the plain owner gate admits them.
TEAMMATE = "teammate-1"


class FakeAppearancePacks:
    """``ctx.appearance_packs`` with the calls the routes make; each transfer call is recorded."""

    BUILTIN = "kiro-ghost"

    def __init__(self, data_dir: Path | None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.packs: dict[str, dict[str, Any]] = {}
        self.colour_maps: dict[str, Any] = {}
        self.loaded = False
        self.calls: list[tuple[str, Any]] = []
        self.petdex_answer: dict[str, Any] = {"ok": False, "error": "offline in tests"}

    def load(self) -> None:
        self.loaded = True

    def list_packs(self) -> list[dict[str, Any]]:
        return [{"id": self.BUILTIN, "name": "Kiro"}] + [
            {"id": ident, "name": ident} for ident in sorted(self.packs)
        ]

    def pack_detail(self, pack_id: str) -> dict[str, Any] | None:
        if pack_id == self.BUILTIN:
            return {"id": self.BUILTIN, "animations": {}}
        return dict(self.packs[pack_id]) if pack_id in self.packs else None

    def pack_exists(self, pack_id: str) -> bool:
        """A test helper; the real library has no such method."""
        return pack_id == self.BUILTIN or pack_id in self.packs

    def set_colour_map(self, pack_id: Any, colour_map: Any) -> bool:
        if not isinstance(pack_id, str) or not isinstance(colour_map, dict):
            return False
        self.colour_maps[pack_id] = colour_map
        return True

    def delete_pack(self, pack_id: Any) -> bool:
        return self.packs.pop(pack_id, None) is not None if isinstance(pack_id, str) else False

    def save_pack(self, pack_id: Any, manifest: Any, files: Any) -> bool:
        if not isinstance(pack_id, str) or not pack_id or not isinstance(manifest, dict):
            return False
        self.packs[pack_id] = {"id": pack_id, "manifest": manifest, "files": files}
        return True

    def export_bundle(self, pack_id: str) -> Any:
        self.calls.append(("export", pack_id))
        if not self.pack_exists(pack_id):
            return None
        return {"kind": "crew-companion-pack", "version": 1, "id": pack_id}

    def import_bundle(self, bundle: Any) -> dict[str, Any]:
        self.calls.append(("import", bundle))
        if not isinstance(bundle, dict) or bundle.get("refuse"):
            return {"ok": False, "error": "refused by the host"}
        ident = str(bundle.get("id", ""))
        self.packs[ident] = {"id": ident}
        return {"ok": True, "id": ident}

    def save_sprite_pack(
        self, pack_id: Any, manifest: Any, sprite_base64: Any, filename: Any = "sprites.png"
    ) -> dict[str, Any]:
        self.calls.append(("save-sprite", (pack_id, manifest, sprite_base64, filename)))
        if not isinstance(pack_id, str) or not pack_id:
            return {"ok": False, "error": "a pack needs an id"}
        self.packs[pack_id] = {"id": pack_id}
        return {"ok": True, "packId": pack_id}

    def fetch_petdex_pet(self, user_input: Any) -> dict[str, Any]:
        self.calls.append(("petdex", user_input))
        return dict(self.petdex_answer)


class FakeHost:
    """The backend SDK names ``_host`` resolves, answered from a table (empty by default)."""

    SDK = "kiro_crew.apps.backend_sdk"

    def __init__(self) -> None:
        self.table: dict[tuple[str, str], Any] = {}

    def attr(self, module: str, name: str) -> Any | None:
        return self.table.get((module, name))

    def provide(self, name: str, value: Any) -> None:
        """Publish one backend SDK name."""
        self.table[(self.SDK, name)] = value


class FakeBus:
    """``ctx.events``: records what the app publishes."""

    def __init__(self) -> None:
        self.published: list[str] = []

    def publish(self, event: str, data: Any = None) -> None:
        self.published.append(event)


#: ``FakeCtx(appearance_packs=...)`` left out: the context gets its own library,
#: as every gateway at App Kit level 21 or later builds one.
_OWN_LIBRARY: Any = object()


@dataclass
class FakeCtx:
    """The ``AppContext`` fields Crew Companion reads."""

    data_dir: Path
    events: Any = None
    owner_id: str = OWNER
    denials: list[str] = field(default_factory=list)
    require_owner: Callable[..., Any] | None = None
    appearance_packs: Any = _OWN_LIBRARY
    sdk_level: int = 115

    def __post_init__(self) -> None:
        if self.require_owner is None:
            self.require_owner = self._require_owner
        if self.appearance_packs is _OWN_LIBRARY:
            self.appearance_packs = FakeAppearancePacks(self.data_dir)

    async def _require_owner(
        self, request: web.Request, operation: str, **scope: bool
    ) -> web.Response | None:
        """The host gate: the dashboard owner's session or a teammate's, never an app token.

        ``host_only`` leaves the teammate out, and is an unknown argument below level 115.
        """
        if scope and self.sdk_level < 115:
            raise TypeError("require_owner() got an unexpected keyword argument 'host_only'")
        admitted = {self.owner_id} if scope.get("host_only") else {self.owner_id, TEAMMATE}
        if request.get("user") in admitted and not request.get("app"):
            return None
        self.denials.append(operation)
        return web.json_response(
            {"error": "owner authorization required", "code": "owner_only"}, status=403
        )

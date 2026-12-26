"""Lifecycle hooks — the companion's runtime follows the app's enabled state.

The gateway's lifecycle dispatcher calls :func:`on_startup` when the app is
enabled (and at gateway boot if it is already enabled) and :func:`on_shutdown`
when it is disabled or the gateway stops. Both are idempotent, because a
re-enable calls startup again on a process that never restarted.

This is the whole reason enabling works now. The previous manifest ran
``open "$HOME/Applications/Crew Companion.app"`` as an ``onEnable`` script, and
``handle_app_api_proxy`` rolls an enable BACK when that script fails — so on any
machine without that app already present, which is every machine but the
author's, the tile could not be switched on at all. There is nothing here to
launch and therefore nothing to fail: the state the user toggles and the state
the runtime follows are the same state.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from . import _host, runtime
from .notifications import NotificationMonitor
from .store import CompanionStore

logger = logging.getLogger(__name__)

# The runtime lives in ``runtime.py``: the gateway executes this file into a fresh
# module for each hook it calls, so a global here would not be the one the routes
# read. These names are kept for the callers and tests that used them.
get_appearances = runtime.get_appearances
appearances_ready = runtime.appearances_ready
get_store = runtime.get_store


async def on_startup(ctx: Any) -> None:
    """Load persisted state and start ticking. Idempotent.

    Async because loading touches the disk: awaited off the event loop so
    enabling the app never blocks the gateway on file I/O, the same reason the
    reference builtin's hook is async.
    """
    data_dir = Path(ctx.data_dir)

    # Before the early return below, so a startup that finds the reminder store
    # already built still takes the library when the runtime holds none. The
    # handle (``ctx.appearance_packs``) builds its store on first use and holds no
    # timer, so taking it is free; on a gateway without it the gallery answers 503.
    if runtime.appearances is None:
        appearances = _host.appearance_library(ctx)
        if appearances is not None:
            await asyncio.to_thread(appearances.load)
            runtime.appearances = appearances

    if runtime.store is not None:
        # Re-enable after a disable: the same instance resumes rather than
        # building a second one that would double-fire every reminder. A store
        # whose file could not be read reads it again first, so re-enabling is
        # how a person recovers once the file is readable.
        if runtime.store.write_blocked:
            await asyncio.to_thread(runtime.store.load)
        runtime.store.start()
        _start_notifier(ctx)
        return

    """
    Push a fire the moment it is queued, instead of waiting out the overlay's poll.

    The desktop app this came from held reminders in its main process and pushed
    them straight to the pet window, so a due reminder appeared within its 1s tick.
    Here the store is in the gateway and the overlay polls over HTTP, which added
    up to the poll interval on top of the tick — the reminder was late by seconds,
    and it showed.

    `ctx.events` is the gateway's app event bus, present only when the manifest
    declares the event under `permissions.events`. When it is absent the store runs
    exactly as before and the poll remains the only path: slower, never broken.
    """
    bus = getattr(ctx, "events", None)

    def announce_fire() -> None:
        if bus is None:
            return
        # No payload: this is a doorbell, not the delivery. The overlay drains
        # /pending itself, which keeps ONE ordering authority (the cursor) instead of
        # a pushed copy that could arrive out of order or duplicate what it polls.
        bus.publish("crew-companion:fire")

    store = CompanionStore(data_dir, on_fire=announce_fire)
    await asyncio.to_thread(store.load)
    store.start()
    runtime.store = store
    _start_notifier(ctx)
    logger.info("crew-companion: runtime started (data dir %s)", data_dir)


def _start_notifier(ctx: Any) -> None:
    """Build (once) and start the notifications monitor. Idempotent.

    Not on a gateway that cannot keep the card for this computer's owner alone.
    """
    store = runtime.store
    if store is None or not _host.knows_machine_owner(ctx):
        return
    if runtime.notifier is None:
        runtime.notifier = NotificationMonitor(
            Path(ctx.data_dir), store.queue_external, store.drop_mac_lines
        )
    runtime.notifier.start()


async def on_shutdown(ctx: Any) -> None:  # noqa: ARG001 — ctx unused, kept for the ABI
    """Stop ticking and flush state to disk. Idempotent.

    The instance is deliberately KEPT rather than dropped, so a disable followed
    by an enable resumes with the accumulated stats and the in-flight break
    schedule instead of starting from zero.
    """
    if runtime.notifier is not None:
        await runtime.notifier.stop()
    if runtime.store is not None:
        await asyncio.to_thread(runtime.store.stop)
        logger.info("crew-companion: runtime stopped")


def _reset_for_tests() -> None:
    """Drop the process-global runtime. Tests only."""
    runtime.reset_for_tests()

"""Fork: send a pre-assigned spool's setting to a BMCU slot until it lands.

A spool assigned to an empty slot has its filament setting sent the moment the
slot reports a spool. A BMCU first reports what it remembers of the previous
one, and a setting sent right then can be lost. The replay used to record that
old report as "configured" and never looked again. With both spools on one
preset nothing else would look either: the AMS hash behind ``on_ams_change``
has no colour in it, so the slot kept the old spool's colour for good.

So on a BMCU the assignment stays pending until the slot reports the spool's
colour and filament id, and the setting goes out again every ``RETRY_SECONDS``,
``MAX_SENDS`` times at most. As no AMS change may come, each send schedules a
re-check of the printer.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

RETRY_SECONDS = 20.0
MAX_SENDS = 3

# A send this old belongs to an earlier insertion (a print or a disconnect came
# in between), so the count starts over.
_STALE_AFTER = 600.0

# (printer_id, ams_id, tray_id, spool_id) -> (sends, time of the last one)
_sends: dict[tuple, tuple[int, float]] = {}
_tasks: dict[int, asyncio.Task] = {}
_recheck: Callable[[int], Awaitable[None]] | None = None

# Indirection so tests can move the clock; the event loop reads time.monotonic.
_now = time.monotonic


def set_recheck(callback: Callable[[int], Awaitable[None]] | None) -> None:
    """Register the coroutine that re-runs the assignment pass for a printer."""
    global _recheck
    _recheck = callback


def in_progress(printer_id: int, key: tuple) -> bool:
    """Has the setting been sent for ``key`` (ams_id, tray_id, spool_id) already?"""
    entry = _sends.get((printer_id, *key))
    if entry is None:
        return False
    if _now() - entry[1] > _STALE_AFTER:
        done(printer_id, key)
        return False
    return True


def waiting(printer_id: int, key: tuple) -> bool:
    """Was it sent too recently to send again? Keeps a re-check scheduled."""
    if not in_progress(printer_id, key):
        return False
    left = RETRY_SECONDS - (_now() - _sends[(printer_id, *key)][1])
    if left <= 0:
        return False
    _schedule(printer_id, left)
    return True


def sent(printer_id: int, key: tuple) -> bool:
    """Record a send. False when it was the last one: stop waiting for it."""
    full_key = (printer_id, *key)
    count = _sends.get(full_key, (0, 0.0))[0] + 1
    if count >= MAX_SENDS:
        _sends.pop(full_key, None)
        return False
    _sends[full_key] = (count, _now())
    _schedule(printer_id, RETRY_SECONDS)
    return True


def done(printer_id: int, key: tuple) -> None:
    """The slot shows the spool, or nobody is waiting for it any more."""
    _sends.pop((printer_id, *key), None)


def _schedule(printer_id: int, delay: float) -> None:
    task = _tasks.get(printer_id)
    if _recheck is None or (task is not None and not task.done()):
        return
    _tasks[printer_id] = asyncio.get_running_loop().create_task(_run(printer_id, delay))


async def _run(printer_id: int, delay: float) -> None:
    await asyncio.sleep(delay + 0.5)
    # Dropped first, so the re-check can schedule the next one.
    _tasks.pop(printer_id, None)
    if _recheck is None:
        return
    try:
        await _recheck(printer_id)
    except Exception:
        logger.exception("BMCU slot re-check failed for printer %s", printer_id)


def reset() -> None:
    """Forget every send and cancel pending re-checks (shutdown, tests)."""
    for task in _tasks.values():
        try:
            task.cancel()
        except RuntimeError:
            pass  # Its event loop is already closed.
    _tasks.clear()
    _sends.clear()

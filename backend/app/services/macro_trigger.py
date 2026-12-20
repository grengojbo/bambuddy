"""Run the event macros a print job opted into.

The operator ticks macros in the print dialog; the queue item stores their ids.
They reach the print in the same two steps as ``print_dispatch_context``:

1. ``mark_pending`` when the scheduler sends the job to the printer.
2. ``print_started`` when the printer reports a print starting, which binds the
   selection to that print and fires its "print_started" macros.

A print Bambuddy did not send (slicer, SD card, the printer's screen) finds no
pending selection and runs nothing. The selection is also written to the
print's archive (``extra_data["selected_macro_ids"]``) so a restart mid-print
keeps it, and every layer macro that fired is recorded there
(``extra_data["layer_macros_fired"]``) so a reconnect, whose fresh client
starts again from layer 0, does not fire it twice.

Each action goes through ``call_with_ack``: a printer refusal is logged with
its reason instead of passing for success.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select

from backend.app.core.tasks import spawn_background_task
from backend.app.models.archive import PrintArchive
from backend.app.models.macro import Macro
from backend.app.models.printer import Printer
from backend.app.services.macro_actions import MACRO_ACTIONS
from backend.app.services.macro_matcher import LAYER_REACHED, PRINT_STARTED, crossed_layer_macros, find_macros
from backend.app.services.mqtt_ack import AckStatus

logger = logging.getLogger(__name__)

# A selection the printer did not start within this long belongs to a dispatch
# that failed; it must not attach itself to some later, unrelated print.
PENDING_TTL_S = 30 * 60

SELECTED_KEY = "selected_macro_ids"
FIRED_KEY = "layer_macros_fired"


@dataclass
class _PrintMacros:
    # Bumped on every print start, so a delayed action can tell the print it
    # was scheduled for is gone.
    generation: int
    selected: set[int]
    last_layer: int = 0
    fired: set[int] | None = None
    persisted: bool = False


_pending: dict[int, tuple[float, list[int]]] = {}
_active: dict[int, _PrintMacros] = {}
_generations: dict[int, int] = {}


def mark_pending(printer_id: int, macro_ids: list[int] | None) -> None:
    """Record the macros the job now being sent to ``printer_id`` selected."""
    if macro_ids:
        _pending[printer_id] = (time.monotonic(), [int(i) for i in macro_ids])
    else:
        _pending.pop(printer_id, None)


def forget_printer(printer_id: int) -> None:
    _pending.pop(printer_id, None)
    _active.pop(printer_id, None)
    _generations.pop(printer_id, None)


def _adopt(printer_id: int) -> _PrintMacros:
    """Bind the pending selection (if fresh) to the print that just started."""
    generation = _generations.get(printer_id, 0) + 1
    _generations[printer_id] = generation
    pending = _pending.pop(printer_id, None)
    selected: set[int] = set()
    if pending is not None and time.monotonic() - pending[0] <= PENDING_TTL_S:
        selected = set(pending[1])
    current = _PrintMacros(generation=generation, selected=selected, fired=set())
    _active[printer_id] = current
    return current


def _is_current(printer_id: int, generation: int) -> Callable[[], bool]:
    return lambda: (a := _active.get(printer_id)) is not None and a.generation == generation


async def _load(db, printer_id: int, event: str) -> tuple[Printer | None, list[Macro]]:
    printer = await db.get(Printer, printer_id)
    macros = list((await db.execute(select(Macro).where(Macro.event == event, Macro.enabled.is_(True)))).scalars())
    return printer, macros


async def _running_archive(db, printer_id: int) -> PrintArchive | None:
    return (
        await db.execute(
            select(PrintArchive)
            .where(PrintArchive.printer_id == printer_id, PrintArchive.status == "printing")
            .order_by(PrintArchive.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def run_action(client, macro: Macro, *, still_current: Callable[[], bool] | None = None) -> AckStatus | None:
    """Wait the macro's delay, then run its action. Never raises; returns the outcome."""
    try:
        if macro.delay_seconds and macro.delay_seconds > 0:
            await asyncio.sleep(macro.delay_seconds)
        if still_current is not None and not still_current():
            logger.info("[MACRO] '%s' skipped: the print it was scheduled for is over", macro.name)
            return None
        action = MACRO_ACTIONS.get(macro.mqtt_action or "")
        if action is None or macro.action_type != "mqtt_action":
            logger.warning("[MACRO] '%s' skipped: unknown action %r", macro.name, macro.mqtt_action)
            return None
        param = macro.mqtt_action_param if action.accepts(macro.mqtt_action_param) else action.default
        ack = await client.call_with_ack(action.send, client, param)
        if ack.refused:
            logger.warning("[MACRO] '%s' refused by the printer: %s", macro.name, ack.reason)
        elif ack.status in (AckStatus.NOT_SENT, AckStatus.DISCONNECTED):
            logger.warning("[MACRO] '%s' not delivered (%s)", macro.name, ack.status)
        else:
            logger.info("[MACRO] '%s' ran: %s=%s (%s)", macro.name, action.id, param, ack.status)
        return ack.status
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("[MACRO] '%s' failed", macro.name)
        return None


async def print_started(printer_id: int, session_factory, printer_manager) -> None:
    """A print started on ``printer_id``: bind its selection and fire its start macros."""
    current = _adopt(printer_id)
    if not current.selected:
        return
    client = printer_manager.get_client(printer_id)
    if client is None or not client.state.connected:
        return
    async with session_factory() as db:
        printer, macros = await _load(db, printer_id, PRINT_STARTED)
    if printer is None:
        return
    still_current = _is_current(printer_id, current.generation)
    for macro in find_macros(PRINT_STARTED, printer.model, macros, current.selected):
        spawn_background_task(
            run_action(client, macro, still_current=still_current), name=f"macro-start-{printer_id}-{macro.id}"
        )


async def layer_changed(printer_id: int, layer: int, session_factory, printer_manager) -> None:
    """The running print on ``printer_id`` reached ``layer``: fire the macros it crossed."""
    client = printer_manager.get_client(printer_id)
    if client is None or not client.state.connected:
        return
    state = client.state
    # A P1S ticks layer_num during pre-print calibration (#1837): only a
    # printer in RUNNING with no sub-stage is laying down layers.
    if state.state != "RUNNING" or getattr(state, "mc_print_sub_stage", 0) not in (None, 0):
        return

    current = _active.get(printer_id)
    async with session_factory() as db:
        archive = await _running_archive(db, printer_id)
        extra = dict(archive.extra_data or {}) if archive is not None else {}
        if current is None or not current.selected:
            # A restart, or a print start reported again mid-print after a
            # reconnect, left no selection in memory: the running print's
            # archive is the copy that survives both.
            stored = extra.get(SELECTED_KEY)
            if not isinstance(stored, list) or not stored:
                return
            if current is None:
                generation = _generations.get(printer_id, 0) + 1
                _generations[printer_id] = generation
                current = _PrintMacros(generation=generation, selected=set(), fired=set())
                _active[printer_id] = current
            current.selected = {int(i) for i in stored}
            current.persisted = True

        previous, current.last_layer = current.last_layer, layer
        printer, macros = await _load(db, printer_id, LAYER_REACHED)
        if printer is None:
            return
        fired_before = {int(i) for i in extra.get(FIRED_KEY, []) if isinstance(i, int)}
        fired_before |= current.fired or set()
        crossed = [
            m
            for m in crossed_layer_macros(
                find_macros(LAYER_REACHED, printer.model, macros, current.selected), previous, layer
            )
            if m.id not in fired_before
        ]
        for macro in crossed:
            current.fired.add(macro.id)

        if archive is not None and (crossed or not current.persisted):
            extra[SELECTED_KEY] = sorted(current.selected)
            extra[FIRED_KEY] = sorted(fired_before | {m.id for m in crossed})
            archive.extra_data = extra
            await db.commit()
            current.persisted = True

    if crossed:
        logger.info(
            "[MACRO] printer %s crossed layer %s -> %s: %s", printer_id, previous, layer, [m.name for m in crossed]
        )
    for macro in crossed:
        spawn_background_task(run_action(client, macro), name=f"macro-layer-{printer_id}-{macro.id}")

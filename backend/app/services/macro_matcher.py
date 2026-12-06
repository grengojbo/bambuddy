"""Which event macros apply to a printer and a print event."""

from __future__ import annotations

import json
from collections.abc import Iterable

from backend.app.models.macro import Macro
from backend.app.utils.printer_models import normalize_printer_model

PRINT_STARTED = "print_started"
LAYER_REACHED = "layer_reached"
EVENTS = (PRINT_STARTED, LAYER_REACHED)


def macro_models(macro: Macro) -> list[str]:
    """The macro's ``printer_models`` column as a list; unreadable means none."""
    try:
        models = json.loads(macro.printer_models or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    return [m for m in models if isinstance(m, str)] if isinstance(models, list) else []


def macro_targets_model(macro: Macro, model: str | None) -> bool:
    """Whether the macro applies to a printer of ``model``.

    Both sides are normalised: a printer row can hold the long marketing name
    ("Bambu Lab X1 Carbon") while the editor stores the short one ("X1C").
    """
    models = macro_models(macro)
    if "*" in models:
        return True
    wanted = normalize_printer_model(model)
    return bool(wanted) and wanted in {normalize_printer_model(m) for m in models}


def find_macros(event: str, model: str | None, macros: Iterable[Macro], selected: set[int]) -> list[Macro]:
    """Enabled macros for ``event`` on ``model`` that the print selected."""
    return [m for m in macros if m.event == event and m.enabled and m.id in selected and macro_targets_model(m, model)]


def crossed_layer_macros(macros: Iterable[Macro], previous_layer: int, layer: int) -> list[Macro]:
    """The layer macros whose target the print crossed going ``previous_layer`` -> ``layer``.

    A crossing, not an equality: a dropped MQTT report can take a print from
    layer 48 to 52, and the macro for 50 must still run.
    """
    return [m for m in macros if m.trigger_layer is not None and previous_layer < m.trigger_layer <= layer]

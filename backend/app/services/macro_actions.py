"""The printer actions an event macro can run.

Only actions listed here can be stored on a macro. Each names one command of
``BambuMQTTClient`` and declares its single argument, so the API can validate
a macro and the UI can offer the choices without either knowing the command.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.app.services.bambu_mqtt import BambuMQTTClient


@dataclass(frozen=True)
class MacroActionChoice:
    value: str
    label: str


@dataclass(frozen=True)
class MacroAction:
    id: str
    label: str
    # The argument's allowed values; the first is the default.
    choices: tuple[MacroActionChoice, ...]
    # Runs the command; returns True once it is published, like every
    # BambuMQTTClient command method, so it can go through call_with_ack.
    send: Callable[[BambuMQTTClient, str], bool]

    @property
    def default(self) -> str:
        return self.choices[0].value

    def accepts(self, value: str | None) -> bool:
        return any(choice.value == value for choice in self.choices)


MACRO_ACTIONS: dict[str, MacroAction] = {
    "chamber_light": MacroAction(
        id="chamber_light",
        label="Chamber light",
        choices=(MacroActionChoice("off", "Off"), MacroActionChoice("on", "On")),
        send=lambda client, param: client.set_chamber_light(param == "on"),
    ),
    "print_speed": MacroAction(
        id="print_speed",
        label="Print speed",
        # Bambu's speed levels: 1 silent, 2 standard, 3 sport, 4 ludicrous.
        choices=(
            MacroActionChoice("2", "Standard"),
            MacroActionChoice("1", "Silent"),
            MacroActionChoice("3", "Sport"),
            MacroActionChoice("4", "Ludicrous"),
        ),
        send=lambda client, param: client.set_print_speed(int(param)),
    ),
}


def catalog() -> list[dict]:
    """The actions as the API offers them to the macro editor."""
    return [
        {
            "id": action.id,
            "label": action.label,
            "default": action.default,
            "choices": [{"value": c.value, "label": c.label} for c in action.choices],
        }
        for action in MACRO_ACTIONS.values()
    ]

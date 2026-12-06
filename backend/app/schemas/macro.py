"""Event macro request and response shapes."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.services.macro_actions import MACRO_ACTIONS

MacroEvent = Literal["print_started", "layer_reached"]


class MacroBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = None
    event: MacroEvent
    mqtt_action: str
    mqtt_action_param: str | None = None
    trigger_layer: int | None = Field(default=None, ge=1)
    delay_seconds: int = Field(default=0, ge=0, le=24 * 3600)
    printer_models: list[str] = Field(default_factory=lambda: ["*"])
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self):
        action = MACRO_ACTIONS.get(self.mqtt_action)
        if action is None:
            raise ValueError(f"Unknown action {self.mqtt_action!r}; one of {sorted(MACRO_ACTIONS)}")
        if self.mqtt_action_param is None:
            self.mqtt_action_param = action.default
        elif not action.accepts(self.mqtt_action_param):
            raise ValueError(f"Invalid value {self.mqtt_action_param!r} for {self.mqtt_action}")
        if self.event == "layer_reached" and self.trigger_layer is None:
            raise ValueError("A layer_reached macro needs trigger_layer")
        if self.event != "layer_reached":
            self.trigger_layer = None
        if not self.printer_models:
            self.printer_models = ["*"]
        return self


class MacroCreate(MacroBase):
    pass


class MacroUpdate(IgnoresNullForRequiredColumns, MacroBase):
    """Replaces the macro as a whole; a null for a NOT NULL column counts as not sent."""

    __orm_table__ = "macros"


class MacroResponse(MacroBase):
    id: int
    action_type: str = "mqtt_action"
    created_at: datetime | None = None
    updated_at: datetime | None = None

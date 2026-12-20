"""Event macros: a printer action run when a print reaches an event."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class Macro(Base):
    """An action to run on a print event, opted into per print job.

    A macro fires only for a print whose queue item lists it in
    ``selected_macro_ids``: nothing runs on a print nobody chose it for.
    """

    __tablename__ = "macros"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # "print_started" (the printer reports the print running) or
    # "layer_reached" (the running print crosses ``trigger_layer``).
    event: Mapped[str] = mapped_column(String(50))

    # Only "mqtt_action" today: a G-code sent mid-print would fight the print
    # itself, so the API refuses anything else for these events.
    action_type: Mapped[str] = mapped_column(String(20), default="mqtt_action", server_default="mqtt_action")
    # An id from services/macro_actions.MACRO_ACTIONS and its one argument.
    mqtt_action: Mapped[str] = mapped_column(String(50))
    mqtt_action_param: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # The layer a "layer_reached" macro fires at; None for other events.
    trigger_layer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Seconds to wait after the event before acting.
    delay_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # JSON array of model names the macro applies to; ["*"] for all.
    printer_models: Mapped[str] = mapped_column(Text, default='["*"]')
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

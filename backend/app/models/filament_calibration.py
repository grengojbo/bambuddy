"""History of filament calibrations: what was printed, and the value picked from it."""

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, event, func, update
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.print_queue import PrintQueueItem


class FilamentCalibration(Base):
    """One calibration print and its result.

    Not tied to pressure advance: ``mode`` names the test and ``result_value``
    holds the number it was run for (K for ``pa_pattern``).
    """

    __tablename__ = "filament_calibrations"
    # Suggestions look values up by what they carry over to: material and nozzle.
    __table_args__ = (Index("ix_filament_calibrations_material_nozzle", "material_type", "nozzle_diameter"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), index=True)
    mode: Mapped[str] = mapped_column(String(32))

    # The filament as the slot reported it when the test was started.
    material_type: Mapped[str] = mapped_column(String(32))
    filament_id: Mapped[str] = mapped_column(String(64))
    filament_preset: Mapped[str | None] = mapped_column(String(255), nullable=True)
    spool_id: Mapped[int | None] = mapped_column(ForeignKey("spool.id", ondelete="SET NULL"), nullable=True)
    ams_id: Mapped[int] = mapped_column(Integer)
    tray_id: Mapped[int] = mapped_column(Integer)
    nozzle_diameter: Mapped[str] = mapped_column(String(8))

    params_json: Mapped[str] = mapped_column(Text, default="{}")
    library_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("library_files.id", ondelete="SET NULL"), nullable=True
    )
    queue_item_id: Mapped[int | None] = mapped_column(ForeignKey("print_queue.id", ondelete="SET NULL"), nullable=True)

    # Until a result is saved the queue item knows better: see
    # services.filament_calibration.effective_status.
    status: Mapped[str] = mapped_column(String(24), default="queued")
    result_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    photo_source: Mapped[str | None] = mapped_column(String(8), nullable=True)  # upload | camera
    kprofile_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


@event.listens_for(PrintQueueItem, "before_delete")
def _keep_outcome_of_deleted_job(_mapper, connection, item: PrintQueueItem) -> None:
    """Record how the print ended before its queue row goes.

    The status is otherwise read from that row, and clearing the queue history
    before anyone opened the calibration would turn a finished print into a
    cancelled one, with no way left to save its result.
    """
    outcome = {"completed": "printed", "failed": "failed"}.get(item.status)
    if outcome:
        connection.execute(
            update(FilamentCalibration)
            .where(FilamentCalibration.queue_item_id == item.id, FilamentCalibration.status == "queued")
            .values(status=outcome)
        )

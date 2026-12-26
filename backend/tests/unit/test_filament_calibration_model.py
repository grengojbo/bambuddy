"""The calibration history table and the status read from the queue."""

import pytest

from backend.app.services.filament_calibration import effective_status


@pytest.mark.parametrize(
    ("queue_status", "expected"),
    [
        ("pending", "queued"),
        ("printing", "printing"),
        ("running", "printing"),
        ("completed", "printed"),
        ("failed", "failed"),
        ("cancelled", "cancelled"),
        ("skipped", "cancelled"),
        (None, "cancelled"),
    ],
)
def test_effective_status_maps_queue_states(queue_status, expected):
    assert effective_status("queued", queue_status) == expected


@pytest.mark.parametrize("stored", ["saved", "saved_not_selected", "discarded"])
@pytest.mark.parametrize("queue_status", ["pending", "completed", "failed", None])
def test_effective_status_keeps_terminal_result_states(stored, queue_status):
    assert effective_status(stored, queue_status) == stored


def test_a_print_seen_finished_outlives_its_queue_row():
    """Clearing the queue history must not take the result away from the user."""
    assert effective_status("printed", None) == "printed"


async def test_filament_calibration_roundtrip(db_session, printer_factory):
    from backend.app.models import FilamentCalibration

    printer = await printer_factory()
    row = FilamentCalibration(
        printer_id=printer.id,
        mode="pa_pattern",
        material_type="PLA",
        filament_id="GFL99",
        ams_id=0,
        tray_id=2,
        nozzle_diameter="0.4",
        params_json="{}",
    )
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)

    assert row.mode == "pa_pattern"
    assert row.status == "queued"
    assert row.created_at is not None
    assert row.result_value is None


@pytest.mark.parametrize("bulk", [False, True])
async def test_a_deleted_queue_item_is_let_go(db_session, printer_factory, bulk):
    """SQLite hands a freed queue id to the next job: the calibration must not follow that one."""
    from sqlalchemy import delete

    from backend.app.models import FilamentCalibration
    from backend.app.models.print_queue import PrintQueueItem

    printer = await printer_factory()
    item = PrintQueueItem(printer_id=printer.id, status="pending")
    db_session.add(item)
    await db_session.flush()
    row = FilamentCalibration(
        printer_id=printer.id,
        mode="pa_pattern",
        material_type="PLA",
        filament_id="GFL99",
        ams_id=0,
        tray_id=0,
        nozzle_diameter="0.4",
        queue_item_id=item.id,
    )
    db_session.add(row)
    await db_session.commit()

    if bulk:
        await db_session.execute(delete(PrintQueueItem).where(PrintQueueItem.id == item.id))
    else:
        await db_session.delete(item)
    await db_session.commit()
    await db_session.refresh(row)

    assert row.queue_item_id is None


@pytest.mark.parametrize(
    ("queue_status", "stored", "expected"),
    [
        ("completed", "queued", "printed"),
        ("failed", "queued", "failed"),
        ("pending", "queued", "queued"),
        ("cancelled", "queued", "queued"),
        ("completed", "discarded", "discarded"),
    ],
)
async def test_deleting_a_finished_job_records_its_outcome(db_session, printer_factory, queue_status, stored, expected):
    """Nobody may have looked at the calibration before the queue history was cleared."""
    from backend.app.models import FilamentCalibration
    from backend.app.models.print_queue import PrintQueueItem

    printer = await printer_factory()
    item = PrintQueueItem(printer_id=printer.id, status=queue_status)
    db_session.add(item)
    await db_session.flush()
    row = FilamentCalibration(
        printer_id=printer.id,
        mode="pa_pattern",
        material_type="PLA",
        filament_id="GFL99",
        ams_id=0,
        tray_id=0,
        nozzle_diameter="0.4",
        queue_item_id=item.id,
        status=stored,
    )
    db_session.add(row)
    await db_session.commit()

    await db_session.delete(item)
    await db_session.commit()
    await db_session.refresh(row)

    assert (row.status, row.queue_item_id) == (expected, None)

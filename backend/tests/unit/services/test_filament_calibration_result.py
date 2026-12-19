"""Saving, discarding and reusing a calibration result."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.app.core.config import settings
from backend.app.models import FilamentCalibration
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services import filament_calibration as svc, filament_calibration_photo as photo_svc
from backend.app.services.bambu_mqtt import KProfileReadError
from backend.app.services.filament_calibration_kprofile import KProfileTableFull, KProfileWriteError, WriteOutcome

JPEG = b"\xff\xd8\xff\xe0 test photo"
PNG = b"\x89PNG\r\n\x1a\n test photo"
WEBP = b"RIFF\x00\x00\x00\x00WEBP test photo"


@pytest.fixture
def env(monkeypatch, tmp_path):
    env = SimpleNamespace(
        client=SimpleNamespace(state=SimpleNamespace(connected=True)),
        write=AsyncMock(return_value=WriteOutcome(cali_idx=7, selected=True, replaced="old")),
        camera=AsyncMock(return_value=None),
        base_dir=tmp_path,
    )
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(svc, "printer_manager", SimpleNamespace(get_client=lambda _id: env.client))
    monkeypatch.setattr(svc, "write_and_select", env.write)
    monkeypatch.setattr(svc, "camera_fallback", env.camera)
    return env


@pytest.fixture
def make_cal(db_session, printer_factory):
    async def _make(queue_status="completed", **overrides):
        printer = await printer_factory(model="P1S")
        item = PrintQueueItem(printer_id=printer.id, status=queue_status)
        db_session.add(item)
        await db_session.flush()
        fields = {
            "printer_id": printer.id,
            "mode": "pa_pattern",
            "material_type": "PLA",
            "filament_id": "Pabc",
            "filament_preset": "Acme PLA Matte",
            "ams_id": 0,
            "tray_id": 2,
            "nozzle_diameter": "0.4",
            "queue_item_id": item.id,
            **overrides,
        }
        cal = FilamentCalibration(**fields)
        db_session.add(cal)
        await db_session.commit()
        return cal

    return _make


async def _save(db, cal, **overrides):
    fields = {"k_value": 0.024, "replace_slot_id": None, "photo": None, **overrides}
    return await svc.save_result(db, None, cal.id, **fields)


async def _refused(db, cal, **overrides) -> int:
    with pytest.raises(HTTPException) as exc:
        await _save(db, cal, **overrides)
    return exc.value.status_code


async def _stored_status(db, cal) -> str:
    await db.refresh(cal)
    return cal.status


async def test_save_result_writes_k_and_stores_uploaded_photo(db_session, env, make_cal):
    cal = await make_cal()

    saved = await _save(db_session, cal, photo=("image/jpeg", JPEG), replace_slot_id=3)

    assert (saved.status, saved.result_value, saved.photo_source) == ("saved", 0.024, "upload")
    assert (env.base_dir / saved.photo_path).read_bytes() == JPEG
    assert saved.completed_at is not None
    assert '"replaced": "old"' in saved.result_json
    call = env.write.await_args.kwargs
    assert (call["filament_id"], call["k_value"], call["replace_slot_id"]) == ("Pabc", 0.024, 3)
    assert (call["ams_id"], call["tray_id"], call["nozzle_diameter"]) == (0, 2, "0.4")
    assert call["name"].startswith("Acme PLA Matte PA 20")
    assert saved.kprofile_name == call["name"]
    env.camera.assert_not_awaited()


async def test_save_result_reports_a_profile_that_was_not_selected(db_session, env, make_cal):
    env.write.return_value = WriteOutcome(cali_idx=None, selected=False, replaced=None)
    assert (await _save(db_session, await make_cal())).status == "saved_not_selected"


async def test_save_result_uses_camera_when_no_photo(db_session, env, make_cal):
    env.camera.return_value = JPEG
    saved = await _save(db_session, await make_cal())
    assert saved.photo_source == "camera"
    assert (env.base_dir / saved.photo_path).read_bytes() == JPEG

    env.camera.return_value = None
    saved = await _save(db_session, await make_cal())
    assert (saved.photo_path, saved.photo_source, saved.status) == (None, None, "saved")


async def test_a_photo_that_cannot_be_stored_does_not_lose_the_result(db_session, env, make_cal):
    (env.base_dir / "calibrations").write_text("in the way")
    saved = await _save(db_session, await make_cal(), photo=("image/png", PNG))
    assert (saved.status, saved.photo_path) == ("saved", None)


async def test_save_result_rejects_twice_and_after_discard(db_session, env, make_cal):
    cal = await make_cal()
    await _save(db_session, cal)
    env.write.reset_mock()
    assert await _refused(db_session, cal) == 409

    discarded = await make_cal()
    assert (await svc.discard(db_session, discarded.id)).status == "discarded"
    assert await _refused(db_session, discarded) == 409
    env.write.assert_not_awaited()


async def test_a_double_tap_writes_once(test_engine, db_session, env, make_cal):
    """Two requests at once, each with its own session: the second must see the first one's result."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    cal = await make_cal()
    entered = asyncio.Event()

    async def slow_write(*_args, **_kwargs):
        entered.set()
        await asyncio.sleep(0.05)
        return WriteOutcome(cali_idx=7, selected=True, replaced=None)

    env.write.side_effect = slow_write
    maker = async_sessionmaker(test_engine, expire_on_commit=False)
    async with maker() as one, maker() as two:
        first = asyncio.create_task(_save(one, cal))
        await entered.wait()
        assert await _refused(two, cal) == 409
        assert (await first).status == "saved"
    assert env.write.await_count == 1


@pytest.mark.parametrize("queue_status", ["pending", "printing", "failed", "cancelled"])
async def test_save_result_before_print_finished_is_409(db_session, env, make_cal, queue_status):
    assert await _refused(db_session, await make_cal(queue_status)) == 409
    env.write.assert_not_awaited()


async def test_save_result_printer_offline_keeps_printed(db_session, env, make_cal):
    cal = await make_cal()
    env.client.state.connected = False

    assert await _refused(db_session, cal, photo=("image/jpeg", JPEG)) == 400

    assert await _stored_status(db_session, cal) == "printed"
    assert list(env.base_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("photo", "status"),
    [
        (("image/jpeg", JPEG + b"\0" * photo_svc.PHOTO_MAX_BYTES), 413),
        (("image/heic", JPEG), 415),
        (("text/html", b"<html>"), 415),
        (("image/jpeg", b"<html>not a picture"), 415),
    ],
)
async def test_photo_too_large_or_wrong_type_rejected_before_printer(db_session, env, make_cal, photo, status):
    cal = await make_cal()
    assert await _refused(db_session, cal, photo=photo) == status
    env.write.assert_not_awaited()


@pytest.mark.parametrize(("data", "ext"), [(JPEG, ".jpg"), (PNG, ".png"), (WEBP, ".webp")])
def test_photo_extension_follows_the_content(data, ext):
    """Phones label files freely; the bytes decide what it is served as."""
    assert photo_svc.validate_photo("image/jpeg", data) == ext


@pytest.mark.parametrize("k_value", [0, -0.01, 2.01, float("nan")])
async def test_an_impossible_k_is_rejected(db_session, env, make_cal, k_value):
    assert await _refused(db_session, await make_cal(), k_value=k_value) == 422
    env.write.assert_not_awaited()


async def test_table_full_propagates_and_keeps_status(db_session, env, make_cal):
    cal = await make_cal()
    env.write.side_effect = KProfileTableFull([])

    with pytest.raises(KProfileTableFull):
        await _save(db_session, cal, photo=("image/jpeg", JPEG))

    assert await _stored_status(db_session, cal) == "printed"
    assert list(env.base_dir.iterdir()) == []
    # And it can be tried again.
    env.write.side_effect = None
    assert (await _save(db_session, cal, replace_slot_id=1)).status == "saved"


@pytest.mark.parametrize(
    ("error", "status"),
    [(ValueError("gone"), 409), (KProfileWriteError("refused"), 502), (KProfileReadError("silent"), 504)],
)
async def test_a_failed_write_can_be_retried(db_session, env, make_cal, error, status):
    cal = await make_cal()
    env.write.side_effect = error
    assert await _refused(db_session, cal) == status
    assert await _stored_status(db_session, cal) == "printed"


async def test_unknown_calibration_is_404(db_session, env):
    with pytest.raises(HTTPException) as exc:
        await svc.save_result(db_session, None, 999, k_value=0.02, replace_slot_id=None, photo=None)
    assert exc.value.status_code == 404


async def test_a_saved_result_cannot_be_discarded(db_session, env, make_cal):
    cal = await make_cal()
    await _save(db_session, cal)
    with pytest.raises(HTTPException) as exc:
        await svc.discard(db_session, cal.id)
    assert exc.value.status_code == 409


async def test_a_finished_print_is_remembered_when_its_queue_item_goes(db_session, make_cal):
    cal = await make_cal()
    [(_, status, queue_status)] = await svc.with_status(db_session, [cal])
    assert (status, queue_status) == ("printed", "completed")

    await db_session.delete(await db_session.get(PrintQueueItem, cal.queue_item_id))
    await db_session.commit()
    await db_session.refresh(cal)

    assert [(s, q) for _, s, q in await svc.with_status(db_session, [cal])] == [("printed", None)]


async def test_suggest_returns_latest_values_for_type_and_nozzle(db_session, make_cal):
    start = datetime(2026, 1, 1)
    rows = [
        {"result_value": 0.020},
        {"result_value": 0.022, "material_type": "pla", "status": "saved_not_selected"},
        {"result_value": 0.030, "material_type": "PETG"},
        {"result_value": 0.031, "nozzle_diameter": "0.6"},
        {"result_value": 0.032, "mode": "fan_tower"},
        {"result_value": None, "status": "discarded"},
        {"result_value": 0.024},
    ]
    for i, row in enumerate(rows):
        await make_cal(**{"status": "saved", "completed_at": start + timedelta(days=i), **row})

    assert await svc.suggest(db_session, "PLA", "0.4") == [0.024, 0.022, 0.020]
    assert await svc.suggest(db_session, "PLA", "0.4", limit=1) == [0.024]


async def test_camera_fallback_is_none_when_the_camera_fails(monkeypatch):
    from fastapi.responses import Response

    from backend.app.models.printer import Printer

    printer = Printer(id=1, name="p", serial_number="SN-TEST", ip_address="192.0.2.10", access_code="x")
    monkeypatch.setattr(photo_svc, "_snapshot_response", AsyncMock(return_value=Response(content=JPEG)))
    assert await photo_svc.camera_fallback(printer) == JPEG
    monkeypatch.setattr(photo_svc, "_snapshot_response", AsyncMock(side_effect=HTTPException(503, "busy")))
    assert await photo_svc.camera_fallback(printer) is None


async def test_reading_the_status_does_not_undo_a_discard(test_engine, db_session, env, make_cal):
    """The list read the row as finished while the user was discarding it."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    cal = await make_cal()
    async with async_sessionmaker(test_engine, expire_on_commit=False)() as reader:
        seen = await reader.get(FilamentCalibration, cal.id)
        await reader.commit()
        await svc.discard(db_session, cal.id)

        assert [(s, q) for _, s, q in await svc.with_status(reader, [seen])] == [("discarded", "completed")]

    assert await _stored_status(db_session, cal) == "discarded"

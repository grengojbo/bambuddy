"""Starting a PA pattern: slot checks, slicing, library, queue."""

import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.app.core.printer_scope import ALL_PRINTERS
from backend.app.models import FilamentCalibration, LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.schemas.filament_calibration import PAPatternSpec, PAPatternStartRequest
from backend.app.schemas.slicer import PresetRef
from backend.app.services import filament_calibration as svc
from backend.app.services.slicer_api import SlicerApiServerError, SlicerInputError, SlicerTimeoutError

PROFILES = {
    "printer": {"name": "Bambu Lab P1S 0.4 nozzle", "printer_model": "Bambu Lab P1S", "nozzle_diameter": ["0.4"]},
    "process": {"name": "0.20mm Standard @BBL X1C", "wall_loops": "2"},
    "filament": {"name": "Acme PLA Matte @BBL P1S", "filament_type": ["PLA"]},
}

TRAY = {
    "id": "2",
    "tray_info_idx": "GFL99",
    "tray_type": "PLA",
    "tray_sub_brands": "Generic PLA",
    "tray_color": "FF8800FF",
    "nozzle_temp_min": "190",
    "nozzle_temp_max": "230",
}


def _state(tray=TRAY, vt_tray=None, nozzle="0.4"):
    return SimpleNamespace(
        connected=True,
        raw_data={"ams": [{"id": "0", "tray": [tray] if tray else []}], "vt_tray": vt_tray or []},
        nozzles=[SimpleNamespace(nozzle_diameter=nozzle, nozzle_type="HS01")],
        ams_extruder_map={},
        ams_switch_inlet={},
        nozzle_rack=[],
    )


class _Env:
    """What the service talks to, faked at its edges."""

    def __init__(self, db):
        self.db = db
        self.client = SimpleNamespace(state=_state(), _is_dual_nozzle=False)
        self.sliced = []
        self.slice_error = None
        self.saved = []
        self.queued = []
        self.queue_error = None
        self.api_urls = []
        self.closed = 0


@pytest.fixture
def env(db_session, monkeypatch):
    env = _Env(db_session)

    class FakeSlicer:
        def __init__(self, url, **kwargs):
            env.api_urls.append(url)

        async def slice_with_profiles(self, **kwargs):
            env.sliced.append(kwargs)
            if env.slice_error:
                raise env.slice_error
            return SimpleNamespace(content=b"sliced", print_time_seconds=600)

        async def close(self):
            env.closed += 1

    async def fake_resolve(db, user, ref, slot):
        return json.dumps(PROFILES[slot])

    async def fake_save(db, **kwargs):
        env.saved.append(kwargs)
        row = LibraryFile(filename=kwargs["filename"], file_path="library/x.3mf", file_type="gcode.3mf", file_size=6)
        db.add(row)
        await db.commit()
        return row, False

    async def fake_add(data, db, current_user, printer_scope, review_required, actor):
        if env.queue_error:
            raise env.queue_error
        env.queued.append(
            SimpleNamespace(data=data, printer_scope=printer_scope, review_required=review_required, actor=actor)
        )
        item = PrintQueueItem(printer_id=data.printer_id, library_file_id=data.library_file_id, status="pending")
        db.add(item)
        await db.commit()
        return SimpleNamespace(id=item.id)

    monkeypatch.setattr(svc, "SlicerApiService", FakeSlicer)
    monkeypatch.setattr(svc, "resolve_preset_ref", fake_resolve)
    monkeypatch.setattr(svc, "save_3mf_bytes_to_library", fake_save)
    monkeypatch.setattr(svc, "add_to_queue", fake_add)
    monkeypatch.setattr(
        svc,
        "printer_manager",
        SimpleNamespace(get_client=lambda _id: env.client, get_status=lambda _id: env.client.state),
    )
    return env


def _request(printer_id, **overrides):
    fields = {
        "printer_id": printer_id,
        "ams_id": 0,
        "tray_id": 2,
        "printer_preset": PresetRef(source="standard", id="Bambu Lab P1S 0.4 nozzle"),
        "process_preset": PresetRef(source="standard", id="0.20mm Standard @BBL X1C"),
        "filament_preset": PresetRef(source="standard", id="Acme PLA Matte @BBL P1S"),
        **overrides,
    }
    return PAPatternStartRequest(**fields)


CTX = svc.QueueCallContext(printer_scope=ALL_PRINTERS, review_required=True, actor=None)


async def _start(env, printer, **overrides):
    return await svc.start_pa_pattern(env.db, None, _request(printer.id, **overrides), queue_ctx=CTX)


async def _rejected(env, printer, **overrides) -> HTTPException:
    with pytest.raises(HTTPException) as exc:
        await _start(env, printer, **overrides)
    assert env.sliced == []
    assert env.queued == []
    return exc.value


async def test_start_slices_saves_and_queues_with_flow_cali_off(env, printer_factory):
    printer = await printer_factory(model="P1S")

    cal = await _start(env, printer)

    [job] = env.queued
    assert job.data.flow_cali == "off"
    assert job.data.label == "PA calibration"
    assert job.data.printer_id == printer.id
    assert job.data.ams_mapping == [2]
    assert job.review_required is True
    assert job.printer_scope is ALL_PRINTERS
    [saved] = env.saved
    assert saved["file_bytes"] == b"sliced"
    assert saved["source_type"] == "calibration"
    assert saved["filename"].startswith("PA pattern PLA ")
    assert saved["filename"].endswith(".gcode.3mf")

    row = await env.db.get(FilamentCalibration, cal.id)
    assert row.library_file_id == job.data.library_file_id
    assert row.queue_item_id is not None
    assert (row.mode, row.status, row.material_type, row.filament_id) == ("pa_pattern", "queued", "PLA", "GFL99")
    assert (row.ams_id, row.tray_id, row.nozzle_diameter) == (0, 2, "0.4")
    assert row.filament_preset == "Acme PLA Matte"
    params = json.loads(row.params_json)
    assert params["end"] == 0.08
    assert params["bed_type"] == "Textured PEI Plate"
    assert params["filament_preset"] == {"source": "standard", "id": "Acme PLA Matte @BBL P1S"}
    assert env.closed == 1


@pytest.mark.parametrize(
    "settings_id",
    [
        '"Boze PETG Basic @Bambu Lab P1S 0.4 nozzle"',  # Bambu Cloud quotes it
        "Boze PETG Basic @Bambu Lab P1S 0.4 nozzle",
        ["Boze PETG Basic @Bambu Lab P1S 0.4 nozzle"],
    ],
)
async def test_start_names_a_preset_that_has_no_name_field(env, printer_factory, monkeypatch, settings_id):
    """A Bambu Cloud preset keeps its name outside the settings the resolver returns."""
    monkeypatch.setitem(PROFILES, "filament", {"type": "filament", "filament_settings_id": settings_id})

    cal = await _start(env, await printer_factory(model="P1S"))

    assert (await env.db.get(FilamentCalibration, cal.id)).filament_preset == "Boze PETG Basic"


@pytest.mark.parametrize("settings_id", [None, "", '""', [], [None], 7])
async def test_start_falls_back_when_the_preset_has_no_name_at_all(env, printer_factory, monkeypatch, settings_id):
    monkeypatch.setitem(PROFILES, "filament", {"type": "filament", "filament_settings_id": settings_id})

    cal = await _start(env, await printer_factory(model="P1S"))

    expected = TRAY.get("tray_sub_brands") or TRAY["tray_type"]
    assert (await env.db.get(FilamentCalibration, cal.id)).filament_preset == expected


async def test_start_applies_pa_pattern_overrides(env, printer_factory):
    await _start(env, await printer_factory(model="P1S"), bed_type="Cool Plate")

    [call] = env.sliced
    process = json.loads(call["process_profile_json"])
    assert process["line_width"] == "0.4500"
    assert process["wall_loops"] == "3"
    # The slicer reads the plate from the process profile, not from the 3MF.
    assert process["curr_bed_type"] == "Cool Plate"
    assert json.loads(call["printer_profile_json"])["resonance_avoidance"] == "0"
    [filament] = [json.loads(f) for f in call["filament_profile_jsons"]]
    assert filament["filament_wipe"] == ["0"]
    # Without it every slice comes out Bambu green (#2977).
    assert filament["filament_colour"] == ["#FF8800"]
    assert call["export_3mf"] is True


@pytest.mark.parametrize(("preferred", "expected"), [(None, "http://studio.test"), ("orcaslicer", "http://orca.test")])
async def test_start_uses_the_preferred_slicer(env, printer_factory, preferred, expected):
    from backend.app.models.settings import Settings

    env.db.add(Settings(key="bambu_studio_api_url", value="http://studio.test"))
    env.db.add(Settings(key="orcaslicer_api_url", value="http://orca.test"))
    if preferred:
        env.db.add(Settings(key="preferred_slicer", value=preferred))
    await env.db.commit()

    await _start(env, await printer_factory(model="P1S"))

    assert env.api_urls == [expected]


@pytest.mark.parametrize("tray", [None, {**TRAY, "tray_info_idx": ""}, {**TRAY, "tray_type": ""}])
async def test_start_rejects_empty_slot(env, printer_factory, tray):
    env.client.state = _state(tray=tray)
    exc = await _rejected(env, await printer_factory(model="P1S"))
    assert exc.status_code == 400
    assert "filament" in exc.detail


async def test_start_rejects_disconnected_printer(env, printer_factory):
    env.client.state.connected = False
    assert (await _rejected(env, await printer_factory(model="P1S"))).status_code == 400
    env.client = None
    assert (await _rejected(env, await printer_factory(model="P1S"))).status_code == 400


async def test_start_rejects_dual_nozzle_printer(env, printer_factory):
    assert (await _rejected(env, await printer_factory(model="P1S", nozzle_count=2))).status_code == 400
    assert (await _rejected(env, await printer_factory(model="H2D"))).status_code == 400


async def test_start_rejects_unknown_printer(env):
    with pytest.raises(HTTPException) as exc:
        await svc.start_pa_pattern(env.db, None, _request(999), queue_ctx=CTX)
    assert exc.value.status_code == 404


async def test_start_rejects_a_preset_for_another_printer(env, printer_factory):
    assert (await _rejected(env, await printer_factory(model="A1 Mini"))).status_code == 400


async def test_start_rejects_a_preset_for_another_nozzle(env, printer_factory):
    env.client.state = _state(nozzle="0.6")
    exc = await _rejected(env, await printer_factory(model="P1S"))
    assert exc.status_code == 400
    assert "0.6" in exc.detail


@pytest.mark.parametrize("step", [0.001, 0.0000001])
async def test_start_rejects_a_range_wider_than_the_bed(env, printer_factory, step):
    """The pattern is drawn as raw moves: the slicer does not check them against the bed."""
    exc = await _rejected(env, await printer_factory(model="P1S"), spec=PAPatternSpec(step=step))
    assert exc.status_code == 400
    assert "bed" in exc.detail


@pytest.mark.parametrize(
    ("model", "corner", "excluded"),
    [
        ("P1S", "256x256", ["0x0", "18x0", "18x28", "0x28"]),
        ("P2S", "256x256", []),
        ("A1 Mini", "180x180", []),
        ("H2S", "340x320", []),
    ],
)
async def test_start_bakes_the_printers_own_bed(env, printer_factory, monkeypatch, model, corner, excluded):
    """A bed other than the project's makes the slicer move the cube, but not the custom G-code."""
    monkeypatch.setattr(svc, "_check_printer_preset", lambda *_: None)
    await _start(env, await printer_factory(model=model))
    with zipfile.ZipFile(io.BytesIO(env.sliced[0]["model_bytes"])) as z:
        project = json.loads(z.read("Metadata/project_settings.config"))
    assert project["printable_area"][2] == corner
    assert project["bed_exclude_area"] == excluded


async def test_start_maps_external_spool(env, printer_factory):
    env.client.state = _state(tray=None, vt_tray=[{**TRAY, "id": "254"}])

    cal = await _start(env, await printer_factory(model="P1S"), ams_id=255, tray_id=0)

    assert env.queued[0].data.ams_mapping == [254]
    assert (cal.ams_id, cal.tray_id) == (255, 0)


async def test_start_maps_a_slot_of_the_second_ams(env, printer_factory):
    env.client.state.raw_data["ams"] = [{"id": "0", "tray": []}, {"id": "1", "tray": [TRAY]}]
    await _start(env, await printer_factory(model="P1S"), ams_id=1, tray_id=2)
    assert env.queued[0].data.ams_mapping == [6]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (SlicerInputError("bad profile"), 400),
        (SlicerTimeoutError("too slow"), 504),
        (SlicerApiServerError("crashed"), 502),
    ],
)
async def test_a_failed_slice_queues_nothing(env, printer_factory, error, status):
    env.slice_error = error
    with pytest.raises(HTTPException) as exc:
        await _start(env, await printer_factory(model="P1S"))
    assert exc.value.status_code == status
    assert env.queued == []
    assert env.saved == []
    assert env.closed == 1


def test_an_unknown_plate_is_refused():
    """The slicer takes any name and slices it as Cool Plate (#3359)."""
    with pytest.raises(ValidationError):
        _request(1, bed_type="Kitchen Table")


async def test_billing_without_a_cost_center_is_refused_before_slicing(env, printer_factory):
    from backend.app.models.finance import CostCenter
    from backend.app.models.settings import Settings

    env.db.add(Settings(key="billing_enabled", value="true"))
    center = CostCenter(name="Lab")
    env.db.add(center)
    await env.db.commit()
    printer = await printer_factory(model="P1S")

    assert (await _rejected(env, printer)).status_code == 400

    await _start(env, printer, cost_center_id=center.id)
    assert env.queued[0].data.cost_center_id == center.id


async def test_a_refused_job_leaves_no_file_behind(env, printer_factory, tmp_path, monkeypatch):
    from sqlalchemy import select

    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir()
    (tmp_path / "library" / "x.3mf").write_bytes(b"sliced")
    env.queue_error = HTTPException(403, "This filament is not allowed")

    with pytest.raises(HTTPException) as exc:
        await _start(env, await printer_factory(model="P1S"))

    assert exc.value.status_code == 403
    assert (await env.db.scalars(select(LibraryFile))).all() == []
    assert not (tmp_path / "library" / "x.3mf").exists()


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("Bambu Lab P1S 0.4 nozzle", 0.4),
        ("Bambu Lab P1S 0.25 nozzle", 0.25),
        ("Bambu Lab P1S 1 nozzle", 1.0),
        ("My P1S", None),
        ("0" * 50_000, None),
    ],
)
def test_nozzle_is_read_from_a_bundled_presets_name(name, size):
    """The last name is user input a backtracking pattern takes minutes over."""
    assert svc._profile_nozzle(json.dumps({"name": name})) == size


def test_a_presets_printer_is_read_from_its_name_in_linear_time():
    """The name is user input; a long run of spaces took the pattern a minute."""
    import time

    started = time.monotonic()
    svc._check_printer_preset(json.dumps({"name": "x" + " " * 50_000 + "y"}), "P1S", 0.4)
    assert time.monotonic() - started < 1

    with pytest.raises(HTTPException):
        svc._check_printer_preset(json.dumps({"name": "# Bambu Lab A1 mini  0.4  nozzle"}), "P1S", 0.4)

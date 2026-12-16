"""Tests for the nozzle-hardness guard.

An abrasive filament (carbon or glass filled) wears a stainless nozzle out in a
few prints. The slicer stores what each filament needs as
``required_nozzle_HRC`` in the project settings, and Bambu Studio compares it
with the nozzle's hardness from its ``nozzle_info.json``. The scheduler makes
the same comparison before upload. Fail-safe like the diameter guard: only a
positive mismatch blocks, never missing data.
"""

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.nozzle_hardness import (
    nozzle_hardness_message,
    plate_hrc_requirements,
)
from backend.tests.unit.test_scheduler_nozzle_mismatch import (  # noqa: F401 - archive_case is a fixture
    _run_start_print,
    archive_case,
)


def _state(*types: str, rack: list[dict] | None = None):
    return SimpleNamespace(
        nozzles=[SimpleNamespace(nozzle_type=t, nozzle_diameter="0.4") for t in types],
        nozzle_rack=rack or [],
    )


def _req(slot: int, ftype: str, hrc: int) -> dict:
    return {"slot_id": slot, "type": ftype, "hrc": hrc}


def _3mf(tmp_path: Path, settings: dict | None, plates: dict[int, list[tuple[int, str, float]]]) -> Path:
    """A minimal sliced 3MF: project settings and slice_info with used filaments per plate."""
    path = tmp_path / "job.gcode.3mf"
    xml = ["<?xml version='1.0' encoding='UTF-8'?><config>"]
    for index, filaments in plates.items():
        xml.append(f"<plate><metadata key='index' value='{index}'/>")
        for fid, ftype, grams in filaments:
            xml.append(f"<filament id='{fid}' type='{ftype}' color='#000000' used_g='{grams}' used_m='1'/>")
        xml.append("</plate>")
    xml.append("</config>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", "".join(xml))
        if settings is not None:
            zf.writestr("Metadata/project_settings.config", json.dumps(settings))
    return path


# ---------------------------------------------------------------------------
# nozzle_hardness_message
# ---------------------------------------------------------------------------


def test_abrasive_filament_on_stainless_blocks():
    msg = nozzle_hardness_message(_state("stainless_steel", ""), [_req(1, "PLA-CF", 40)])
    assert msg is not None
    assert "PLA-CF" in msg
    assert "HRC 40" in msg
    assert "stainless_steel" in msg


def test_abrasive_filament_on_hardened_passes():
    assert nozzle_hardness_message(_state("hardened_steel", ""), [_req(1, "PETG-CF", 40)]) is None


def test_plain_filament_on_stainless_passes():
    assert nozzle_hardness_message(_state("stainless_steel"), [_req(1, "PLA", 3), _req(2, "PETG", 3)]) is None


def test_only_the_offending_filaments_are_named():
    msg = nozzle_hardness_message(_state("stainless_steel"), [_req(1, "PLA", 3), _req(2, "PA-CF", 40)])
    assert msg is not None
    assert "PA-CF" in msg
    assert "PLA," not in msg and "PLA (" not in msg


def test_either_nozzle_of_a_dual_printer_is_enough():
    assert nozzle_hardness_message(_state("stainless_steel", "hardened_steel"), [_req(1, "PLA-CF", 40)]) is None


def test_a_hardened_nozzle_in_the_rack_counts():
    rack = [{"id": 16, "type": "hardened_steel", "diameter": "0.4"}]
    assert nozzle_hardness_message(_state("stainless_steel", rack=rack), [_req(1, "PLA-CF", 40)]) is None


def test_unknown_nozzle_type_is_failsafe():
    # H2-series hotends report codes such as "HS01"; their hardness is not in the table.
    assert nozzle_hardness_message(_state("HS01"), [_req(1, "PLA-CF", 40)]) is None
    assert nozzle_hardness_message(_state("stainless_steel", "HH01"), [_req(1, "PLA-CF", 40)]) is None


def test_no_reported_nozzle_is_failsafe():
    assert nozzle_hardness_message(_state("", ""), [_req(1, "PLA-CF", 40)]) is None
    assert nozzle_hardness_message(None, [_req(1, "PLA-CF", 40)]) is None
    assert nozzle_hardness_message(SimpleNamespace(), [_req(1, "PLA-CF", 40)]) is None


def test_no_requirements_pass():
    assert nozzle_hardness_message(_state("stainless_steel"), []) is None


# ---------------------------------------------------------------------------
# plate_hrc_requirements
# ---------------------------------------------------------------------------


def test_requirements_of_the_filaments_used_on_the_plate(tmp_path):
    path = _3mf(
        tmp_path,
        {"required_nozzle_HRC": ["3", "40", "3"], "filament_type": ["PLA", "PLA-CF", "PETG"]},
        {1: [(1, "PLA", 5.0)], 2: [(2, "PLA-CF", 12.0), (3, "PETG", 1.0)]},
    )
    assert plate_hrc_requirements(path, 1) == [_req(1, "PLA", 3)]
    assert plate_hrc_requirements(path, 2) == [_req(2, "PLA-CF", 40), _req(3, "PETG", 3)]


def test_requirements_without_the_setting_are_empty(tmp_path):
    path = _3mf(tmp_path, {"filament_type": ["PLA-CF"]}, {1: [(1, "PLA-CF", 5.0)]})
    assert plate_hrc_requirements(path, 1) == []


def test_requirements_without_project_settings_are_empty(tmp_path):
    path = _3mf(tmp_path, None, {1: [(1, "PLA-CF", 5.0)]})
    assert plate_hrc_requirements(path, 1) == []


def test_unparsable_values_are_skipped(tmp_path):
    path = _3mf(
        tmp_path,
        {"required_nozzle_HRC": ["x", "40"], "filament_type": ["PLA", "PLA-CF"]},
        {1: [(1, "PLA", 5.0), (2, "PLA-CF", 5.0)]},
    )
    assert plate_hrc_requirements(path, 1) == [_req(2, "PLA-CF", 40)]


def test_missing_or_broken_file_is_empty(tmp_path):
    assert plate_hrc_requirements(tmp_path / "nope.3mf", 1) == []
    broken = tmp_path / "broken.3mf"
    broken.write_bytes(b"not a zip")
    assert plate_hrc_requirements(broken, 1) == []


# ---------------------------------------------------------------------------
# End-to-end: the guard fires inside _start_print BEFORE upload
# ---------------------------------------------------------------------------


def _write_abrasive_3mf(path: Path) -> None:
    path.unlink()
    built = _3mf(
        path.parent,
        {"required_nozzle_HRC": ["40"], "filament_type": ["PLA-CF"]},
        {1: [(1, "PLA-CF", 12.0)]},
    )
    built.rename(path)


async def _start_with_nozzle(ctx, nozzle_type: str) -> None:
    # _run_start_print's status carries diameters only; the type is what this guard reads.
    with patch("backend.app.services.nozzle_hardness._reachable_nozzle_types", return_value=[nozzle_type]):
        await _run_start_print(ctx, installed_nozzles=["0.4"])


@pytest.mark.asyncio
async def test_start_print_blocks_abrasive_filament_on_stainless(archive_case):
    ctx = await archive_case(sliced_nozzle=0.4)
    _write_abrasive_3mf(ctx.archive_abs)
    await _start_with_nozzle(ctx, "stainless_steel")

    async with ctx.session_maker() as db:
        item = await db.get(PrintQueueItem, ctx.queue_item_id)
    assert item.status == "failed"
    assert "PLA-CF (HRC 40)" in item.error_message
    ctx.upload.assert_not_called()
    ctx.start_print.assert_not_called()


@pytest.mark.asyncio
async def test_start_print_proceeds_with_abrasive_filament_on_hardened(archive_case):
    ctx = await archive_case(sliced_nozzle=0.4)
    _write_abrasive_3mf(ctx.archive_abs)
    await _start_with_nozzle(ctx, "hardened_steel")

    async with ctx.session_maker() as db:
        item = await db.get(PrintQueueItem, ctx.queue_item_id)
    assert item.status != "failed"
    ctx.start_print.assert_called_once()

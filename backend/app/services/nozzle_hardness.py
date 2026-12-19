"""Nozzle-hardness guard: an abrasive filament must not go out to a soft nozzle.

Carbon- and glass-filled filaments wear a stainless nozzle out in a few prints.
The slicer stores what each filament needs as ``required_nozzle_HRC`` (one entry
per filament) in ``Metadata/project_settings.config``; Bambu Studio's own
profiles give 40 to PLA-CF and PETG-CF and 3 to PLA and PETG. Bambu Studio
compares it with the nozzle's hardness from ``resources/info/nozzle_info.json``
and warns. The printer reports its nozzle as ``nozzle_type`` (set on the
printer), so the scheduler can make the same comparison before upload.

Fail-safe like the diameter guard (#1899): a file without the setting, a
nozzle type that is not in the table, or a printer that reported no nozzle
never blocks. Only a positive mismatch does.
"""

from __future__ import annotations

import json
import logging
import zipfile
from pathlib import Path

from backend.app.services.bambu_mqtt import _RACK_NOZZLE_IDS
from backend.app.services.filament_requirements import extract_filament_requirements

logger = logging.getLogger(__name__)

# Bambu Studio resources/info/nozzle_info.json ("nozzle_hrc"), version 1.0.0.3.
NOZZLE_HRC: dict[str, int] = {
    "hardened_steel": 55,
    "stainless_steel": 20,
    "tungsten_carbide": 85,
    "brass": 2,
}

_PROJECT_SETTINGS = "Metadata/project_settings.config"


def plate_hrc_requirements(file_path: Path, plate_id: int | None) -> list[dict]:
    """``[{slot_id, type, hrc}]`` for the filaments the plate uses, [] when unknown.

    ``required_nozzle_HRC`` is indexed by filament (slot 1 is entry 0), like
    every per-filament list of the project settings. Only filaments that
    ``slice_info.config`` lists as used on the plate count. Never raises.
    """
    try:
        used = extract_filament_requirements(file_path, plate_id)
        if not used:
            return []
        with zipfile.ZipFile(file_path, "r") as zf:
            if _PROJECT_SETTINGS not in zf.namelist():
                return []
            settings = json.loads(zf.read(_PROJECT_SETTINGS).decode())
    except Exception as exc:
        logger.debug("No nozzle hardness requirements in %s: %s", file_path, exc)
        return []
    required = settings.get("required_nozzle_HRC")
    if not isinstance(required, list):
        return []
    out: list[dict] = []
    for filament in used:
        index = filament["slot_id"] - 1
        if not 0 <= index < len(required):
            continue
        try:
            hrc = int(str(required[index]).strip())
        except (TypeError, ValueError):
            continue
        out.append({"slot_id": filament["slot_id"], "type": filament.get("type", ""), "hrc": hrc})
    return out


def _reachable_nozzle_types(status) -> list[str]:
    """Types of the mounted nozzles and of those in a tool-changer rack, empty ones skipped."""
    types = [str(getattr(n, "nozzle_type", "") or "").strip() for n in (getattr(status, "nozzles", None) or [])]
    for entry in getattr(status, "nozzle_rack", None) or []:
        if not isinstance(entry, dict):
            continue
        try:
            in_rack = int(entry.get("id")) in _RACK_NOZZLE_IDS
        except (TypeError, ValueError):
            continue
        if in_rack:
            # PrinterState spells it "type"; the REST schema renames it to "nozzle_type".
            types.append(str(entry.get("type") or entry.get("nozzle_type") or "").strip())
    return [t for t in types if t]


def nozzle_hardness_message(status, required: list[dict]) -> str | None:
    """An actionable error when no reachable nozzle is hard enough, else None.

    Compared against the hardest reachable nozzle, as the diameter guard
    accepts a match on either hotend. Any reachable nozzle of a type outside
    the table makes the answer unknown, so nothing is blocked.
    """
    types = _reachable_nozzle_types(status)
    if not types or not required or any(t not in NOZZLE_HRC for t in types):
        return None
    hardest = max(types, key=lambda t: NOZZLE_HRC[t])
    offending = [r for r in required if r["hrc"] > NOZZLE_HRC[hardest]]
    if not offending:
        return None
    needs = ", ".join(f"{r['type'] or 'slot ' + str(r['slot_id'])} (HRC {r['hrc']})" for r in offending)
    return (
        f"File needs a harder nozzle: {needs}, but the printer has {hardest} (HRC {NOZZLE_HRC[hardest]}). "
        f"Fit a hardened nozzle and set its type on the printer, or re-slice with a non-abrasive filament."
    )

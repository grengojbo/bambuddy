"""Write a calibrated K to the printer and select it on the slot.

A P1S keeps a small K table and gives no sign of its limit, so the table is read
back after every write. No profile is removed but the filament's own, or one the
user named.
"""

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.printers import configure_ams_slot
from backend.app.models.slot_preset import SlotPresetMapping
from backend.app.models.user import User
from backend.app.schemas.filament_calibration import ReplaceCandidate
from backend.app.services.bambu_mqtt import BambuMQTTClient, KProfile, KProfileReadError
from backend.app.services.filament_calibration_slot import loaded_filament_ids, slot_tray
from backend.app.services.slot_nozzle import resolve_slot_nozzle

logger = logging.getLogger(__name__)

_READ_BACK_ATTEMPTS = 5


class KProfileTableFull(Exception):
    """The printer did not take a new profile; one of ``candidates`` has to go."""

    def __init__(self, candidates: list[ReplaceCandidate]):
        super().__init__("The printer's K-profile table is full")
        self.candidates = candidates


class KProfileWriteError(Exception):
    """The K is not on the printer: refused, not sent, or not in the table afterwards."""


@dataclass(frozen=True)
class WriteOutcome:
    """``cali_idx`` None: sent, but not seen in the table. ``replaced``: the removed profile's name."""

    cali_idx: int | None
    selected: bool
    replaced: str | None


async def replace_candidates(client: BambuMQTTClient, printer_state, nozzle_diameter: str) -> list[ReplaceCandidate]:
    """Every profile for this nozzle, the first one no loaded slot needs marked as suggested."""
    loaded = loaded_filament_ids(printer_state)
    table = await client.get_kprofiles(nozzle_diameter)
    suggested = next((p.slot_id for p in table if p.filament_id not in loaded), None)
    return [
        ReplaceCandidate(
            slot_id=p.slot_id,
            name=p.name,
            filament_id=p.filament_id,
            k_value=p.k_value,
            suggested=p.slot_id == suggested,
        )
        for p in table
    ]


async def write_and_select(
    db: AsyncSession,
    user: User | None,
    *,
    printer_id: int,
    client: BambuMQTTClient,
    ams_id: int,
    tray_id: int,
    filament_id: str,
    name: str,
    k_value: float,
    nozzle_diameter: str,
    replace_slot_id: int | None,
) -> WriteOutcome:
    """Write the profile, find it in the table, select it on the slot.

    Replaces ``replace_slot_id`` when given, else the filament's own profile.

    Raises:
        ValueError: ``replace_slot_id`` is not in the printer's table.
        KProfileTableFull: the new profile did not land and nothing was replaced.
        KProfileWriteError: the K is not on the printer; says what became of the replaced profile.
        KProfileReadError: the table could not be read before the write.
    """
    table = await client.get_kprofiles(nozzle_diameter)
    if replace_slot_id is not None:
        old = next((p for p in table if p.slot_id == replace_slot_id), None)
        if old is None:
            raise ValueError("The profile to replace is no longer in the printer's table")
    else:
        old = _own_profile(table, filament_id, slot_tray(client.state, ams_id, tray_id))

    flow = resolve_slot_nozzle(client.state, ams_id, tray_id).flow or "HS"
    k_text = f"{k_value:.6f}"
    if old is not None:
        await _delete(client, old)
        # As the K-profile edit route: the printer needs a moment between the two.
        await asyncio.sleep(0.5)

    refusal = await _add(
        client,
        filament_id=filament_id,
        name=name,
        k_value=k_text,
        nozzle_diameter=nozzle_diameter,
        # As the slicer builds it: flow letter, "00", diameter.
        nozzle_id=f"{flow}00-{nozzle_diameter}",
        setting_id=None,
    )

    # Asked whatever the answer was: some firmware says "fail" to a write it applied.
    stored, readable = await _read_back(client, nozzle_diameter, filament_id, name, k_text)
    if stored is None:
        if old is not None and (readable or refusal):
            raise KProfileWriteError(
                f"The printer did not store the K-profile ({refusal or 'no reason given'}). "
                + await _ensure_kept(client, old)
            )
        if old is None and readable:
            candidates = await replace_candidates(client, client.state, nozzle_diameter)
            if not candidates:
                raise KProfileWriteError(f"The printer did not store the K-profile ({refusal or 'no reason given'})")
            raise KProfileTableFull(candidates)
        # Sent, not refused, and the printer does not answer: nothing says it failed.
        return WriteOutcome(cali_idx=None, selected=False, replaced=old.name if old else None)

    selected = await _select(
        db,
        user,
        printer_id=printer_id,
        client=client,
        ams_id=ams_id,
        tray_id=tray_id,
        profile=stored,
        k_value=k_value,
        nozzle_diameter=nozzle_diameter,
    )
    return WriteOutcome(cali_idx=stored.slot_id, selected=selected, replaced=old.name if old else None)


def _own_profile(table: list[KProfile], filament_id: str, tray: dict | None) -> KProfile | None:
    """The filament's profile to update; of several, only the one the slot uses now.

    A generic filament id is shared by every brand without its own, so with
    several and none in use there is no telling whose is whose: None, add one.
    """
    own = [p for p in table if p.filament_id == filament_id and p.extruder_id == 0]
    active = (tray or {}).get("cali_idx")
    return next((p for p in own if p.slot_id == active), own[0] if len(own) == 1 else None)


async def _delete(client: BambuMQTTClient, profile: KProfile) -> None:
    seq = client.delete_kprofile(
        cali_idx=profile.slot_id,
        filament_id=profile.filament_id,
        nozzle_id=profile.nozzle_id,
        nozzle_diameter=profile.nozzle_diameter,
        extruder_id=profile.extruder_id,
        nozzle_pos=profile.nozzle_pos,
        nozzle_sn=profile.nozzle_sn,
        setting_id=profile.setting_id,
    )
    if not seq:
        raise KProfileWriteError("Failed to send the K-profile delete command")
    ok, detail = await client.await_cali_ack(seq)
    if not ok:
        raise KProfileWriteError(f"Printer rejected the delete: {detail}")


async def _add(client: BambuMQTTClient, **profile) -> str | None:
    """Send a new profile. Returns the printer's reason when it says no, None otherwise."""
    seq = client.set_kprofile(extruder_id=0, slot_id=0, **profile)
    if not seq:
        return "the command could not be sent"
    ok, detail = await client.await_cali_ack(seq)
    if ok:
        return None
    logger.warning("Printer answered the K-profile write with: %s", detail)
    return detail or "no reason given"


async def _ensure_kept(client: BambuMQTTClient, profile: KProfile) -> str:
    """Put a profile back that was deleted for nothing; says how that went, going by the table."""
    nozzle, k_value = profile.nozzle_diameter, profile.k_value
    stored, _ = await _read_back(client, nozzle, profile.filament_id, profile.name, k_value, attempts=1)
    if stored is None:
        logger.warning("New K-profile did not land; putting %r back", profile.name)
        await _add(
            client,
            filament_id=profile.filament_id,
            name=profile.name,
            k_value=k_value,
            nozzle_diameter=nozzle,
            nozzle_id=profile.nozzle_id,
            setting_id=profile.setting_id,
        )
        stored, _ = await _read_back(client, nozzle, profile.filament_id, profile.name, k_value)
    if stored is not None:
        return f"The profile {profile.name!r} was kept."
    logger.error("K-profile %r (K %s) could not be put back", profile.name, k_value)
    return f"The profile {profile.name!r} (K {k_value}) is no longer on the printer; add it again by hand."


async def _read_back(
    client: BambuMQTTClient,
    nozzle_diameter: str,
    filament_id: str,
    name: str,
    k_value: str,
    attempts: int = _READ_BACK_ATTEMPTS,
) -> tuple[KProfile | None, bool]:
    """``(the stored profile or None, whether the table was readable at all)``."""
    readable = False
    for _ in range(attempts):
        await asyncio.sleep(1)
        try:
            table = await client.get_kprofiles(nozzle_diameter, max_retries=1)
        except KProfileReadError as e:
            logger.warning("Could not read the K-profile table back: %s", e)
            continue
        readable = True
        for p in table:
            if p.filament_id == filament_id and p.name == name and _same_k(p.k_value, k_value):
                return p, True
    return None, readable


def _same_k(stored: str, wanted: str) -> bool:
    try:
        return abs(float(stored) - float(wanted)) < 1e-6
    except (TypeError, ValueError):
        return False


async def _select(
    db: AsyncSession,
    user: User | None,
    *,
    printer_id: int,
    client: BambuMQTTClient,
    ams_id: int,
    tray_id: int,
    profile: KProfile,
    k_value: float,
    nozzle_diameter: str,
) -> bool:
    """Select the profile on the slot as the Configure dialog does. False when it could not be."""
    tray = slot_tray(client.state, ams_id, tray_id)
    if not tray or tray.get("tray_info_idx") != profile.filament_id:
        # Configuring it would rename whatever is in the slot now to the calibrated filament.
        logger.info("K-profile %r not selected: the slot no longer holds %s", profile.name, profile.filament_id)
        return False
    try:
        await configure_ams_slot(
            printer_id=printer_id,
            ams_id=ams_id,
            tray_id=tray_id,
            tray_info_idx=tray["tray_info_idx"],
            tray_type=tray["tray_type"],
            tray_sub_brands=tray.get("tray_sub_brands") or "",
            tray_color=tray["tray_color"],
            nozzle_temp_min=int(tray["nozzle_temp_min"]),
            nozzle_temp_max=int(tray["nozzle_temp_max"]),
            cali_idx=profile.slot_id,
            clear_k_profile=False,
            nozzle_diameter=nozzle_diameter,
            setting_id=await _slot_setting_id(db, printer_id, ams_id, tray_id, profile.filament_id),
            kprofile_filament_id=profile.filament_id,
            kprofile_setting_id=profile.setting_id or "",
            k_value=k_value,
            orca_profile_id="",
            db=db,
            current_user=user,
        )
    except Exception:
        logger.exception("K-profile %r is on the printer but could not be selected on the slot", profile.name)
        return False
    return True


async def _slot_setting_id(db: AsyncSession, printer_id: int, ams_id: int, tray_id: int, filament_id: str) -> str:
    """The cloud preset the slot was configured with, so re-sending the slot does not lose it."""
    mapping = await db.scalar(
        select(SlotPresetMapping).where(
            SlotPresetMapping.printer_id == printer_id,
            SlotPresetMapping.ams_id == ams_id,
            SlotPresetMapping.tray_id == tray_id,
        )
    )
    if mapping is None or mapping.preset_source != "cloud" or mapping.tray_info_idx != filament_id:
        return ""
    return mapping.preset_id

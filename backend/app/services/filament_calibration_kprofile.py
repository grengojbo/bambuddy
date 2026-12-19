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
    """The printer refused the write, or it could not be sent. The K is not on the printer."""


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
        KProfileWriteError: the printer refused, or the command was not sent.
        KProfileReadError: the table could not be read before the write.
    """
    table = await client.get_kprofiles(nozzle_diameter)
    if replace_slot_id is not None:
        old = next((p for p in table if p.slot_id == replace_slot_id), None)
        if old is None:
            raise ValueError("The profile to replace is no longer in the printer's table")
    else:
        old = _own_profile(table, filament_id, slot_tray(client.state, ams_id, tray_id))

    if old is not None:
        await _delete(client, old)
        # As the K-profile edit route: the printer needs a moment between the two.
        await asyncio.sleep(0.5)

    flow = resolve_slot_nozzle(client.state, ams_id, tray_id).flow or "HS"
    k_text = f"{k_value:.6f}"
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
        if refusal and old is not None:
            message = f"Printer rejected the K-profile: {refusal}"
            if not await _put_back(client, old):
                message += f". The replaced profile {old.name!r} (K {old.k_value}) could not be put back"
            raise KProfileWriteError(message)
        if old is None and readable:
            candidates = await replace_candidates(client, client.state, nozzle_diameter)
            if not candidates:
                raise KProfileWriteError(f"Printer did not store the K-profile: {refusal or 'no reason given'}")
            raise KProfileTableFull(candidates)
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
    """The filament's profile to update; of several, the one the slot uses now."""
    own = [p for p in table if p.filament_id == filament_id and p.extruder_id == 0]
    active = (tray or {}).get("cali_idx")
    return next((p for p in own if p.slot_id == active), own[0] if own else None)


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


async def _put_back(client: BambuMQTTClient, profile: KProfile) -> bool:
    """Re-add a profile deleted for one the printer then refused. False when that failed too."""
    logger.warning("New K-profile refused; putting %r back", profile.name)
    refusal = await _add(
        client,
        filament_id=profile.filament_id,
        name=profile.name,
        k_value=profile.k_value,
        nozzle_diameter=profile.nozzle_diameter,
        nozzle_id=profile.nozzle_id,
        setting_id=profile.setting_id,
    )
    if refusal:
        logger.error("Could not put K-profile %r (K=%s) back: %s", profile.name, profile.k_value, refusal)
    return not refusal


async def _read_back(
    client: BambuMQTTClient, nozzle_diameter: str, filament_id: str, name: str, k_value: str
) -> tuple[KProfile | None, bool]:
    """``(the stored profile or None, whether the table was readable at all)``."""
    readable = False
    for _ in range(_READ_BACK_ATTEMPTS):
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

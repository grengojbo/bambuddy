"""The filament slot a calibration runs on, read from the printer's live state."""

from backend.app.utils.tray_ids import EXTERNAL_AMS_ID, external_tray_id


def slot_tray(state, ams_id: int, tray_id: int) -> dict | None:
    """The tray the printer reports for a slot; ``ams_id`` 255 is the external spool."""
    raw = (getattr(state, "raw_data", None) or {}) if state else {}
    if ams_id == EXTERNAL_AMS_ID:
        wanted = external_tray_id(tray_id)
        for tray in raw.get("vt_tray") or []:
            if isinstance(tray, dict) and int(tray.get("id", 254)) == wanted:
                return tray
        return None
    ams = raw.get("ams") or []
    units = ams.get("ams", []) if isinstance(ams, dict) else ams
    for unit in units:
        if int(unit.get("id", -1)) != ams_id:
            continue
        for tray in unit.get("tray", []):
            if int(tray.get("id", -1)) == tray_id:
                return tray
    return None


def loaded_filament_ids(state) -> set[str]:
    """Filament ids of every slot the printer has filament in right now."""
    raw = (getattr(state, "raw_data", None) or {}) if state else {}
    ams = raw.get("ams") or []
    units = ams.get("ams", []) if isinstance(ams, dict) else ams
    trays = [tray for unit in units for tray in unit.get("tray", [])]
    trays += [tray for tray in raw.get("vt_tray") or [] if isinstance(tray, dict)]
    return {tray["tray_info_idx"] for tray in trays if tray.get("tray_info_idx")}

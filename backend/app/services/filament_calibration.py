"""Filament calibration: start a test print, take its result, suggest a value."""

import asyncio
import json
import logging
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.library import (
    _patch_filament_colours,
    _patch_process_bed_type,
    _printer_model_from_profile,
    save_3mf_bytes_to_library,
)
from backend.app.api.routes.library_variants import normalize_model_name
from backend.app.api.routes.print_queue import add_to_queue
from backend.app.api.routes.settings import get_setting
from backend.app.core.auth import ApiKeyActor
from backend.app.core.config import settings as app_settings
from backend.app.core.printer_scope import PrinterScope
from backend.app.models.filament_calibration import FilamentCalibration
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.user import User
from backend.app.schemas.filament_calibration import PAPatternStartRequest
from backend.app.schemas.print_queue import PrintQueueItemCreate
from backend.app.schemas.slicer import ORCA_ONLY_BED_TYPES
from backend.app.services.bambu_mqtt import KProfileReadError
from backend.app.services.calib_asset import pa_pattern_asset
from backend.app.services.calib_pa_pattern import build_pa_pattern_3mf, pa_pattern_right_edge
from backend.app.services.calib_preset_overrides import (
    apply_pa_pattern_filament_overrides,
    apply_pa_pattern_printer_overrides,
    apply_pa_pattern_process_overrides,
)
from backend.app.services.filament_calibration_kprofile import KProfileWriteError, write_and_select
from backend.app.services.filament_calibration_photo import camera_fallback, store_photo, validate_photo
from backend.app.services.filament_calibration_slot import slot_tray
from backend.app.services.finance_budget import validate_print_budget
from backend.app.services.library_trash import library_trash_service
from backend.app.services.plate_thumbnail import inject_plate_thumbnails_if_missing
from backend.app.services.preset_resolver import resolve_preset_ref
from backend.app.services.printer_manager import printer_manager
from backend.app.services.slice_output_check import missing_start_gcode_message, start_gcode_is_missing
from backend.app.services.slicer_api import (
    SlicerApiError,
    SlicerApiService,
    SlicerInputError,
    SlicerTimeoutError,
    get_stall_timeout_seconds,
)
from backend.app.services.slot_nozzle import DEFAULT_NOZZLE_DIAMETER, resolve_slot_nozzle
from backend.app.utils.filename import safe_path_component
from backend.app.utils.printer_models import (
    gcode_mismatch_message,
    is_dual_nozzle_model,
    is_nozzle_rack_model,
)
from backend.app.utils.threemf_tools import sanitize_project_settings_sentinels
from backend.app.utils.tray_ids import TrayLayout

logger = logging.getLogger(__name__)

PA_PATTERN = "pa_pattern"

# Bed (width, depth) of the single-nozzle models that are not the usual 256 mm.
_BED_SIZE_MM = {"A1 Mini": (180.0, 180.0), "A2L": (330.0, 320.0), "H2S": (340.0, 320.0)}
_DEFAULT_BED_SIZE_MM = (256.0, 256.0)
# The front left corner the X1 and P1 models keep clear, (width, depth).
_BED_EXCLUDE_MM = dict.fromkeys(("X1", "X1C", "X1E", "P1P", "P1S"), (18.0, 28.0))
_BED_MARGIN_MM = 5.0

# One write to a printer's K table at a time: each one is a delete, an add and
# several reads, and a second tap on Save must find the first one's result.
_printer_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

# Set by the user's own action; the queue has no say in them any more.
_RESULT_STATUSES = frozenset({"saved", "saved_not_selected", "discarded"})

_STATUS_BY_QUEUE = {
    "pending": "queued",
    "printing": "printing",
    "running": "printing",
    "completed": "printed",
    "failed": "failed",
    "cancelled": "cancelled",
    "skipped": "cancelled",
}


def effective_status(stored: str, queue_status: str | None) -> str:
    """The status to show: the result once there is one, else what the queue says.

    ``queue_status`` None is a job no longer in the queue. A print already seen
    finished stays printed then; anything else never printed.
    """
    if stored in _RESULT_STATUSES:
        return stored
    if queue_status is None:
        return stored if stored in ("printed", "failed") else "cancelled"
    return _STATUS_BY_QUEUE.get(queue_status, stored)


async def with_status(
    db: AsyncSession, calibrations: Sequence[FilamentCalibration]
) -> list[tuple[FilamentCalibration, str, str | None]]:
    """Each calibration with its effective status and its queue item's own.

    A print found finished is recorded as such, so it can still be evaluated
    once the queue history is cleared.
    """
    item_ids = [c.queue_item_id for c in calibrations if c.queue_item_id is not None]
    rows = (
        await db.execute(select(PrintQueueItem.id, PrintQueueItem.status).where(PrintQueueItem.id.in_(item_ids)))
        if item_ids
        else []
    )
    queue = {row.id: row.status for row in rows}
    result = []
    changed = False
    for calibration in calibrations:
        queue_status = queue.get(calibration.queue_item_id)
        status = effective_status(calibration.status, queue_status)
        if status in ("printed", "failed") and calibration.status != status:
            changed = True
            # Only over what was read: a result or a discard may have come in since.
            recorded = await db.execute(
                update(FilamentCalibration)
                .where(FilamentCalibration.id == calibration.id, FilamentCalibration.status == calibration.status)
                .values(status=status)
                .execution_options(synchronize_session=False)
            )
            await db.refresh(calibration)
            if not recorded.rowcount:
                status = effective_status(calibration.status, queue_status)
        result.append((calibration, status, queue_status))
    if changed:
        await db.commit()
    return result


async def get_calibration(db: AsyncSession, cal_id: int) -> FilamentCalibration:
    """The calibration as the database has it now, or a 404."""
    calibration = await db.get(FilamentCalibration, cal_id, populate_existing=True)
    if calibration is None:
        raise HTTPException(404, "Calibration not found")
    return calibration


@dataclass(frozen=True)
class QueueCallContext:
    """What the queue route takes from the request, so a calibration job gets the same checks."""

    printer_scope: PrinterScope
    review_required: bool
    actor: User | ApiKeyActor | None


async def start_pa_pattern(
    db: AsyncSession, user: User | None, req: PAPatternStartRequest, *, queue_ctx: QueueCallContext
) -> FilamentCalibration:
    """Slice a PA pattern for the slot's filament and queue it.

    ``user`` is whose cloud presets are read; everything saved belongs to
    ``queue_ctx.actor``.
    """
    queue_ctx.printer_scope.ensure(req.printer_id)
    printer = await db.get(Printer, req.printer_id)
    if printer is None:
        raise HTTPException(404, "Printer not found")
    state = _connected_single_nozzle_state(printer)

    tray = slot_tray(state, req.ams_id, req.tray_id)
    if not tray or not tray.get("tray_info_idx") or not tray.get("tray_type"):
        raise HTTPException(400, "This slot has no filament set. Load one and choose its preset first.")
    material = str(tray["tray_type"])
    nozzle = resolve_slot_nozzle(state, req.ams_id, req.tray_id, printer.model).diameter or DEFAULT_NOZZLE_DIAMETER
    nozzle_mm = float(nozzle)

    model = normalize_model_name(printer.model) or ""
    bed_size = _BED_SIZE_MM.get(model, _DEFAULT_BED_SIZE_MM)
    if pa_pattern_right_edge(req.spec, nozzle_mm) > bed_size[0] - _BED_MARGIN_MM:
        raise HTTPException(
            400, "This K range needs a pattern wider than the bed. Use a larger step or a narrower range."
        )

    # The queue checks this again with the sliced file's cost; what can be refused now saves the slice.
    await validate_print_budget(db, cost_center_id=req.cost_center_id, estimated_cost=0, current_user=queue_ctx.actor)
    api_url = await _slicer_url(db, req.bed_type)
    printer_json = await resolve_preset_ref(db, user, req.printer_preset, "printer")
    process_json = await resolve_preset_ref(db, user, req.process_preset, "process")
    filament_json = await resolve_preset_ref(db, user, req.filament_preset, "filament")
    _check_printer_preset(printer_json, printer.model, nozzle_mm)

    model_bytes = sanitize_project_settings_sentinels(
        build_pa_pattern_3mf(
            pa_pattern_asset(),
            {
                **req.spec.model_dump(),
                "bed_type": req.bed_type,
                "nozzle_diameter": nozzle_mm,
                "bed_size": bed_size,
                "bed_exclude": _BED_EXCLUDE_MM.get(model),
            },
        )
    )
    process_json = apply_pa_pattern_process_overrides(process_json, nozzle_diameter=nozzle_mm)
    content = await _slice(
        db,
        api_url,
        printer_preset_name=req.printer_preset.id,
        model_bytes=model_bytes,
        model_filename="pa_pattern.3mf",
        printer_profile_json=apply_pa_pattern_printer_overrides(printer_json),
        process_profile_json=_patch_process_bed_type(process_json, req.bed_type),
        filament_profile_jsons=_patch_filament_colours(
            [apply_pa_pattern_filament_overrides(filament_json)], [_hex_colour(tray)], model_bytes
        ),
        export_3mf=True,
    )

    today = datetime.now(UTC).date().isoformat()
    actor_id = queue_ctx.actor.id if queue_ctx.actor else None
    library_file, _ = await save_3mf_bytes_to_library(
        db,
        file_bytes=content,
        filename=safe_path_component(f"PA pattern {material} {today}", fallback="PA pattern") + ".gcode.3mf",
        source_type="calibration",
        owner_id=actor_id,
    )
    library_file_id = library_file.id
    try:
        item = await add_to_queue(
            PrintQueueItemCreate(
                printer_id=printer.id,
                library_file_id=library_file_id,
                ams_mapping=[TrayLayout.from_state(state).tray_from_slot_key(req.ams_id, req.tray_id)],
                # The printer's own flow calibration would overwrite the K this test varies.
                flow_cali="off",
                label="PA calibration",
                cost_center_id=req.cost_center_id,
            ),
            db,
            user,
            printer_scope=queue_ctx.printer_scope,
            review_required=queue_ctx.review_required,
            actor=queue_ctx.actor,
        )
    except HTTPException:
        # Nobody asked for the file itself.
        await db.rollback()
        if (orphan := await db.get(LibraryFile, library_file_id)) is not None:
            await library_trash_service.hard_delete_now(db, orphan)
        raise

    calibration = FilamentCalibration(
        printer_id=printer.id,
        mode=PA_PATTERN,
        material_type=material,
        filament_id=tray["tray_info_idx"],
        filament_preset=_preset_name(filament_json) or tray.get("tray_sub_brands") or material,
        spool_id=await db.scalar(
            select(SpoolAssignment.spool_id).where(
                SpoolAssignment.printer_id == printer.id,
                SpoolAssignment.ams_id == req.ams_id,
                SpoolAssignment.tray_id == req.tray_id,
            )
        ),
        ams_id=req.ams_id,
        tray_id=req.tray_id,
        nozzle_diameter=nozzle,
        params_json=json.dumps(
            {
                **req.spec.model_dump(),
                "bed_type": req.bed_type,
                "printer_preset": req.printer_preset.model_dump(),
                "process_preset": req.process_preset.model_dump(),
                "filament_preset": req.filament_preset.model_dump(),
            }
        ),
        library_file_id=library_file_id,
        queue_item_id=item.id,
        status="queued",
        created_by_id=actor_id,
    )
    db.add(calibration)
    await db.commit()
    await db.refresh(calibration)
    return calibration


async def save_result(
    db: AsyncSession,
    user: User | None,
    cal_id: int,
    *,
    k_value: float,
    replace_slot_id: int | None,
    photo: tuple[str, bytes] | None,
) -> FilamentCalibration:
    """Write the picked K to the printer, select it on the slot, keep the photo.

    ``photo`` is (content type, bytes). Whatever goes wrong before the K is on
    the printer leaves the calibration as it was, to be tried again;
    ``KProfileTableFull`` passes through for the caller to offer the choice.
    """
    extension = validate_photo(*photo) if photo else None
    calibration = await get_calibration(db, cal_id)
    async with _printer_locks[calibration.printer_id]:
        calibration = await get_calibration(db, cal_id)
        [(_, status, _)] = await with_status(db, [calibration])
        if status != "printed":
            raise HTTPException(409, f"A result can be saved once the test is printed; this one is {status}")
        if not 0 < k_value <= 2:
            raise HTTPException(422, "K must be above 0 and at most 2")
        client = printer_manager.get_client(calibration.printer_id)
        if not client or not client.state.connected:
            raise HTTPException(400, "Printer not connected")

        now = datetime.now(UTC).replace(tzinfo=None)
        name = f"{(calibration.filament_preset or calibration.material_type)[:40]} PA {now.date().isoformat()}"
        try:
            outcome = await write_and_select(
                db,
                user,
                printer_id=calibration.printer_id,
                client=client,
                ams_id=calibration.ams_id,
                tray_id=calibration.tray_id,
                filament_id=calibration.filament_id,
                name=name,
                k_value=k_value,
                nozzle_diameter=calibration.nozzle_diameter,
                replace_slot_id=replace_slot_id,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except KProfileWriteError as exc:
            raise HTTPException(502, str(exc)) from exc
        except KProfileReadError as exc:
            raise HTTPException(504, "The printer did not answer the K-profile request") from exc

        # Selecting on the slot may have rolled the session back, which expires the row.
        calibration = await get_calibration(db, cal_id)
        calibration.status = "saved" if outcome.selected else "saved_not_selected"
        calibration.result_value = k_value
        calibration.result_json = json.dumps(asdict(outcome))
        calibration.kprofile_name = name
        calibration.completed_at = now
        # Before the photo: the camera can take a while, and the K is on the printer by now.
        await db.commit()

    await _attach_photo(db, calibration, photo[1] if photo else None, extension)
    return calibration


async def _attach_photo(
    db: AsyncSession, calibration: FilamentCalibration, uploaded: bytes | None, extension: str | None
) -> None:
    """Store the uploaded photo, or a camera frame. Never fails the result it belongs to."""
    data, source = uploaded, "upload"
    if data is None:
        printer = await db.get(Printer, calibration.printer_id)
        data, source, extension = await camera_fallback(printer) if printer else None, "camera", ".jpg"
    if not data:
        return
    try:
        path = await store_photo(calibration.id, data, extension or ".jpg")
    except OSError:
        logger.exception("Could not store the photo of calibration %s", calibration.id)
        return
    calibration.photo_path = path
    calibration.photo_source = source
    await db.commit()


async def discard(db: AsyncSession, cal_id: int) -> FilamentCalibration:
    """Close a calibration without a result. Its queued print is left to the queue."""
    calibration = await get_calibration(db, cal_id)
    async with _printer_locks[calibration.printer_id]:
        calibration = await get_calibration(db, cal_id)
        if calibration.status.startswith("saved"):
            raise HTTPException(409, "This calibration already has a saved result")
        calibration.status = "discarded"
        await db.commit()
    return calibration


async def suggest(db: AsyncSession, material_type: str, nozzle_diameter: str, limit: int = 5) -> list[float]:
    """K values saved for this material and nozzle, newest first."""
    values = await db.scalars(
        select(FilamentCalibration.result_value)
        .where(
            FilamentCalibration.mode == PA_PATTERN,
            FilamentCalibration.status.in_(("saved", "saved_not_selected")),
            FilamentCalibration.result_value.is_not(None),
            func.lower(FilamentCalibration.material_type) == material_type.lower(),
            FilamentCalibration.nozzle_diameter == nozzle_diameter,
        )
        .order_by(FilamentCalibration.completed_at.desc(), FilamentCalibration.id.desc())
        .limit(limit)
    )
    return list(values)


def _connected_single_nozzle_state(printer: Printer):
    """The printer's live state, or a 400 saying why it cannot run the test."""
    client = printer_manager.get_client(printer.id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")
    if (
        printer.nozzle_count != 1
        or client._is_dual_nozzle
        or is_dual_nozzle_model(printer.model)
        or is_nozzle_rack_model(printer.model)
    ):
        raise HTTPException(400, "PA calibration supports single-nozzle printers only for now")
    return client.state


async def _slicer_url(db: AsyncSession, bed_type: str) -> str:
    """The sidecar of the preferred slicer, chosen as the library's slices choose it."""
    preferred = (await get_setting(db, "preferred_slicer")) or "bambu_studio"
    if preferred == "orcaslicer":
        url = (await get_setting(db, "orcaslicer_api_url")) or app_settings.slicer_api_url
    else:
        if bed_type in ORCA_ONLY_BED_TYPES:
            raise HTTPException(400, f"Bambu Studio has no {bed_type}. Pick another build plate.")
        url = (await get_setting(db, "bambu_studio_api_url")) or app_settings.bambu_studio_api_url
    url = url.strip()
    if not url:
        raise HTTPException(400, "The slicer API is not set up. Add its address in Settings first.")
    return url


def _check_printer_preset(printer_json: str, model: str | None, nozzle_mm: float) -> None:
    """Refuse a preset for another printer or nozzle before anything is sliced with it."""
    if mismatch := gcode_mismatch_message(_printer_model_from_profile(printer_json), model):
        raise HTTPException(400, mismatch)
    preset_nozzle = _profile_nozzle(printer_json)
    if preset_nozzle is not None and abs(preset_nozzle - nozzle_mm) > 1e-6:
        raise HTTPException(
            400, f"The printer preset is for a {preset_nozzle:g} mm nozzle, the printer has {nozzle_mm:g} mm"
        )


def _profile_nozzle(printer_json: str) -> float | None:
    """Nozzle diameter of a resolved printer preset; a bundled one only has it in its name."""
    profile = _as_dict(printer_json)
    sizes = profile.get("nozzle_diameter")
    size = sizes[0] if isinstance(sizes, list) and sizes else sizes
    if not size:
        match = re.search(
            r"(?<![\d.])(\d{1,2}(?:\.\d{1,3})?) nozzle", f"{profile.get('name')} {profile.get('inherits')}"
        )
        size = match.group(1) if match else None
    try:
        return float(size) if size else None
    except (TypeError, ValueError):
        return None


async def _slice(db: AsyncSession, api_url: str, *, printer_preset_name: str, **job) -> bytes:
    """Slice and return the 3MF, with the library route's answers to each kind of failure."""
    stall_timeout = await get_stall_timeout_seconds(db)
    # Nothing to write: this hands the pooled connection back for as long as the slicer runs.
    await db.commit()
    service = SlicerApiService(api_url, timeout_seconds=stall_timeout)
    try:
        result = await service.slice_with_profiles(**job)
    except SlicerInputError as exc:
        raise HTTPException(400, str(exc)) from exc
    except SlicerTimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except SlicerApiError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        await service.close()
    if start_gcode_is_missing(result.content, export_3mf=True):
        raise HTTPException(502, missing_start_gcode_message(printer_preset_name))
    return await asyncio.to_thread(inject_plate_thumbnails_if_missing, result.content)


def _as_dict(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _preset_name(filament_json: str) -> str | None:
    """A filament preset's name without its "@printer" suffix.

    Bambu Cloud keeps ``name`` outside the settings, so there it comes from
    ``filament_settings_id``, which the cloud sends in quotes.
    """
    preset = _as_dict(filament_json)
    name = preset.get("name") or preset.get("filament_settings_id")
    if isinstance(name, list):
        name = name[0] if name else None
    return name.strip('"').split("@")[0].strip()[:255] or None if isinstance(name, str) else None


def _hex_colour(tray: dict) -> str:
    """The tray's RRGGBBAA colour as the slicer's #RRGGBB, or "" when not reported."""
    colour = str(tray.get("tray_color") or "")
    return f"#{colour[:6]}" if re.fullmatch(r"[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", colour) else ""

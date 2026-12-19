"""Filament calibration: queue a test print, save the value picked from it, look back."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.core.auth import (
    ApiKeyActor,
    MediaOrRequestPrinterScope,
    QueueReviewRequired,
    RequestActor,
    RequestPrinterScope,
    RequirePermissionIfAuthEnabled,
    require_media_token_permission,
)
from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import PrinterScope
from backend.app.models.filament_calibration import FilamentCalibration
from backend.app.models.user import User
from backend.app.schemas.filament_calibration import (
    FilamentCalibrationResponse,
    KSuggestions,
    PAPatternStartRequest,
    ReplaceCandidate,
)
from backend.app.services.bambu_mqtt import KProfileReadError
from backend.app.services.filament_calibration import (
    QueueCallContext,
    discard,
    get_calibration,
    save_result,
    start_pa_pattern,
    suggest,
    with_status,
)
from backend.app.services.filament_calibration_kprofile import KProfileTableFull, replace_candidates
from backend.app.services.filament_calibration_photo import PHOTO_MAX_BYTES
from backend.app.services.printer_manager import printer_manager
from backend.app.utils.safe_path import safe_join_under

router = APIRouter(prefix="/filament-calibrations", tags=["filament-calibrations"])


async def _visible(db: AsyncSession, cal_id: int, printer_scope: PrinterScope) -> FilamentCalibration:
    """The calibration, or the 404 a missing one gets when its printer is not the caller's."""
    calibration = await get_calibration(db, cal_id)
    if not printer_scope.allows(calibration.printer_id):
        raise HTTPException(404, "Calibration not found")
    return calibration


async def _responses(db: AsyncSession, calibrations: list[FilamentCalibration]) -> list[FilamentCalibrationResponse]:
    return [
        FilamentCalibrationResponse.model_validate(calibration).model_copy(
            update={"status": status, "queue_status": queue_status, "has_photo": calibration.photo_path is not None}
        )
        for calibration, status, queue_status in await with_status(db, calibrations)
    ]


async def _response(db: AsyncSession, calibration: FilamentCalibration) -> FilamentCalibrationResponse:
    return (await _responses(db, [calibration]))[0]


@router.post("/pa-pattern", response_model=FilamentCalibrationResponse)
async def start_pa_pattern_calibration(
    request: PAPatternStartRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    current_user: User | None = RequirePermissionIfAuthEnabled(Permission.QUEUE_CREATE, Permission.PRINTERS_CONTROL),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
    printer_scope: PrinterScope = RequestPrinterScope,
    review_required: bool = QueueReviewRequired,
    actor: User | ApiKeyActor | None = RequestActor,
):
    """Slice a pressure advance pattern for one filament slot and add it to the print queue.

    Once it has printed, read the best K off the pattern and send it to
    `POST /filament-calibrations/{id}/result`.
    """
    calibration = await start_pa_pattern(
        db,
        current_user or api_key_cloud_owner,
        request,
        queue_ctx=QueueCallContext(printer_scope=printer_scope, review_required=review_required, actor=actor),
    )
    return await _response(db, calibration)


@router.get("/", response_model=list[FilamentCalibrationResponse])
async def list_filament_calibrations(
    printer_id: int | None = None,
    material_type: str | None = None,
    mode: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_READ),
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """Calibration history, newest first."""
    query = select(FilamentCalibration).order_by(FilamentCalibration.id.desc()).limit(limit)
    if printer_id is not None:
        query = query.where(FilamentCalibration.printer_id == printer_id)
    if material_type:
        query = query.where(func.lower(FilamentCalibration.material_type) == material_type.lower())
    if mode:
        query = query.where(FilamentCalibration.mode == mode)
    in_scope = printer_scope.where_strict(FilamentCalibration.printer_id)
    if in_scope is not None:
        query = query.where(in_scope)
    return await _responses(db, list(await db.scalars(query)))


# Before "/{cal_id}", which would otherwise take "suggest" for an id.
@router.get("/suggest", response_model=KSuggestions)
async def suggest_k_values(
    material_type: str,
    nozzle_diameter: str = "0.4",
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_READ),
):
    """K values saved earlier for this material type and nozzle, newest first."""
    return KSuggestions(values=await suggest(db, material_type, nozzle_diameter))


@router.get("/{cal_id}", response_model=FilamentCalibrationResponse)
async def get_filament_calibration(
    cal_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_READ),
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """One calibration with its current status."""
    return await _response(db, await _visible(db, cal_id, printer_scope))


@router.get("/{cal_id}/replace-candidates", response_model=list[ReplaceCandidate])
async def get_replace_candidates(
    cal_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.KPROFILES_UPDATE),
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """Every K profile the printer holds for the calibrated nozzle, for choosing one to replace."""
    calibration = await _visible(db, cal_id, printer_scope)
    client = printer_manager.get_client(calibration.printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")
    try:
        return await replace_candidates(client, client.state, calibration.nozzle_diameter)
    except KProfileReadError as e:
        raise HTTPException(504, "The printer did not answer the K-profile request") from e


@router.post("/{cal_id}/result", response_model=FilamentCalibrationResponse)
async def save_calibration_result(
    cal_id: int,
    k_value: Annotated[float, Form()],
    replace_slot_id: Annotated[int | None, Form()] = None,
    photo: Annotated[UploadFile | None, File()] = None,
    db: AsyncSession = Depends(get_db, scope="function"),
    current_user: User | None = RequirePermissionIfAuthEnabled(Permission.KPROFILES_UPDATE),
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """Write the chosen K to the printer as a K profile and select it on the slot.

    Updates the filament's own profile when it has one. When the printer's table
    is full the answer is 409 with `detail.code` "kprofile_table_full" and
    `detail.candidates`; send the request again with the `replace_slot_id` the
    user picked. Without a photo, a frame from the printer's camera is kept.
    """
    await _visible(db, cal_id, printer_scope)
    # One byte over the limit is enough to refuse it, without reading the rest.
    upload = (photo.content_type or "", await photo.read(PHOTO_MAX_BYTES + 1)) if photo else None
    try:
        calibration = await save_result(
            db, current_user, cal_id, k_value=k_value, replace_slot_id=replace_slot_id, photo=upload
        )
    except KProfileTableFull as e:
        raise HTTPException(
            409,
            {
                "code": "kprofile_table_full",
                "message": "The printer's K-profile table is full. Pick a profile to replace.",
                "candidates": [c.model_dump() for c in e.candidates],
            },
        ) from e
    return await _response(db, calibration)


@router.post("/{cal_id}/discard", response_model=FilamentCalibrationResponse)
async def discard_calibration(
    cal_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePermissionIfAuthEnabled(Permission.KPROFILES_UPDATE),
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """Close a calibration without a result. A print still in the queue stays there."""
    await _visible(db, cal_id, printer_scope)
    return await _response(db, await discard(db, cal_id))


@router.get("/{cal_id}/photo")
async def get_calibration_photo(
    cal_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = Depends(require_media_token_permission(Permission.PRINTERS_READ)),
    printer_scope: PrinterScope = MediaOrRequestPrinterScope,
):
    """The photo kept with a calibration's result."""
    calibration = await _visible(db, cal_id, printer_scope)
    path = safe_join_under(settings.base_dir, calibration.photo_path) if calibration.photo_path else None
    if path is None or not path.is_file():
        raise HTTPException(404, "This calibration has no photo")
    return FileResponse(path)

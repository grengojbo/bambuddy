"""Event macros: printer actions run when a print reaches an event."""

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermissionIfAuthEnabled
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.macro import Macro
from backend.app.models.user import User
from backend.app.schemas.macro import MacroCreate, MacroResponse, MacroUpdate
from backend.app.services.macro_actions import catalog
from backend.app.services.macro_matcher import EVENTS, macro_models, macro_targets_model

router = APIRouter(prefix="/macros", tags=["macros"])


def _response(macro: Macro) -> MacroResponse:
    return MacroResponse.model_construct(
        id=macro.id,
        name=macro.name,
        description=macro.description,
        event=macro.event,
        action_type=macro.action_type,
        mqtt_action=macro.mqtt_action,
        mqtt_action_param=macro.mqtt_action_param,
        trigger_layer=macro.trigger_layer,
        delay_seconds=macro.delay_seconds or 0,
        printer_models=macro_models(macro),
        enabled=macro.enabled,
        created_at=macro.created_at,
        updated_at=macro.updated_at,
    )


def _apply(macro: Macro, data: MacroCreate | MacroUpdate) -> None:
    macro.name = data.name
    macro.description = data.description
    macro.event = data.event
    macro.action_type = "mqtt_action"
    macro.mqtt_action = data.mqtt_action
    macro.mqtt_action_param = data.mqtt_action_param
    macro.trigger_layer = data.trigger_layer
    macro.delay_seconds = data.delay_seconds
    macro.printer_models = json.dumps(data.printer_models)
    macro.enabled = data.enabled


@router.get("/meta")
async def macro_meta(_: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_READ)):
    """The events and actions the macro editor offers."""
    return {"events": list(EVENTS), "actions": catalog()}


@router.get("/", response_model=list[MacroResponse])
async def list_macros(
    model: str | None = Query(default=None, description="Only macros that apply to this printer model"),
    enabled_only: bool = False,
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    macros = list((await db.execute(select(Macro).order_by(Macro.event, Macro.trigger_layer, Macro.name))).scalars())
    if enabled_only:
        macros = [m for m in macros if m.enabled]
    if model is not None:
        macros = [m for m in macros if macro_targets_model(m, model)]
    return [_response(m) for m in macros]


@router.post("/", response_model=MacroResponse, status_code=201)
async def create_macro(
    data: MacroCreate,
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    macro = Macro()
    _apply(macro, data)
    db.add(macro)
    await db.commit()
    await db.refresh(macro)
    return _response(macro)


@router.put("/{macro_id}", response_model=MacroResponse)
async def update_macro(
    macro_id: int,
    data: MacroUpdate,
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    macro = await db.get(Macro, macro_id)
    if macro is None:
        raise HTTPException(404, "Macro not found")
    _apply(macro, data)
    await db.commit()
    await db.refresh(macro)
    return _response(macro)


@router.delete("/{macro_id}", status_code=204)
async def delete_macro(
    macro_id: int,
    _: User | None = RequirePermissionIfAuthEnabled(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    macro = await db.get(Macro, macro_id)
    if macro is None:
        raise HTTPException(404, "Macro not found")
    await db.delete(macro)
    await db.commit()

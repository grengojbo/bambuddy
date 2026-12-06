"""/macros CRUD and the queue item's macro selection."""

import pytest
from httpx import AsyncClient

LIGHT_OFF_AT_3 = {
    "name": "Light off at layer 3",
    "event": "layer_reached",
    "mqtt_action": "chamber_light",
    "mqtt_action_param": "off",
    "trigger_layer": 3,
    "printer_models": ["P1S"],
}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_meta_lists_events_and_actions(async_client: AsyncClient):
    body = (await async_client.get("/api/v1/macros/meta")).json()
    assert body["events"] == ["print_started", "layer_reached"]
    assert {a["id"] for a in body["actions"]} == {"chamber_light", "print_speed"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_create_list_update_delete(async_client: AsyncClient):
    created = await async_client.post("/api/v1/macros/", json=LIGHT_OFF_AT_3)
    assert created.status_code == 201
    macro = created.json()
    assert macro["printer_models"] == ["P1S"]
    assert macro["action_type"] == "mqtt_action"

    # Filtered by model, long names included.
    assert [m["id"] for m in (await async_client.get("/api/v1/macros/?model=P1S")).json()] == [macro["id"]]
    assert (await async_client.get("/api/v1/macros/?model=X1C")).json() == []

    updated = await async_client.put(
        f"/api/v1/macros/{macro['id']}",
        json={**LIGHT_OFF_AT_3, "event": "print_started", "delay_seconds": 30, "enabled": False},
    )
    assert updated.status_code == 200
    assert updated.json()["trigger_layer"] is None
    assert updated.json()["delay_seconds"] == 30
    assert (await async_client.get("/api/v1/macros/?enabled_only=true")).json() == []

    assert (await async_client.delete(f"/api/v1/macros/{macro['id']}")).status_code == 204
    assert (await async_client.get("/api/v1/macros/")).json() == []
    assert (await async_client.delete(f"/api/v1/macros/{macro['id']}")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.integration
async def test_gcode_and_unknown_actions_are_refused(async_client: AsyncClient):
    response = await async_client.post("/api/v1/macros/", json={**LIGHT_OFF_AT_3, "mqtt_action": "gcode_line"})
    assert response.status_code == 422
    response = await async_client.post("/api/v1/macros/", json={**LIGHT_OFF_AT_3, "trigger_layer": None})
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.integration
async def test_queue_item_keeps_the_selection(async_client: AsyncClient, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id)

    chosen = await async_client.post(
        "/api/v1/queue/", json={"printer_id": printer.id, "archive_id": archive.id, "selected_macro_ids": [4, 7]}
    )
    plain = await async_client.post("/api/v1/queue/", json={"printer_id": printer.id, "archive_id": archive.id})

    assert chosen.json()["selected_macro_ids"] == [4, 7]
    assert plain.json()["selected_macro_ids"] is None

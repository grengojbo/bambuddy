"""The filament calibration routes: payloads, errors and who may call them."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.app.api.routes import filament_calibration as routes
from backend.app.core.config import settings
from backend.app.models import FilamentCalibration
from backend.app.models.print_queue import PrintQueueItem
from backend.app.schemas.filament_calibration import ReplaceCandidate
from backend.app.services import filament_calibration as svc
from backend.app.services.bambu_mqtt import KProfileReadError
from backend.app.services.filament_calibration_kprofile import KProfileTableFull, WriteOutcome

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

URL = "/api/v1/filament-calibrations"
JPEG = b"\xff\xd8\xff\xe0 test photo"
CANDIDATE = ReplaceCandidate(slot_id=4, name="Old PLA", filament_id="P1", k_value="0.020000", suggested=True)
PRESET = {"source": "standard", "id": "x"}


@pytest.fixture
def write(monkeypatch, tmp_path):
    """The printer side of saving a result."""
    write = AsyncMock(return_value=WriteOutcome(cali_idx=7, selected=True, replaced=None))
    client = SimpleNamespace(state=SimpleNamespace(connected=True))
    manager = SimpleNamespace(get_client=lambda _id: client)
    monkeypatch.setattr(svc, "write_and_select", write)
    monkeypatch.setattr(svc, "camera_fallback", AsyncMock(return_value=None))
    monkeypatch.setattr(svc, "printer_manager", manager)
    monkeypatch.setattr(routes, "printer_manager", manager)
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    return write


@pytest.fixture
def make_cal(db_session, printer_factory):
    async def _make(printer=None, queue_status="completed", **overrides):
        printer = printer or await printer_factory(model="P1S")
        item = PrintQueueItem(printer_id=printer.id, status=queue_status)
        db_session.add(item)
        await db_session.flush()
        fields = {
            "printer_id": printer.id,
            "mode": "pa_pattern",
            "material_type": "PLA",
            "filament_id": "Pabc",
            "ams_id": 0,
            "tray_id": 2,
            "nozzle_diameter": "0.4",
            "queue_item_id": item.id,
            **overrides,
        }
        cal = FilamentCalibration(**fields)
        db_session.add(cal)
        await db_session.commit()
        return cal

    return _make


def _auth(jwt: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {jwt}"}


async def _admin(client) -> str:
    await client.post(
        "/api/v1/auth/setup",
        json={"auth_enabled": True, "admin_username": "caladmin", "admin_password": "AdminPass1!"},
    )
    login = await client.post("/api/v1/auth/login", json={"username": "caladmin", "password": "AdminPass1!"})
    return login.json()["access_token"]


async def _user(client, admin: str, name: str, permissions: list[str], printer_ids: list[int] | None = None) -> str:
    group = {"name": name, "permissions": permissions}
    if printer_ids is not None:
        group |= {"restrict_printers": True, "printer_ids": printer_ids}
    created = await client.post("/api/v1/groups/", headers=_auth(admin), json=group)
    assert created.status_code == 201, created.text
    await client.post(
        "/api/v1/users/",
        headers=_auth(admin),
        json={"username": name, "password": "UserPass1!", "group_ids": [created.json()["id"]]},
    )
    login = await client.post("/api/v1/auth/login", json={"username": name, "password": "UserPass1!"})
    assert login.status_code == 200, login.text
    return login.json()["access_token"]


async def test_start_returns_the_calibration_and_lists_it(async_client, db_session, make_cal, monkeypatch):
    started = {}

    async def fake_start(db, user, req, *, queue_ctx):
        started.update(req=req, ctx=queue_ctx)
        return await make_cal(queue_status="pending")

    monkeypatch.setattr(routes, "start_pa_pattern", fake_start)
    body = {"printer_id": 1, "ams_id": 0, "tray_id": 2}
    body |= {f"{slot}_preset": PRESET for slot in ("printer", "process", "filament")}

    response = await async_client.post(f"{URL}/pa-pattern", json=body)

    assert response.status_code == 200, response.text
    row = response.json()
    assert (row["status"], row["queue_status"], row["has_photo"]) == ("queued", "pending", False)
    assert "photo_path" not in row
    assert started["req"].spec.end == 0.08
    assert started["ctx"].review_required is False
    assert [r["id"] for r in (await async_client.get(f"{URL}/")).json()] == [row["id"]]


async def test_list_filters_newest_first_with_live_status(async_client, make_cal):
    first = await make_cal(queue_status="printing")
    second = await make_cal(material_type="pla")
    await make_cal(material_type="PETG")
    await make_cal(mode="fan_tower")

    rows = (await async_client.get(f"{URL}/", params={"material_type": "PLA", "mode": "pa_pattern"})).json()
    assert [(r["id"], r["status"]) for r in rows] == [(second.id, "printed"), (first.id, "printing")]

    rows = (await async_client.get(f"{URL}/", params={"printer_id": first.printer_id})).json()
    assert [r["id"] for r in rows] == [first.id]
    assert len((await async_client.get(f"{URL}/", params={"limit": 1})).json()) == 1


async def test_suggest_is_not_taken_for_an_id(async_client, make_cal):
    await make_cal(status="saved", result_value=0.022)
    response = await async_client.get(f"{URL}/suggest", params={"material_type": "PLA"})
    assert response.status_code == 200
    assert response.json() == {"values": [0.022]}


async def test_result_with_a_photo(async_client, make_cal, write):
    cal = await make_cal()

    response = await async_client.post(
        f"{URL}/{cal.id}/result",
        data={"k_value": "0.024", "replace_slot_id": "0"},
        files={"photo": ("test.jpg", JPEG, "image/jpeg")},
    )

    assert response.status_code == 200, response.text
    row = response.json()
    assert (row["status"], row["result_value"], row["has_photo"], row["photo_source"]) == (
        "saved",
        0.024,
        True,
        "upload",
    )
    assert json.loads(row["result_json"])["cali_idx"] == 7
    assert write.await_args.kwargs["replace_slot_id"] == 0
    photo = await async_client.get(f"{URL}/{cal.id}/photo")
    assert photo.content == JPEG
    assert photo.headers["content-type"] == "image/jpeg"


async def test_result_without_a_photo(async_client, make_cal, write):
    cal = await make_cal()
    row = (await async_client.post(f"{URL}/{cal.id}/result", data={"k_value": "0.024"})).json()
    assert (row["status"], row["has_photo"]) == ("saved", False)
    assert write.await_args.kwargs["replace_slot_id"] is None
    assert (await async_client.get(f"{URL}/{cal.id}/photo")).status_code == 404


async def test_a_photo_over_the_limit_is_413(async_client, make_cal, write):
    cal = await make_cal()
    response = await async_client.post(
        f"{URL}/{cal.id}/result",
        data={"k_value": "0.024"},
        files={"photo": ("big.jpg", JPEG + b"\0" * (10 * 1024 * 1024), "image/jpeg")},
    )
    assert response.status_code == 413
    write.assert_not_awaited()


async def test_a_full_table_offers_candidates(async_client, make_cal, write):
    cal = await make_cal()
    write.side_effect = KProfileTableFull([CANDIDATE])

    response = await async_client.post(f"{URL}/{cal.id}/result", data={"k_value": "0.024"})

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "kprofile_table_full"
    assert detail["message"]
    assert detail["candidates"] == [CANDIDATE.model_dump()]
    assert (await async_client.get(f"{URL}/{cal.id}")).json()["status"] == "printed"


async def test_replace_candidates(async_client, make_cal, write, monkeypatch):
    cal = await make_cal()
    monkeypatch.setattr(routes, "replace_candidates", AsyncMock(return_value=[CANDIDATE]))
    response = await async_client.get(f"{URL}/{cal.id}/replace-candidates")
    assert response.json() == [CANDIDATE.model_dump()]

    monkeypatch.setattr(routes, "replace_candidates", AsyncMock(side_effect=KProfileReadError("silent")))
    assert (await async_client.get(f"{URL}/{cal.id}/replace-candidates")).status_code == 504

    monkeypatch.setattr(routes, "printer_manager", SimpleNamespace(get_client=lambda _id: None))
    assert (await async_client.get(f"{URL}/{cal.id}/replace-candidates")).status_code == 400


async def test_discard(async_client, make_cal):
    cal = await make_cal(queue_status="failed")
    response = await async_client.post(f"{URL}/{cal.id}/discard")
    assert (response.status_code, response.json()["status"]) == (200, "discarded")


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", ""), ("GET", "/photo"), ("GET", "/replace-candidates"), ("POST", "/discard"), ("POST", "/result")],
)
async def test_unknown_id_is_404(async_client, method, path):
    data = {"k_value": "0.02"} if path == "/result" else None
    assert (await async_client.request(method, f"{URL}/999{path}", data=data)).status_code == 404


async def test_result_takes_kprofiles_update(async_client, make_cal, write):
    cal = await make_cal()
    admin = await _admin(async_client)
    reader = await _user(async_client, admin, "reader", ["printers:read"])

    assert (await async_client.get(f"{URL}/{cal.id}", headers=_auth(reader))).status_code == 200
    for method, path in (("POST", "result"), ("POST", "discard"), ("GET", "replace-candidates")):
        response = await async_client.request(
            method,
            f"{URL}/{cal.id}/{path}",
            headers=_auth(reader),
            data={"k_value": "0.024"} if path == "result" else None,
        )
        assert response.status_code == 403, path
    write.assert_not_awaited()

    writer = await _user(async_client, admin, "writer", ["printers:read", "kprofiles:update"])
    response = await async_client.post(f"{URL}/{cal.id}/result", headers=_auth(writer), data={"k_value": "0.024"})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("permissions", [["queue:create"], ["printers:control"]])
async def test_start_takes_both_queue_and_printer_control(async_client, permissions, monkeypatch):
    start = AsyncMock(side_effect=HTTPException(418))
    monkeypatch.setattr(routes, "start_pa_pattern", start)
    user = await _user(async_client, await _admin(async_client), "starter", permissions)
    body = {"printer_id": 1, "ams_id": 0, "tray_id": 2}
    body |= {f"{slot}_preset": PRESET for slot in ("printer", "process", "filament")}
    response = await async_client.post(f"{URL}/pa-pattern", headers=_auth(user), json=body)
    assert response.status_code == 403
    start.assert_not_awaited()


async def test_another_teams_printer_stays_hidden(async_client, printer_factory, make_cal, write):
    """A caller limited to some printers finds no calibration of the others (#1727)."""
    ours, theirs = await printer_factory(model="P1S"), await printer_factory(model="P1S")
    mine, hidden = await make_cal(ours), await make_cal(theirs)
    admin = await _admin(async_client)
    user = _auth(await _user(async_client, admin, "team", ["printers:read", "kprofiles:update"], [ours.id]))

    assert [r["id"] for r in (await async_client.get(f"{URL}/", headers=user)).json()] == [mine.id]
    for method, path in (("GET", ""), ("GET", "/photo"), ("GET", "/replace-candidates"), ("POST", "/discard")):
        assert (await async_client.request(method, f"{URL}/{hidden.id}{path}", headers=user)).status_code == 404
    response = await async_client.post(f"{URL}/{hidden.id}/result", headers=user, data={"k_value": "0.024"})
    assert response.status_code == 404
    write.assert_not_awaited()


async def test_the_photo_loads_in_an_img_tag(async_client, make_cal, write):
    """An <img> sends no Authorization header, only the media token in the URL."""
    from backend.app.core.auth import create_media_token

    cal = await make_cal()
    await async_client.post(
        f"{URL}/{cal.id}/result", data={"k_value": "0.024"}, files={"photo": ("t.jpg", JPEG, "image/jpeg")}
    )
    await _admin(async_client)

    assert (await async_client.get(f"{URL}/{cal.id}/photo")).status_code == 401
    assert (await async_client.get(f"{URL}/{cal.id}/photo", params={"token": "made-up"})).status_code == 401
    token = await create_media_token("caladmin")
    # The photo only: the token opens nothing else.
    assert (await async_client.get(f"{URL}/{cal.id}", params={"token": token})).status_code == 401
    response = await async_client.get(f"{URL}/{cal.id}/photo", params={"token": token})
    assert (response.status_code, response.content) == (200, JPEG)

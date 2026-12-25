"""The tag-matched broadcast says when the spool was last printed from.

The kiosk offers to take the empty-spool weight from the scale on a spool that
was never used. The used weight cannot tell: a weight sync books any shortfall
of a new spool as used.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.settings import Settings
from backend.app.models.spool import Spool

API = "/api/v1/spoolbuddy"
TAG = "AABB1122334455FF"


async def _scan(async_client: AsyncClient) -> dict:
    with patch("backend.app.api.routes.spoolbuddy.ws_manager") as mock_ws:
        mock_ws.broadcast = AsyncMock()
        resp = await async_client.post(f"{API}/nfc/tag-scanned", json={"device_id": "sb-test", "tag_uid": TAG})
    assert resp.status_code == 200
    msg = mock_ws.broadcast.call_args_list[0][0][0]
    assert msg["type"] == "spoolbuddy_tag_matched"
    return msg["spool"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_local_spool(async_client: AsyncClient, db_session: AsyncSession):
    spool = Spool(material="PLA", label_weight=1000, core_weight=152, tag_uid=TAG)
    db_session.add(spool)
    await db_session.commit()

    with patch("backend.app.api.routes.spoolbuddy.ws_manager") as mock_ws:
        mock_ws.broadcast = AsyncMock()
        resp = await async_client.post(
            f"{API}/scale/update-spool-weight", json={"spool_id": spool.id, "weight_grams": 1141}
        )
    assert resp.json()["weight_used"] == 11
    scanned = await _scan(async_client)
    assert scanned["weight_used"] == 11
    assert scanned["last_used"] is None

    await db_session.refresh(spool)
    spool.last_used = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await db_session.commit()
    assert (await _scan(async_client))["last_used"].startswith("2026-01-01T00:00:00")


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("last_used", [None, "2026-01-01T00:00:00Z"])
async def test_spoolman_spool(async_client: AsyncClient, db_session: AsyncSession, last_used):
    db_session.add(Settings(key="spoolman_enabled", value="true"))
    db_session.add(Settings(key="spoolman_url", value="http://spoolman.test:7912"))
    await db_session.commit()
    sm_spool = {
        "id": 24,
        "filament": {"material": "PLA", "name": "PLA", "weight": 1000.0},
        "used_weight": 11.0,
        "archived": False,
        "registered": "2026-01-01T00:00:00Z",
    }
    # Spoolman leaves out the fields that are not set.
    if last_used:
        sm_spool["last_used"] = last_used
    client = MagicMock()
    client.has_tag_api = AsyncMock(return_value=False)
    client.add_native_tags = AsyncMock(return_value=0)
    client.base_url = "http://spoolman.test:7912"
    client.get_spools = AsyncMock(return_value=[sm_spool])
    client.find_spool_by_tag = AsyncMock(return_value=sm_spool)
    with (
        patch("backend.app.services.spoolman.get_spoolman_client", AsyncMock(return_value=client)),
        patch("backend.app.services.spoolman.init_spoolman_client", AsyncMock(return_value=client)),
    ):
        scanned = await _scan(async_client)

    assert "last_used" in scanned
    assert scanned["last_used"] == last_used

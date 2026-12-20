"""Event macros: selection per print job, start and layer triggers, printer verdicts."""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.macro import Macro
from backend.app.schemas.macro import MacroCreate
from backend.app.services import macro_trigger
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.macro_matcher import crossed_layer_macros, find_macros, macro_targets_model
from backend.app.services.mqtt_ack import AckStatus


@pytest.fixture(autouse=True)
def _reset_trigger_state():
    macro_trigger._pending.clear()
    macro_trigger._active.clear()
    macro_trigger._generations.clear()
    yield
    macro_trigger._pending.clear()
    macro_trigger._active.clear()
    macro_trigger._generations.clear()


@pytest.fixture
def session_factory(test_engine):
    return async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


def _client(answers: dict[str, dict] | None = None, state: str = "RUNNING") -> tuple[BambuMQTTClient, list[dict]]:
    """A connected P1S whose printer answers per command name; records what was sent."""
    client = BambuMQTTClient(ip_address="10.0.0.1", serial_number="SN", access_code="c", model="P1S")
    client._client = MagicMock()
    client.state.connected = True
    client.state.state = state
    client.state.mc_print_sub_stage = 0
    sent: list[dict] = []
    answers = answers or {}

    def publish(_topic, body, **_kw):
        payload = json.loads(body)
        key, command = next(iter(payload.items()))
        sent.append(command)
        answer = answers.get(command["command"])
        if answer is not None:
            client._process_message({key: {**command, **answer}})

    client._client.publish.side_effect = publish
    return client, sent


class _Manager:
    def __init__(self, client):
        self.client = client

    def get_client(self, _printer_id):
        return self.client


def _macro(**kw) -> Macro:
    defaults = {
        "id": 1,
        "name": "m",
        "event": "layer_reached",
        "action_type": "mqtt_action",
        "mqtt_action": "chamber_light",
        "mqtt_action_param": "off",
        "trigger_layer": 5,
        "delay_seconds": 0,
        "printer_models": '["*"]',
        "enabled": True,
    }
    defaults.update(kw)
    return Macro(**defaults)


async def _add(db_session, **kw) -> Macro:
    macro = _macro(**kw)
    macro.id = None
    db_session.add(macro)
    await db_session.commit()
    await db_session.refresh(macro)
    return macro


async def _drain():
    for _ in range(5):
        await asyncio.sleep(0)
    pending = [t for t in asyncio.all_tasks() if t.get_name().startswith("macro-")]
    if pending:
        await asyncio.gather(*pending)


class TestMatcher:
    def test_models_are_normalised_on_both_sides(self):
        macro = _macro(printer_models='["X1C"]')
        assert macro_targets_model(macro, "Bambu Lab X1 Carbon")
        assert not macro_targets_model(macro, "P1S")
        assert macro_targets_model(_macro(printer_models='["*"]'), None)
        assert not macro_targets_model(_macro(printer_models="not json"), "X1C")

    def test_only_selected_enabled_macros_for_the_event(self):
        macros = [
            _macro(id=1),
            _macro(id=2, enabled=False),
            _macro(id=3, event="print_started", trigger_layer=None),
            _macro(id=4),
        ]
        assert [m.id for m in find_macros("layer_reached", "P1S", macros, {1, 2, 3})] == [1]

    def test_a_skipped_report_still_crosses_the_layer(self):
        macros = [_macro(id=1, trigger_layer=50), _macro(id=2, trigger_layer=53), _macro(id=3, trigger_layer=None)]
        assert [m.id for m in crossed_layer_macros(macros, 48, 52)] == [1]
        assert crossed_layer_macros(macros, 50, 52) == []


class TestSchema:
    def test_default_param_and_layer_cleanup(self):
        m = MacroCreate(name="x", event="print_started", mqtt_action="print_speed", trigger_layer=3)
        assert m.mqtt_action_param == "2"
        assert m.trigger_layer is None

    @pytest.mark.parametrize(
        "kw",
        [
            {"mqtt_action": "gcode_line"},
            {"mqtt_action": "print_speed", "mqtt_action_param": "9"},
            {"event": "layer_reached", "trigger_layer": None},
            {"event": "print_finished"},
        ],
    )
    def test_refuses_what_cannot_run(self, kw):
        data = {"name": "x", "event": "print_started", "mqtt_action": "chamber_light", **kw}
        with pytest.raises(ValidationError):
            MacroCreate(**data)


class TestPrintStarted:
    @pytest.mark.asyncio
    async def test_runs_the_selected_start_macros(self, db_session, session_factory, printer_factory):
        printer = await printer_factory(model="P1S")
        chosen = await _add(
            db_session, event="print_started", trigger_layer=None, mqtt_action="print_speed", mqtt_action_param="1"
        )
        await _add(db_session, event="print_started", trigger_layer=None)  # not ticked
        client, sent = _client({"print_speed": {"result": "success"}})

        macro_trigger.mark_pending(printer.id, [chosen.id])
        await macro_trigger.print_started(printer.id, session_factory, _Manager(client))
        await _drain()

        assert [c["command"] for c in sent] == ["print_speed"]
        assert sent[0]["param"] == "1"
        assert sent[0]["sequence_id"] != "0"

    @pytest.mark.asyncio
    async def test_a_print_nobody_dispatched_runs_nothing(self, db_session, session_factory, printer_factory):
        printer = await printer_factory(model="P1S")
        await _add(db_session, event="print_started", trigger_layer=None)
        client, sent = _client()

        await macro_trigger.print_started(printer.id, session_factory, _Manager(client))
        await _drain()

        assert sent == []

    @pytest.mark.asyncio
    async def test_a_stale_pending_selection_is_dropped(self, db_session, session_factory, printer_factory):
        printer = await printer_factory(model="P1S")
        macro = await _add(db_session, event="print_started", trigger_layer=None)
        client, sent = _client()
        macro_trigger.mark_pending(printer.id, [macro.id])
        stamp, ids = macro_trigger._pending[printer.id]
        macro_trigger._pending[printer.id] = (stamp - macro_trigger.PENDING_TTL_S - 1, ids)

        await macro_trigger.print_started(printer.id, session_factory, _Manager(client))
        await _drain()

        assert sent == []


class TestRunAction:
    @pytest.mark.asyncio
    async def test_light_refusal_is_reported(self):
        client, sent = _client({"ledctrl": {"result": "fail", "reason": "busy"}})

        status = await macro_trigger.run_action(client, _macro(mqtt_action_param="on"))

        assert status == AckStatus.REFUSED
        assert [c["led_node"] for c in sent] == ["chamber_light", "chamber_light2"]
        assert sent[0]["led_mode"] == "on"

    @pytest.mark.asyncio
    async def test_light_accepted_through_the_system_answer(self):
        client, _ = _client({"ledctrl": {"result": "success"}})
        assert await macro_trigger.run_action(client, _macro()) == AckStatus.ACCEPTED

    @pytest.mark.asyncio
    async def test_a_delayed_action_for_a_finished_print_is_skipped(self):
        client, sent = _client()
        status = await macro_trigger.run_action(client, _macro(), still_current=lambda: False)
        assert status is None and sent == []


class TestLayerReached:
    @pytest.mark.asyncio
    async def test_fires_once_per_crossing_and_records_it(
        self, db_session, session_factory, printer_factory, archive_factory
    ):
        printer = await printer_factory(model="P1S")
        archive = await archive_factory(printer.id, status="printing")
        macro = await _add(db_session, trigger_layer=5)
        client, sent = _client({"ledctrl": {"result": "success"}})
        manager = _Manager(client)
        macro_trigger.mark_pending(printer.id, [macro.id])
        await macro_trigger.print_started(printer.id, session_factory, manager)

        for layer in (2, 4, 6, 7):
            await macro_trigger.layer_changed(printer.id, layer, session_factory, manager)
        await _drain()

        assert [c["led_node"] for c in sent] == ["chamber_light", "chamber_light2"]
        await db_session.refresh(archive)
        assert archive.extra_data["layer_macros_fired"] == [macro.id]
        assert archive.extra_data["selected_macro_ids"] == [macro.id]

    @pytest.mark.asyncio
    async def test_a_restart_mid_print_neither_loses_nor_repeats(
        self, db_session, session_factory, printer_factory, archive_factory
    ):
        printer = await printer_factory(model="P1S")
        archive = await archive_factory(printer.id, status="printing")
        early = await _add(db_session, trigger_layer=5)
        late = await _add(db_session, trigger_layer=20, mqtt_action="print_speed", mqtt_action_param="3")
        client, sent = _client({"ledctrl": {"result": "success"}, "print_speed": {"result": "success"}})
        manager = _Manager(client)
        macro_trigger.mark_pending(printer.id, [early.id, late.id])
        await macro_trigger.print_started(printer.id, session_factory, manager)
        await macro_trigger.layer_changed(printer.id, 6, session_factory, manager)
        await _drain()
        sent.clear()

        # Restart: memory gone; the fresh client reports from layer 0 again.
        macro_trigger._active.clear()
        await macro_trigger.layer_changed(printer.id, 21, session_factory, manager)
        await _drain()

        assert [c["command"] for c in sent] == ["print_speed"]
        await db_session.refresh(archive)
        assert archive.extra_data["layer_macros_fired"] == sorted([early.id, late.id])

    @pytest.mark.asyncio
    async def test_calibration_layers_do_not_count(self, db_session, session_factory, printer_factory):
        printer = await printer_factory(model="P1S")
        macro = await _add(db_session, trigger_layer=2)
        client, sent = _client(state="PREPARE")
        manager = _Manager(client)
        macro_trigger.mark_pending(printer.id, [macro.id])
        await macro_trigger.print_started(printer.id, session_factory, manager)

        await macro_trigger.layer_changed(printer.id, 3, session_factory, manager)
        client.state.state = "RUNNING"
        client.state.mc_print_sub_stage = 14
        await macro_trigger.layer_changed(printer.id, 4, session_factory, manager)
        await _drain()

        assert sent == []

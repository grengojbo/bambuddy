"""Writing the calibrated K: update, replace, read back, select on the slot."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.models.slot_preset import SlotPresetMapping
from backend.app.services import filament_calibration_kprofile as svc
from backend.app.services.bambu_mqtt import CALI_ACK_UNCONFIRMED, KProfile, KProfileReadError

TRAY = {
    "id": "2",
    "tray_info_idx": "Pabc",
    "tray_type": "PLA",
    "tray_sub_brands": "Acme PLA",
    "tray_color": "FF8800FF",
    "nozzle_temp_min": "190",
    "nozzle_temp_max": "230",
}


def _profile(slot_id, filament_id, name=None, k="0.020000", extruder_id=0):
    return KProfile(
        slot_id=slot_id,
        extruder_id=extruder_id,
        nozzle_id="HS00-0.4",
        nozzle_diameter="0.4",
        filament_id=filament_id,
        name=name or f"profile {slot_id}",
        k_value=k,
        setting_id=f"PF{slot_id}",
    )


class FakeClient:
    """A printer's K table: an add lands only while there is room."""

    def __init__(self, table, capacity=20, slots=(TRAY,)):
        self.table = list(table)
        self.capacity = capacity
        self.lost_adds = 0  # how many adds vanish without an answer
        self.refuse_adds = False
        self.refuse_deletes = False
        self.ignore_deletes = False
        self.unreadable_after_write = False
        self.deletes = []
        self.writes = []
        self._acks = {}
        self.state = SimpleNamespace(
            connected=True,
            raw_data={"ams": [{"id": "0", "tray": list(slots)}], "vt_tray": []},
            nozzles=[SimpleNamespace(nozzle_diameter="0.4", nozzle_type="HS01")],
        )

    async def get_kprofiles(self, nozzle_diameter="0.4", **_kwargs):
        if self.unreadable_after_write and self.writes:
            raise KProfileReadError("no answer")
        return list(self.table)

    def set_kprofile(self, **kwargs):
        self.writes.append(kwargs)
        seq = f"s{len(self.writes)}"
        # The refusal is of the new profile; one put back is taken.
        if self.refuse_adds and len(self.writes) == 1:
            self._acks[seq] = (False, "no space")
            return seq
        self._acks[seq] = (True, CALI_ACK_UNCONFIRMED)
        if len(self.writes) > self.lost_adds and len(self.table) < self.capacity:
            slot_id = max((p.slot_id for p in self.table), default=-1) + 1
            self.table.append(_profile(slot_id, kwargs["filament_id"], kwargs["name"], kwargs["k_value"]))
        return seq

    def delete_kprofile(self, **kwargs):
        self.deletes.append(kwargs)
        self._acks["d"] = (not self.refuse_deletes, "busy" if self.refuse_deletes else "")
        if not self.refuse_deletes and not self.ignore_deletes:
            self.table = [p for p in self.table if p.slot_id != kwargs["cali_idx"]]
        return "d"

    async def await_cali_ack(self, seq):
        return self._acks[seq]


@pytest.fixture(autouse=True)
def configure(monkeypatch):
    configure = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(svc, "configure_ams_slot", configure)
    monkeypatch.setattr(svc.asyncio, "sleep", AsyncMock())
    return configure


async def _write(db, client, **overrides):
    fields = {
        "printer_id": 1,
        "client": client,
        "ams_id": 0,
        "tray_id": 2,
        "filament_id": "Pabc",
        "name": "Acme PLA PA 2026-01-02",
        "k_value": 0.024,
        "nozzle_diameter": "0.4",
        "replace_slot_id": None,
        **overrides,
    }
    return await svc.write_and_select(db, None, **fields)


async def test_updates_existing_profile_of_same_filament(db_session, configure):
    client = FakeClient([_profile(1, "GFL99"), _profile(2, "Pabc", "Acme PLA old")])

    outcome = await _write(db_session, client)

    assert outcome.replaced == "Acme PLA old"
    assert outcome.selected is True
    assert [(p.filament_id, p.k_value) for p in client.table] == [("GFL99", "0.020000"), ("Pabc", "0.024000")]
    assert outcome.cali_idx == client.table[1].slot_id
    [deleted] = client.deletes
    assert (deleted["cali_idx"], deleted["setting_id"], deleted["nozzle_id"]) == (2, "PF2", "HS00-0.4")
    call = configure.await_args.kwargs
    assert call["cali_idx"] == outcome.cali_idx
    assert (call["tray_info_idx"], call["kprofile_filament_id"]) == ("Pabc", "Pabc")
    assert (call["nozzle_temp_min"], call["nozzle_temp_max"]) == (190, 230)


async def test_updates_the_profile_the_slot_uses_when_the_filament_has_several(db_session):
    """A generic id is shared by every brand on it: take the one in use, not the first."""
    client = FakeClient(
        [_profile(1, "Pabc", "Brand A"), _profile(5, "Pabc", "Brand B")], slots=({**TRAY, "cali_idx": 5},)
    )

    assert (await _write(db_session, client)).replaced == "Brand B"
    assert "Brand A" in [p.name for p in client.table]


async def test_several_profiles_of_the_filament_and_none_in_use_are_all_kept(db_session):
    """Which brand's it is, only the user knows."""
    client = FakeClient([_profile(1, "Pabc", "Brand A"), _profile(5, "Pabc", "Brand B")])
    assert (await _write(db_session, client)).replaced is None
    assert client.deletes == []
    assert len(client.table) == 3


async def test_another_extruders_profile_is_not_updated(db_session):
    client = FakeClient([_profile(1, "Pabc", extruder_id=1)])
    assert (await _write(db_session, client)).replaced is None
    assert client.deletes == []


async def test_adds_new_profile_when_room(db_session):
    client = FakeClient([_profile(i, f"P{i}") for i in range(3)])

    outcome = await _write(db_session, client)

    assert client.deletes == []
    assert outcome == svc.WriteOutcome(cali_idx=3, selected=True, replaced=None)
    [write] = client.writes
    # A profile with no nozzle id is what the slicer never writes.
    assert (write["nozzle_id"], write["slot_id"], write["k_value"]) == ("HS00-0.4", 0, "0.024000")


async def test_full_table_without_choice_raises_with_candidates_and_deletes_nothing(db_session):
    client = FakeClient([_profile(i, f"P{i}") for i in range(15)], capacity=15)

    with pytest.raises(svc.KProfileTableFull) as exc:
        await _write(db_session, client)

    assert len(client.table) == 15
    assert client.deletes == []
    assert len(exc.value.candidates) == 15
    assert sum(c.suggested for c in exc.value.candidates) == 1


async def test_full_table_with_choice_replaces_chosen_profile(db_session):
    # Index 0 is a real profile, not "none chosen".
    client = FakeClient([_profile(i, f"P{i}") for i in range(15)], capacity=15)

    outcome = await _write(db_session, client, replace_slot_id=0)

    assert outcome.replaced == "profile 0"
    ids = [p.filament_id for p in client.table]
    assert "P0" not in ids
    assert "Pabc" in ids
    assert len(ids) == 15


async def test_unknown_replace_slot_is_rejected(db_session):
    client = FakeClient([_profile(1, "P1")])
    with pytest.raises(ValueError):
        await _write(db_session, client, replace_slot_id=9)
    assert client.deletes == []
    assert client.writes == []


async def test_an_add_lost_after_the_delete_puts_the_old_profile_back(db_session, configure):
    """No answer, and not in the table: the K is not on the printer, so it is not saved."""
    client = FakeClient([_profile(1, "P1", "keep me", k="0.031000")])
    client.lost_adds = 1

    with pytest.raises(svc.KProfileWriteError, match="'keep me' was kept"):
        await _write(db_session, client, replace_slot_id=1)

    assert [(p.name, p.filament_id, p.k_value) for p in client.table] == [("keep me", "P1", "0.031000")]
    configure.assert_not_awaited()


async def test_a_put_back_that_did_not_land_names_the_lost_profile(db_session):
    """An unanswered write counts as sent, not as done: only the table tells."""
    client = FakeClient([_profile(1, "P1", "keep me", k="0.031000")])
    client.lost_adds = 99

    with pytest.raises(svc.KProfileWriteError, match=r"'keep me' \(K 0\.031000\) is no longer on the printer"):
        await _write(db_session, client, replace_slot_id=1)


async def test_a_delete_that_was_not_applied_keeps_one_copy(db_session):
    client = FakeClient([_profile(i, f"P{i}") for i in range(3)], capacity=3)
    client.ignore_deletes = True

    with pytest.raises(svc.KProfileWriteError, match="'profile 1' was kept"):
        await _write(db_session, client, replace_slot_id=1)

    assert len(client.writes) == 1
    assert len(client.table) == 3


async def test_an_unreadable_table_after_a_replacement_is_saved_not_selected(db_session):
    client = FakeClient([_profile(1, "Pabc", "old")])
    client.unreadable_after_write = True
    assert await _write(db_session, client) == svc.WriteOutcome(cali_idx=None, selected=False, replaced="old")


async def test_a_refused_replacement_puts_the_old_profile_back(db_session):
    client = FakeClient([_profile(1, "P1", "keep me", k="0.031000")], capacity=1)
    client.refuse_adds = True

    with pytest.raises(svc.KProfileWriteError, match="no space"):
        await _write(db_session, client, replace_slot_id=1)

    assert [(p.name, p.filament_id, p.k_value) for p in client.table] == [("keep me", "P1", "0.031000")]


async def test_a_profile_that_could_not_be_put_back_is_named(db_session, monkeypatch):
    """Gone from the printer: its K is then only in this message."""
    client = FakeClient([_profile(1, "P1", "keep me", k="0.031000")])
    monkeypatch.setattr(client, "set_kprofile", lambda **_kwargs: None)

    with pytest.raises(svc.KProfileWriteError, match=r"'keep me' \(K 0\.031000\) is no longer"):
        await _write(db_session, client, replace_slot_id=1)


async def test_a_refused_delete_writes_nothing(db_session):
    client = FakeClient([_profile(1, "Pabc")])
    client.refuse_deletes = True
    with pytest.raises(svc.KProfileWriteError, match="busy"):
        await _write(db_session, client)
    assert client.writes == []
    assert len(client.table) == 1


async def test_a_refusal_on_an_empty_table_is_not_a_full_one(db_session):
    client = FakeClient([])
    client.refuse_adds = True
    with pytest.raises(svc.KProfileWriteError, match="no space"):
        await _write(db_session, client)


async def test_an_unreadable_table_after_the_write_is_saved_not_selected(db_session):
    """The write went out; not being able to read it back does not make the table full."""
    client = FakeClient([_profile(1, "P1")])
    client.unreadable_after_write = True
    assert await _write(db_session, client) == svc.WriteOutcome(cali_idx=None, selected=False, replaced=None)


async def test_select_failure_is_not_an_error(db_session, configure):
    configure.side_effect = RuntimeError("boom")
    client = FakeClient([])

    outcome = await _write(db_session, client)

    assert outcome.selected is False
    assert outcome.cali_idx is not None
    assert [p.filament_id for p in client.table] == ["Pabc"]


@pytest.mark.parametrize("slots", [(), ({**TRAY, "tray_info_idx": "GFG99", "tray_type": "PETG"},)])
async def test_a_slot_holding_something_else_is_left_alone(db_session, configure, slots):
    """Selecting would turn the new spool into the calibrated filament."""
    outcome = await _write(db_session, FakeClient([], slots=slots))
    assert outcome.cali_idx is not None
    assert outcome.selected is False
    configure.assert_not_awaited()


@pytest.mark.parametrize(
    ("source", "recorded_for", "expected"),
    [("cloud", "Pabc", "PFUS123"), ("cloud", "GFG99", ""), ("local", "Pabc", "")],
)
async def test_the_slots_cloud_preset_survives(db_session, configure, printer_factory, source, recorded_for, expected):
    printer = await printer_factory()
    db_session.add(
        SlotPresetMapping(
            printer_id=printer.id,
            ams_id=0,
            tray_id=2,
            preset_id="PFUS123",
            preset_name="Acme PLA",
            preset_source=source,
            tray_info_idx=recorded_for,
        )
    )
    await db_session.commit()

    await _write(db_session, FakeClient([]), printer_id=printer.id)

    assert configure.await_args.kwargs["setting_id"] == expected


async def test_suggested_candidate_skips_loaded_filaments():
    client = FakeClient([_profile(1, "Pabc"), _profile(2, "P2"), _profile(3, "P3")])
    candidates = await svc.replace_candidates(client, client.state, "0.4")
    assert [c.slot_id for c in candidates if c.suggested] == [2]


async def test_nothing_is_suggested_when_every_profile_is_loaded():
    client = FakeClient([_profile(1, "Pabc")])
    assert [c.suggested for c in await svc.replace_candidates(client, client.state, "0.4")] == [False]


async def test_every_configure_parameter_is_passed(db_session, configure):
    """Called as a function, a parameter left out is FastAPI's Query object, not its default."""
    import inspect

    from backend.app.api.routes.printers import configure_ams_slot

    await _write(db_session, FakeClient([]))

    assert set(configure.await_args.kwargs) == set(inspect.signature(configure_ams_slot).parameters)

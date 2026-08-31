import json

import pytest

from usbipd_mapper import errors
from usbipd_mapper.common import device, store


def _dev(id_="10c4:ea60/S1", busid="1-1", connected=True, state="NotShared", description="Widget"):
    return device.Device(
        id=id_,
        instance_id=rf"USB\VID_1111&PID_2222\{id_}",
        busid=busid if connected else None,
        vid="1111",
        pid="2222",
        serial="S1",
        description=description,
        client_ip=None,
        persisted_guid=None,
        state=state,
    )


def test_update_creates_new_record():
    records = store.update({}, [_dev()], "2026-08-29T00:00:00Z")
    rec = records["10c4:ea60/S1"]
    assert rec.first_seen == rec.last_seen == "2026-08-29T00:00:00Z"
    assert rec.descriptions == ["Widget"]
    assert rec.busids_seen == ["1-1"]
    assert rec.connected is True


def test_update_preserves_first_seen_advances_last_seen():
    records = store.update({}, [_dev()], "2026-08-29T00:00:00Z")
    records = store.update(records, [_dev()], "2026-08-29T00:10:00Z")
    rec = records["10c4:ea60/S1"]
    assert rec.first_seen == "2026-08-29T00:00:00Z"
    assert rec.last_seen == "2026-08-29T00:10:00Z"


def test_update_appends_new_busid_and_description_without_duplicating():
    records = store.update({}, [_dev(busid="1-1")], "t0")
    records = store.update(records, [_dev(busid="1-1")], "t1")  # unchanged, no dup
    records = store.update(records, [_dev(busid="2-3")], "t2")  # moved socket
    rec = records["10c4:ea60/S1"]
    assert rec.busids_seen == ["1-1", "2-3"]
    assert rec.descriptions == ["Widget"]


def test_update_flips_connected_off_for_devices_no_longer_reported():
    records = store.update({}, [_dev(id_="a", connected=True)], "t0")
    records = store.update(records, [], "t1")  # usbipd no longer reports it at all
    assert records["a"].connected is False
    assert records["a"].last_seen == "t0"  # untouched — it wasn't seen this run


def test_eviction_caps_at_500_evicting_oldest_last_seen():
    records = {}
    for i in range(510):
        records = store.update(records, [_dev(id_=f"dev-{i}", busid=f"{i}-1")], f"t{i:04d}")
    assert len(records) == store.MAX_HISTORY
    assert "dev-0" not in records
    assert "dev-509" in records


def test_save_load_round_trip_is_atomic(tmp_path):
    path = tmp_path / "cfg" / store.STATE_FILENAME
    records = store.update({}, [_dev()], "2026-08-29T00:00:00Z")
    store.save(path, store.StateDoc(records=records))
    assert path.exists()
    assert not list(path.parent.glob("*.tmp*"))  # temp file cleaned up via os.replace

    loaded = store.load(path)
    assert loaded.records.keys() == records.keys()
    assert loaded.records["10c4:ea60/S1"].descriptions == ["Widget"]


def test_load_missing_file_is_empty_history(tmp_path):
    doc = store.load(tmp_path / "no-such-state.json")
    assert doc.records == {}
    assert doc.leases == []
    assert doc.pending == []
    assert doc.extra == {}


# ── PHASE.md 0.5: read-modify-write must preserve keys this build doesn't model ──


def test_unknown_top_level_and_per_device_keys_survive_a_write(tmp_path):
    path = tmp_path / store.STATE_FILENAME
    path.write_text(
        json.dumps(
            {
                "schema": 2,
                "devices": [
                    {
                        "id": "a",
                        "first_seen": "t0",
                        "last_seen": "t0",
                        "future_device_field": "kept-per-device",
                    }
                ],
                "leases": [],
                "pending_enrollment": [],
                "future_top_level_field": "kept-top-level",
            }
        )
    )

    doc = store.load(path)
    assert doc.extra == {"future_top_level_field": "kept-top-level"}
    assert doc.records["a"].extra == {"future_device_field": "kept-per-device"}

    store.save(path, doc)

    raw = json.loads(path.read_text())
    assert raw["future_top_level_field"] == "kept-top-level"
    assert raw["devices"][0]["future_device_field"] == "kept-per-device"


def test_unknown_keys_survive_through_update_of_unrelated_devices(tmp_path):
    """A write that only touches *other* devices must not drop the unknown
    field on a device it never looked at."""
    path = tmp_path / store.STATE_FILENAME
    path.write_text(
        json.dumps(
            {
                "schema": 2,
                "devices": [
                    {"id": "untouched", "first_seen": "t0", "last_seen": "t0", "note": "do-not-lose-me"},
                ],
            }
        )
    )
    doc = store.load(path)
    doc.records = store.update(doc.records, [_dev(id_="new-device")], "t1")
    store.save(path, doc)

    raw = json.loads(path.read_text())
    by_id = {d["id"]: d for d in raw["devices"]}
    assert by_id["untouched"]["note"] == "do-not-lose-me"
    assert "new-device" in by_id


# ── phase 0.1 task 5: a missing known field is a StateError, not a TypeError ──


def test_missing_required_field_raises_state_error_naming_file_and_record(tmp_path):
    path = tmp_path / store.STATE_FILENAME
    path.write_text(
        json.dumps({"schema": 2, "devices": [{"id": "10c4:ea60/0001", "first_seen": "t0"}]})
    )
    with pytest.raises(errors.StateError) as excinfo:
        store.load(path)
    assert str(path) in excinfo.value.message
    assert "10c4:ea60/0001" in excinfo.value.message
    assert "last_seen" in excinfo.value.message
    assert excinfo.value.detail["record_id"] == "10c4:ea60/0001"
    assert excinfo.value.detail["missing"] == ["last_seen"]


def test_schema_1_bare_array_migrates_and_rekeys_on_canonical_id(tmp_path):
    path = tmp_path / store.STATE_FILENAME
    path.write_text(
        json.dumps(
            [
                {
                    "id": r"USB\VID_10C4&PID_EA60\0001",
                    "first_seen": "t0",
                    "last_seen": "t1",
                    "busids_seen": ["3-3"],
                    "connected": True,
                }
            ]
        )
    )
    doc = store.load(path)
    assert "10c4:ea60/0001" in doc.records
    assert doc.records["10c4:ea60/0001"].vid == "10c4"

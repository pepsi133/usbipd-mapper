import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli, errors
from usbipd_mapper.commands import doctor
from usbipd_mapper.common import device as device_mod
from usbipd_mapper.common import store as store_mod
from usbipd_mapper.host import usbipd


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    path = tmp_path / "cfg"
    path.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(path))
    return path


def _mock_host(monkeypatch, devices_raw, policy_text, list_text=""):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: devices_raw)
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: policy_text)
    monkeypatch.setattr(usbipd, "list_text", lambda exe: list_text)


CONSISTENT_GUID = "11111111-1111-1111-1111-111111111111"
VACANT_GUID = "22222222-2222-2222-2222-222222222222"
MISMATCH_GUID = "33333333-3333-3333-3333-333333333333"
FOREIGN_GUID = "44444444-4444-4444-4444-444444444444"
HW_GUID = "55555555-5555-5555-5555-555555555555"

CP2102_CONSISTENT = {
    "BusId": "3-3",
    "ClientIPAddress": None,
    "Description": "CP2102 USB to UART Bridge Controller",
    "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
    "PersistedGuid": CONSISTENT_GUID,
}
NRF_NOW_ELSEWHERE = {
    # Occupies the busid the mismatch policy was created for a *different*
    # device -- this is the poly-headset-on-the-nRF's-socket shape.
    "BusId": "10-1",
    "ClientIPAddress": None,
    "Description": "Poly headset",
    "InstanceId": r"USB\VID_047F&PID_0000\5&AAAAAAAA&0&1",
    "PersistedGuid": MISMATCH_GUID,
}
FOREIGN_DEVICE = {
    "BusId": "7-1",
    "ClientIPAddress": None,
    "Description": "Some webcam nobody enrolled",
    "InstanceId": r"USB\VID_0AAA&PID_0BBB\SERIALX",
    "PersistedGuid": FOREIGN_GUID,
}
HW_COVERED_DEVICE = {
    "BusId": "8-1",
    "ClientIPAddress": None,
    "Description": "Another FTDI",
    "InstanceId": r"USB\VID_0403&PID_6001\OTHERSERIAL",
    "PersistedGuid": HW_GUID,
}

POLICY_TEXT = (
    "GUID                                  EFFECT  OPERATION  BUSID  VID:PID\n"
    f"{CONSISTENT_GUID}  Allow   AutoBind   3-3\n"
    f"{VACANT_GUID}  Allow   AutoBind   9-9\n"
    f"{MISMATCH_GUID}  Allow   AutoBind   10-1\n"
    f"{FOREIGN_GUID}  Allow   AutoBind   7-1\n"
    f"{HW_GUID}  Allow   AutoBind          0403:6001\n"
)


def _seed_state(cfg_dir, records):
    store_mod.save(cfg_dir / store_mod.STATE_FILENAME, store_mod.StateDoc(records=records))


def test_doctor_classifies_all_five_categories(cfg, monkeypatch):
    _mock_host(monkeypatch, [CP2102_CONSISTENT, NRF_NOW_ELSEWHERE, FOREIGN_DEVICE, HW_COVERED_DEVICE], POLICY_TEXT)
    _seed_state(
        cfg,
        {
            "10c4:ea60/0001": store_mod.HistoryRecord(
                id="10c4:ea60/0001", first_seen="t0", last_seen="t0", policy_guid=CONSISTENT_GUID,
                descriptions=["CP2102 USB to UART Bridge Controller"],
            ),
            "1915:521f/NRFTESTSERIAL1": store_mod.HistoryRecord(
                id="1915:521f/NRFTESTSERIAL1", first_seen="t0", last_seen="t0", policy_guid=VACANT_GUID,
                descriptions=["Nordic nRF52840"],
            ),
            "1915:5211/OLDSERIAL": store_mod.HistoryRecord(
                id="1915:5211/OLDSERIAL", first_seen="t0", last_seen="t0", policy_guid=MISMATCH_GUID,
                descriptions=["The original device enrolled at 10-1"],
            ),
            "0000:0000@nowhere": store_mod.HistoryRecord(
                id="0000:0000@nowhere", first_seen="t0", last_seen="t0", policy_guid=None,
                descriptions=["Ancient, unplugged, unenrolled"],
            ),
        },
    )

    code, out, _ = run(["--json", "doctor"])
    assert code == 0
    entries = json.loads(out)["data"]["inventory"]["entries"]
    by_category = {}
    for e in entries:
        by_category.setdefault(e["category"], []).append(e)

    assert by_category["consistent"][0]["id"] == "10c4:ea60/0001"

    (vacant,) = by_category["drifted/vacant"]
    assert vacant["enrolled_id"] == "1915:521f/NRFTESTSERIAL1"
    assert vacant["busid"] == "9-9"

    (mismatch,) = by_category["drifted/mismatch"]
    assert mismatch["enrolled_id"] == "1915:5211/OLDSERIAL"
    assert mismatch["occupant_description"] == "Poly headset"

    foreign_busid = [e for e in by_category["foreign"] if e.get("busid") == "7-1"]
    assert foreign_busid, "a busid-scoped policy with no state.json claimant must be foreign"

    foreign_hw = [e for e in by_category["foreign"] if e.get("vid_pid") == "0403:6001"]
    assert foreign_hw, "a --hardware-id rule was never created by this tool and is always foreign"

    (orphaned,) = by_category["orphaned_record"]
    assert orphaned["id"] == "0000:0000@nowhere"


def test_doctor_human_output_shows_the_vacant_drift_line(cfg, monkeypatch):
    _mock_host(monkeypatch, [], f"GUID  EFFECT  OPERATION  BUSID  VID:PID\n{VACANT_GUID}  Allow  AutoBind  9-9\n")
    _seed_state(
        cfg,
        {
            "1915:521f/NRFTESTSERIAL1": store_mod.HistoryRecord(
                id="1915:521f/NRFTESTSERIAL1", first_seen="t0", last_seen="t0", policy_guid=VACANT_GUID,
                descriptions=["Nordic nRF52840"],
            ),
        },
    )
    code, out, _ = run(["doctor"])
    assert code == 0
    assert "[WARN]" in out
    assert "drifted/vacant" in out
    assert "busid 9-9 is now empty" in out


def test_doctor_reports_rejected_config_entries_without_failing(cfg, monkeypatch):
    _mock_host(monkeypatch, [], "GUID  EFFECT  OPERATION  BUSID  VID:PID\n")
    (cfg / "config.toml").write_text(
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\nmode = "until_reboot"\n'
    )
    code, out, _ = run(["--json", "doctor"])
    assert code == 0
    data = json.loads(out)["data"]
    assert data["config"]["ok"] is False
    (violation,) = data["config"]["rejected"]
    assert violation["key"] == "mode"


def test_doctor_still_works_when_usbipd_cannot_be_found(cfg, monkeypatch):
    def missing(configured_path=None):
        raise errors.UsbipdNotFoundError("usbipd.exe not found on PATH")

    monkeypatch.setattr(usbipd, "find_usbipd_exe", missing)
    code, out, _ = run(["--json", "doctor"])
    assert code == 0
    data = json.loads(out)["data"]
    assert data["inventory"]["ok"] is False
    assert "usbipd.exe" in data["inventory"]["error"]
    assert data["context"]
    assert data["config_dir"] == str(cfg)


def test_doctor_empty_host_reports_nothing_to_do(cfg, monkeypatch):
    _mock_host(monkeypatch, [], "GUID  EFFECT  OPERATION  BUSID  VID:PID\n")
    code, out, _ = run(["--json", "doctor"])
    assert code == 0
    assert json.loads(out)["data"]["inventory"]["entries"] == []


# ── phase 0.1 tasks 1-2: classify() driven by exposure, not belief ──────────


def test_task1_live_device_with_record_but_no_policy_is_not_consistent():
    """A device this tool enrolled, then someone ran `usbipd policy remove`
    on outside the tool: the bind survives, but no policy governs it any
    more. `consistent` requires a policy -- this must never be it."""
    dev_raw = {
        "BusId": "5-2",
        "ClientIPAddress": None,
        "Description": "CP2102 USB to UART Bridge Controller",
        "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
        "PersistedGuid": "99999999-9999-9999-9999-999999999999",
    }
    # The policy text carries no rule for this GUID at all -- it was removed.
    policy_text = "GUID  EFFECT  OPERATION  BUSID  VID:PID\n"
    devices = [device_mod.Device.from_raw(dev_raw, policy_text, "")]
    records = {
        "10c4:ea60/0001": store_mod.HistoryRecord(
            id="10c4:ea60/0001",
            first_seen="t0",
            last_seen="t0",
            policy_guid="99999999-9999-9999-9999-999999999999",
            descriptions=["CP2102 USB to UART Bridge Controller"],
        ),
    }

    entries = doctor.classify(devices, records, policy_text, [])

    assert [e["category"] for e in entries] == [doctor.UNMANAGED_EXPOSED]
    (entry,) = entries
    assert entry["category"] != doctor.CONSISTENT
    assert entry["busid"] == "5-2"
    assert entry["message"]


def test_task1_connected_notshared_device_is_never_described_as_absent():
    """PHASE.md task 1 acceptance: a live, `NotShared`, unenrolled device --
    ``list`` reports it ``connected: true`` -- must never be classified
    ``orphaned_record`` (whose message asserts "not currently plugged in"),
    and its own message must not claim absence either."""
    dev_raw = {
        "BusId": "2-1",
        "ClientIPAddress": None,
        "Description": "USB Serial Converter",
        "InstanceId": r"USB\VID_0403&PID_6001\PRESENTSERIAL",
        "PersistedGuid": None,
    }
    policy_text = "GUID  EFFECT  OPERATION  BUSID  VID:PID\n"
    devices = [device_mod.Device.from_raw(dev_raw, policy_text, "")]
    assert devices[0].connected is True
    assert devices[0].state == device_mod.STATE_NOT_SHARED
    records = {
        "0403:6001/PRESENTSERIAL": store_mod.HistoryRecord(
            id="0403:6001/PRESENTSERIAL",
            first_seen="t0",
            last_seen="t0",
            policy_guid=None,
            descriptions=["USB Serial Converter"],
        ),
    }

    entries = doctor.classify(devices, records, policy_text, [])

    assert [e["category"] for e in entries] == [doctor.PRESENT_UNENROLLED]
    (entry,) = entries
    assert entry["category"] != doctor.ORPHANED_RECORD
    assert "not currently plugged in" not in entry["message"]
    assert "absent" not in entry["message"]
    assert entry["busid"] == "2-1"


def test_doctor_default_view_hides_present_unenrolled_but_history_flag_shows_it(cfg, monkeypatch):
    dev_raw = {
        "BusId": "2-1",
        "ClientIPAddress": None,
        "Description": "USB Serial Converter",
        "InstanceId": r"USB\VID_0403&PID_6001\PRESENTSERIAL",
        "PersistedGuid": None,
    }
    _mock_host(monkeypatch, [dev_raw], "GUID  EFFECT  OPERATION  BUSID  VID:PID\n")
    _seed_state(
        cfg,
        {
            "0403:6001/PRESENTSERIAL": store_mod.HistoryRecord(
                id="0403:6001/PRESENTSERIAL", first_seen="t0", last_seen="t0", policy_guid=None,
                descriptions=["USB Serial Converter"],
            ),
        },
    )

    code, out, _ = run(["--json", "doctor"])
    assert code == 0
    data = json.loads(out)["data"]
    assert data["inventory"]["entries"] == []
    assert data["inventory"]["history_hidden"] == 1

    code, out, _ = run(["--json", "doctor", "--history"])
    assert code == 0
    data = json.loads(out)["data"]
    (entry,) = data["inventory"]["entries"]
    assert entry["category"] == doctor.PRESENT_UNENROLLED
    assert data["inventory"]["history_hidden"] == 0

    code, out, _ = run(["doctor"])
    assert "present-but-unenrolled device(s) hidden" in out
    assert "PRESENTSERIAL" not in out

    code, out, _ = run(["doctor", "--history"])
    assert "present, unenrolled" in out


def test_task2_live_shared_device_with_no_policy_and_no_record_is_reported():
    """`usbipd bind --busid X` is a normal elevated operation, run once, by
    an admin, an older tool, or a previous session -- it survives reboots
    with no policy and no state.json record. This must not vanish."""
    dev_raw = {
        "BusId": "5-2",
        "ClientIPAddress": None,
        "Description": "Some webcam",
        "InstanceId": r"USB\VID_0AAA&PID_0BBB\SERIALX",
        "PersistedGuid": "88888888-8888-8888-8888-888888888888",
    }
    policy_text = "GUID  EFFECT  OPERATION  BUSID  VID:PID\n"
    devices = [device_mod.Device.from_raw(dev_raw, policy_text, "")]

    entries = doctor.classify(devices, {}, policy_text, [])

    assert len(entries) == 1
    (entry,) = entries
    assert entry["category"] == doctor.FOREIGN
    assert entry["busid"] == "5-2"
    assert entry["message"]


# ── closure D5: doctor shows a forced bind ───────────────────────────────


def test_consistent_entry_carries_forced_and_the_report_says_so(cfg, monkeypatch):
    policy_text = f"GUID  EFFECT  OPERATION  BUSID  VID:PID\n{CONSISTENT_GUID}  Allow  AutoBind  3-3  -\n"
    list_text = "3-3    10c4:ea60  CP2102 USB to UART Bridge Controller   Shared (forced)\n"
    _mock_host(monkeypatch, [CP2102_CONSISTENT], policy_text, list_text)
    state = store_mod.StateDoc()
    state.records["10c4:ea60/0001"] = store_mod.HistoryRecord(
        id="10c4:ea60/0001", first_seen="t0", last_seen="t0", policy_guid=CONSISTENT_GUID
    )
    store_mod.save(cfg / store_mod.STATE_FILENAME, state)
    code, out, _ = run(["--json", "doctor"])
    assert code == 0, out
    (entry,) = [e for e in json.loads(out)["data"]["inventory"]["entries"] if e["category"] == doctor.CONSISTENT]
    assert entry["forced"] is True
    code, out, _ = run(["doctor"])
    assert code == 0
    assert "forced" in out

"""End-to-end ``detach`` tests (PHASE.md task 4, acceptance item 8).

``detach`` is unelevated (docs/MEASURED.md "Privilege boundary") -- these
tests assert ``host.elevate.run_elevated`` is never even imported into, let
alone called from, this path. The debounce (docs/MEASURED.md "Timing") is
exercised directly by making the fake ``usbipd.state`` report the device
absent on the first read and ``Shared`` on the second.
"""

import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli
from usbipd_mapper.commands import detach as detach_cmd
from usbipd_mapper.host import usbipd

DEVICE_A = {  # 3-3, Attached to a guest
    "BusId": "3-3",
    "ClientIPAddress": "192.0.2.11",
    "Description": "CP2102 USB to UART Bridge Controller",
    "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
    "PersistedGuid": "11111111-2222-3333-4444-555555555555",
}
DEVICE_B = {  # 3-5, also Attached
    "BusId": "3-5",
    "ClientIPAddress": "192.0.2.11",
    "Description": "FTDI FT232",
    "InstanceId": r"USB\VID_0403&PID_6001\SERIALCCC",
    "PersistedGuid": "22222222-3333-4444-5555-666666666666",
}
GUID_A = "11111111-2222-3333-4444-555555555555"
GUID_B = "22222222-3333-4444-5555-666666666666"
POLICY_TEXT = f"GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n{GUID_A}  Allow  AutoBind  3-3  -\n{GUID_B}  Allow  AutoBind  3-5  -\n"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(autouse=True)
def isolated_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(tmp_path / "cfg"))
    return tmp_path / "cfg"


@pytest.fixture
def fake_usbipd(monkeypatch):
    state = {"devices": [dict(DEVICE_A), dict(DEVICE_B)], "policy": POLICY_TEXT}
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: state["devices"])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: state["policy"])
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")

    def fake_detach(exe, busid):
        for dev in state["devices"]:
            if dev.get("BusId") == busid:
                dev["ClientIPAddress"] = None  # Shared, policy (PersistedGuid) intact

    monkeypatch.setattr(usbipd, "detach", fake_detach)
    return state


def test_detach_returns_device_to_shared_not_notshared(fake_usbipd):
    """acceptance item 8: detach 3-3 -> Shared (bound and enrolled), not
    NotShared, and no UAC is ever attempted -- unelevated end to end."""
    code, out, _ = run(["--json", "detach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["detached"] == [{"id": "10c4:ea60/0001", "busid": "3-3", "state": "Shared"}]
    assert envelope["warnings"] == []

    code, out, _ = run(["--json", "list"])
    row = next(d for d in json.loads(out)["data"]["devices"] if d["busid"] == "3-3")
    assert row["state"] == "Shared"


def test_detach_debounces_the_post_detach_vanish_window(fake_usbipd):
    """docs/MEASURED.md "Timing": a device is absent from `usbipd state` for
    under a second right after a detach. A single read must not report that
    as failure -- the poll has to re-read and see it reappear Shared."""
    real_state = usbipd.state
    reads = {"n": 0}

    def flaky_state(exe):
        reads["n"] += 1
        if reads["n"] == 1:
            # First call is _common.refresh()'s pre-detach read, must be
            # normal. Make only the *first post-detach* read vanish.
            return real_state(exe)
        if reads["n"] == 2:
            return [d for d in fake_usbipd["devices"] if d["BusId"] != "3-3"]
        return real_state(exe)

    usbipd.state = flaky_state
    try:
        code, out, _ = run(["--json", "detach", "3-3"])
    finally:
        usbipd.state = real_state
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["detached"] == [{"id": "10c4:ea60/0001", "busid": "3-3", "state": "Shared"}]
    assert envelope["warnings"] == []


def test_detach_not_attached_is_a_noop_with_a_warning(fake_usbipd):
    fake_usbipd["devices"][0]["ClientIPAddress"] = None  # already Shared
    code, out, _ = run(["--json", "detach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["detached"] == []
    assert any("not Attached" in w for w in envelope["warnings"])


def test_detach_all_detaches_every_attached_device(fake_usbipd):
    code, out, _ = run(["--json", "detach", "--all"])
    assert code == 0
    envelope = json.loads(out)
    busids = {e["busid"] for e in envelope["data"]["detached"]}
    assert busids == {"3-3", "3-5"}

    code, out, _ = run(["--json", "list"])
    states = {d["busid"]: d["state"] for d in json.loads(out)["data"]["devices"]}
    assert states == {"3-3": "Shared", "3-5": "Shared"}


def test_detach_selector_and_all_together_is_usage_error(fake_usbipd):
    code, out, _ = run(["--json", "detach", "3-3", "--all"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"


def test_detach_neither_selector_nor_all_is_usage_error(fake_usbipd):
    code, out, _ = run(["--json", "detach"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"


def test_detach_all_one_failure_does_not_lose_the_others(fake_usbipd, monkeypatch):
    """--all is the safe bulk op: one device's detach failing must not
    prevent the others from detaching."""
    from usbipd_mapper import errors

    real_detach = usbipd.detach

    def flaky_detach(exe, busid):
        if busid == "3-3":
            raise errors.UsbipdCallError("usbipd detach --busid 3-3 failed: boom")
        real_detach(exe, busid)

    monkeypatch.setattr(usbipd, "detach", flaky_detach)

    code, out, _ = run(["--json", "detach", "--all"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["detached"] == [{"id": "0403:6001/SERIALCCC", "busid": "3-5", "state": "Shared"}]
    assert any("3-3" in w and "failed" in w for w in envelope["warnings"])


def test_detach_never_touches_elevate():
    """Unelevated end to end -- ``host.elevate`` is never even imported."""
    assert not hasattr(detach_cmd, "elevate")

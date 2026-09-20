import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli
from usbipd_mapper.host import usbipd


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(autouse=True)
def isolated_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(tmp_path / "cfg"))


CP2102_RAW = {
    "BusId": "3-3",
    "ClientIPAddress": None,
    "Description": "CP2102 USB to UART Bridge Controller",
    "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
    "PersistedGuid": None,
}
FTDI_ALLOWED_GUID = "aaaaaaaa-1111-2222-3333-444444444444"
FTDI_RAW = {
    "BusId": "6-4",
    "ClientIPAddress": None,
    "Description": "USB Serial Converter",
    "InstanceId": r"USB\VID_0403&PID_6001\FTDITESTSERIAL1",
    "PersistedGuid": FTDI_ALLOWED_GUID,
}
POLICY_TEXT = (
    "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n"
    f"{FTDI_ALLOWED_GUID}  Allow  AutoBind  6-4  -\n"
)


@pytest.fixture
def fake_host(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: [CP2102_RAW, FTDI_RAW])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: POLICY_TEXT)
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")


def test_list_json_shows_every_device_with_id_and_policy_coverage(fake_host):
    code, out, _ = run(["--json", "list"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["ok"] is True
    devices = {d["id"]: d for d in envelope["data"]["devices"]}
    assert devices["10c4:ea60/0001"]["policy_covers"] is False
    assert devices["10c4:ea60/0001"]["state"] == "NotShared"
    assert devices["0403:6001/FTDITESTSERIAL1"]["policy_covers"] is True
    assert devices["0403:6001/FTDITESTSERIAL1"]["state"] == "Shared"


def test_list_shows_configured_name(tmp_path, fake_host, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    (cfg / "config.toml").write_text('[[device]]\nname = "uart-bench-3v3"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n')

    code, out, _ = run(["--json", "list"])
    assert code == 0
    devices = {d["id"]: d for d in json.loads(out)["data"]["devices"]}
    assert devices["10c4:ea60/0001"]["name"] == "uart-bench-3v3"
    assert devices["0403:6001/FTDITESTSERIAL1"]["name"] is None


def test_list_degrades_gracefully_on_a_rejected_config(tmp_path, fake_host, monkeypatch):
    """A config phase 0.5 hasn't rewritten yet must not take `list` down."""
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    (cfg / "config.toml").write_text(
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\nmode = "until_reboot"\n'
    )

    code, out, _ = run(["--json", "list"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["ok"] is True
    assert any("config.toml" in w for w in envelope["warnings"])


def test_list_human_output_renders_a_table(fake_host):
    code, out, _ = run(["list"])
    assert code == 0
    assert "BUSID" in out
    assert "3-3" in out


def test_list_reports_serial_collisions_as_warnings(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    collide_a = {**CP2102_RAW, "BusId": "3-3"}
    collide_b = {**CP2102_RAW, "BusId": "3-5"}
    monkeypatch.setattr(usbipd, "state", lambda exe: [collide_a, collide_b])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n")
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")

    code, out, _ = run(["--json", "list"])
    envelope = json.loads(out)
    assert code == 0
    assert any("not unique" in w for w in envelope["warnings"])


def test_list_json_fails_when_usbipd_exe_is_missing(monkeypatch):
    from usbipd_mapper import errors

    def missing(configured_path=None):
        raise errors.UsbipdNotFoundError("usbipd.exe not found on PATH")

    monkeypatch.setattr(usbipd, "find_usbipd_exe", missing)
    code, out, _ = run(["--json", "list"])
    assert code == 1
    envelope = json.loads(out)
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "usbipd_not_found"


# ── closure D5: list shows a forced bind ───────────────────────────────────


def test_list_shows_forced_in_json_and_in_the_state_column(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: [CP2102_RAW, FTDI_RAW])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: POLICY_TEXT)
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "6-4    0403:6001  USB Serial Converter   Shared (forced)\n")
    code, out, _ = run(["--json", "list"])
    assert code == 0
    devices = {d["id"]: d for d in json.loads(out)["data"]["devices"]}
    assert devices["0403:6001/FTDITESTSERIAL1"]["forced"] is True
    assert devices["10c4:ea60/0001"]["forced"] is False
    code, out, _ = run(["list"])
    assert code == 0
    assert "Shared (forced)" in out

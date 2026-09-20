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


CP2102_SERIAL_RAW = {
    "BusId": "3-3",
    "ClientIPAddress": None,
    "Description": "CP2102 USB to UART Bridge Controller",
    "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
    "PersistedGuid": None,
}
FTDI_PORT_PATH_RAW = {
    "BusId": "6-2",
    "ClientIPAddress": None,
    "Description": "USB Serial Converter",
    "InstanceId": r"USB\VID_0403&PID_6001\5&3B5FD5D2&0&9",
    "PersistedGuid": None,
}
MOUSE_RAW = {
    "BusId": "1-9",
    "ClientIPAddress": None,
    "Description": "Wireless receiver",
    "InstanceId": r"USB\VID_046D&PID_C539\SER0001",
    "PersistedGuid": None,
}


@pytest.fixture
def fake_host(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: [CP2102_SERIAL_RAW, FTDI_PORT_PATH_RAW, MOUSE_RAW])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: "GUID  EFFECT  OPERATION  BUSID\n")
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")


def test_match_bulk_json_reports_a_row_per_connected_device(fake_host):
    code, out, _ = run(["--json", "match"])
    assert code == 0
    rows = {r["device"]["id"]: r for r in json.loads(out)["data"]["devices"]}
    assert rows["10c4:ea60/0001"]["durable_match"] == {"vid_pid": "10c4:ea60", "serial": "0001"}
    assert rows["0403:6001@6-2"]["durable_match"] is None
    assert "port-path" in rows["0403:6001@6-2"]["durable_match_refusal"]


def test_match_selector_announces_model_wide_match_in_json_warnings(fake_host, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    (cfg / "config.toml").write_text('[[device]]\nname = "any-cp2102"\nmatch = {vid_pid = "10c4:ea60"}\n')

    code, out, _ = run(["--json", "match", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["device"]["device_match"]["model_wide"] is True
    assert any("vid_pid alone" in w for w in envelope["warnings"])


def test_match_selector_reports_protected_status(fake_host):
    code, out, _ = run(["--json", "match", "1-9"])
    assert code == 0
    row = json.loads(out)["data"]["device"]
    assert row["protected"] is True
    assert row["protected_reason"]


def test_match_human_bulk_output_renders_a_table(fake_host):
    code, out, _ = run(["match"])
    assert code == 0
    assert "BUSID" in out
    assert "3-3" in out


def test_match_human_selector_output_shows_durable_match_refusal(fake_host):
    code, out, _ = run(["match", "6-2"])
    assert code == 0
    assert "refused" in out

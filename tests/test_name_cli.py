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


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    path = tmp_path / "cfg"
    path.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(path))
    return path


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


@pytest.fixture
def fake_host(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: [CP2102_SERIAL_RAW, FTDI_PORT_PATH_RAW])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: "GUID  EFFECT  OPERATION  BUSID\n")
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")


# ── PHASE.md acceptance 4: refuses a device it cannot durably match ─────────


def test_name_refuses_a_port_path_only_device_with_distinct_exit_code(cfg, fake_host):
    code, out, _ = run(["--json", "name", "6-2", "my-ftdi"])
    envelope = json.loads(out)
    assert code == 10
    assert envelope["error"]["code"] == "no_durable_match"
    assert "vid_pid alone" in envelope["error"]["message"]
    assert not (cfg / "config.toml").exists()


def test_name_succeeds_on_a_device_with_a_real_serial(cfg, fake_host):
    code, out, _ = run(["--json", "name", "3-3", "bench-3v3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["match"] == {"vid_pid": "10c4:ea60", "serial": "0001"}
    assert 'name = "bench-3v3"' in (cfg / "config.toml").read_text()


# ── PHASE.md acceptance 5: preserves comments ────────────────────────────────


def test_name_preserves_comments_and_alignment(cfg, fake_host):
    (cfg / "config.toml").write_text(
        "# keep me\n[[vm]]\nname    = \"lab-vm-01\"   # aligned\nssh     = \"user@192.0.2.10\"\n"
        "ssh_key = \"/k\"\nhost_ip = \"192.0.2.1\"\n"
    )
    code, _, _ = run(["--json", "name", "3-3", "bench-3v3"])
    assert code == 0
    text = (cfg / "config.toml").read_text()
    assert "# keep me" in text
    assert "# aligned" in text
    assert 'ssh_key = "/k"' in text


# ── PHASE.md acceptance 6: refuses a rejected config, exit 9, no write ───────


def test_name_refuses_a_rejected_config_with_no_partial_write(cfg, fake_host):
    bad = "[[rule]]\nname = \"r1\"\nmatch = {vid_pid = \"10c4:ea60\", serial = \"0001\"}\nmode = \"until_reboot\"\n"
    (cfg / "config.toml").write_text(bad)
    code, out, _ = run(["--json", "name", "3-3", "bench-3v3"])
    envelope = json.loads(out)
    assert code == 9
    assert envelope["error"]["code"] == "config_rejected"
    assert (cfg / "config.toml").read_text() == bad  # unchanged, not partially written


# ── --clear ───────────────────────────────────────────────────────────────


def test_name_clear_removes_an_existing_name(cfg, fake_host):
    (cfg / "config.toml").write_text('[[device]]\nname = "old"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n')
    code, out, _ = run(["--json", "name", "3-3", "--clear"])
    assert code == 0
    assert json.loads(out)["data"]["cleared"] is True
    assert '[[device]]' not in (cfg / "config.toml").read_text()


def test_name_clear_reports_false_when_nothing_to_clear(cfg, fake_host):
    code, out, _ = run(["--json", "name", "3-3", "--clear"])
    assert code == 0
    assert json.loads(out)["data"]["cleared"] is False


# ── usage errors ──────────────────────────────────────────────────────────


def test_name_rejects_name_and_clear_together(cfg, fake_host):
    code, out, _ = run(["--json", "name", "3-3", "bench", "--clear"])
    assert code == 2


def test_name_requires_a_name_or_clear(cfg, fake_host):
    code, out, _ = run(["--json", "name", "3-3"])
    assert code == 2

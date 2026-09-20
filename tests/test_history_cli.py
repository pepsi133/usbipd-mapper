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


@pytest.fixture
def fake_host(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: [CP2102_RAW])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: "GUID  EFFECT  OPERATION  BUSID\n")
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")


def test_history_on_empty_records_says_so_plainly(fake_host):
    """PHASE.md task 6: records are currently empty (phase 0.5b cleared
    them), and this must say so rather than print an empty table."""
    code, out, _ = run(["--json", "history"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["devices"] == []
    assert "no history" in envelope["data"]["message"]

    code, out, _ = run(["history"])
    assert code == 0
    assert "no history" in out


def test_history_shows_a_synthetic_fixture_record(fake_host, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    (cfg / "state.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "devices": [
                    {
                        "id": "0403:6001/GONE1",
                        "first_seen": "2026-01-01T00:00:00Z",
                        "last_seen": "2026-01-02T00:00:00Z",
                        "descriptions": ["USB Serial Converter"],
                        "busids_seen": ["6-4"],
                        "connected": False,
                        "last_state": "NotShared",
                        "vid": "0403",
                        "pid": "6001",
                        "serial": "GONE1",
                    }
                ],
            }
        )
    )
    code, out, _ = run(["--json", "history"])
    assert code == 0
    envelope = json.loads(out)
    (row,) = envelope["data"]["devices"]
    assert row["id"] == "0403:6001/GONE1"
    assert row["currently_connected"] is False
    assert row["busids_seen"] == ["6-4"]


def test_history_marks_a_record_still_live_as_currently_connected(fake_host, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    (cfg / "state.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "devices": [
                    {
                        "id": "10c4:ea60/0001",
                        "first_seen": "2026-01-01T00:00:00Z",
                        "last_seen": "2026-01-01T00:00:00Z",
                        "vid": "10c4",
                        "pid": "ea60",
                        "serial": "0001",
                    }
                ],
            }
        )
    )
    code, out, _ = run(["--json", "history"])
    assert code == 0
    (row,) = json.loads(out)["data"]["devices"]
    assert row["currently_connected"] is True


def test_history_human_output_renders_a_table(fake_host, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    (cfg / "state.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "devices": [
                    {
                        "id": "10c4:ea60/0001",
                        "first_seen": "2026-01-01T00:00:00Z",
                        "last_seen": "2026-01-01T00:00:00Z",
                        "vid": "10c4",
                        "pid": "ea60",
                        "serial": "0001",
                    }
                ],
            }
        )
    )
    code, out, _ = run(["history"])
    assert code == 0
    assert "10c4:ea60/0001" in out

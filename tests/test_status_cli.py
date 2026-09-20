"""Host-side ``usbipd-mapper status`` (PHASE.md task 6).

Read-only, so everything here is real code over a faked ``usbipd state`` and
a scratch config dir. The guest's own ``status`` (phase 4) is a different
command reached by context and is covered in ``test_guest_cli.py``.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli, context
from usbipd_mapper.commands import status as status_cmd
from usbipd_mapper.common import leases as leases_mod
from usbipd_mapper.host import bootid, usbipd

POLICY_TEXT = "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n"

CP2102_SHARED = {
    "BusId": "3-3",
    "ClientIPAddress": None,
    "Description": "CP2102 USB to UART Bridge Controller",
    "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
    "PersistedGuid": "guid-1",
}
CP2102_ATTACHED = {**CP2102_SHARED, "ClientIPAddress": "192.0.2.11"}

CONFIG = """
[[device]]
name = "uart-bench-3v3"
match = { vid_pid = "10c4:ea60", serial = "0001" }

[[vm]]
name = "lab-vm-01"
ssh = "user@192.0.2.11"
ssh_key = "/nonexistent/key"
host_ip = "192.0.2.10"

[[rule]]
name  = "uart-to-lab01"
match = { vid_pid = "10c4:ea60", serial = "0001" }
vm    = "lab-vm-01"
mode  = "permanent"
"""

DEVICE_ID = "10c4:ea60/0001"
BOOT_ID = "2026-08-30T07:00:00.0000000Z"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    d = tmp_path / "cfg"
    d.mkdir()
    (d / "config.toml").write_text(CONFIG)
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(d))
    return d


@pytest.fixture
def fake_state(monkeypatch):
    state = {"devices": [CP2102_ATTACHED], "policy": POLICY_TEXT}
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: state["devices"])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: state["policy"])
    monkeypatch.setattr(usbipd, "list_text", lambda exe: state.get("list", ""))
    monkeypatch.setattr(bootid, "current_boot_id", lambda refresh=False: BOOT_ID)
    return state


def _info(config_dir: Path) -> context.RuntimeInfo:
    return context.RuntimeInfo(context=context.Context.WSL, config_dir=config_dir)


def _write_lease(cfg: Path, **over) -> None:
    base = dict(
        id=DEVICE_ID,
        busid="3-3",
        vm="lab-vm-01",
        mode=leases_mod.MODE_TTL,
        attached_at="2026-08-30T11:00:00Z",
        expires_at="2999-01-01T00:00:00Z",
        boot_id=None,
    )
    base.update(over)
    leases_mod.save(cfg / "state.json", [leases_mod.Lease(**base)])


# ── no leases ────────────────────────────────────────────────────────────


def test_no_leases(cfg, fake_state):
    data = status_cmd.handle(None, _info(cfg))["data"]
    assert data["leases"] == []
    assert data["boot_id"] == BOOT_ID


def test_human_output_when_there_is_nothing_to_show(cfg, fake_state):
    code, out, _ = run(["status"])
    assert code == 0
    assert out.strip() == "no leases"


# ── device label ─────────────────────────────────────────────────────────


def test_row_uses_the_configured_name(cfg, fake_state):
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["name"] == "uart-bench-3v3"


def test_row_falls_back_to_the_description_with_no_config_name(cfg, fake_state):
    (cfg / "config.toml").write_text("")
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["name"] == "CP2102 USB to UART Bridge Controller"


def test_row_falls_back_to_the_id_with_no_live_device_at_all(cfg, fake_state):
    fake_state["devices"] = []
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["name"] == DEVICE_ID


# ── the live-vs-recorded busid split ─────────────────────────────────────


def test_busid_reflects_where_the_device_is_now_not_where_the_lease_was_written(cfg, fake_state):
    """docs/MEASURED.md "Bus addressing": a reboot can renumber the bus, so
    the recorded address can name an empty socket by the time anyone reads
    this."""
    fake_state["devices"] = [{**CP2102_ATTACHED, "BusId": "10-2"}]
    _write_lease(cfg, busid="3-3")
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["busid"] == "10-2"
    assert row["recorded_busid"] == "3-3"


# ── the live-state disagreement (PHASE.md task 6) ─────────────────────────


def test_an_attached_unexpired_lease_has_no_anomaly(cfg, fake_state):
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["attached"] is True
    assert row["expired"] is False
    assert row["anomaly"] is None


def test_an_expired_but_still_attached_lease_is_flagged(cfg, fake_state):
    """PHASE.md task 5: status must render an expired-but-still-attached
    lease distinctly, so the sweep-hasn't-run gap is visible rather than
    implied."""
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["expired"] is True
    assert row["attached"] is True
    assert row["anomaly"] == status_cmd.ANOMALY_EXPIRED_BUT_ATTACHED


def test_an_unattached_lease_is_flagged_not_attached(cfg, fake_state):
    fake_state["devices"] = [CP2102_SHARED]  # enrolled, not attached
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["attached"] is False
    assert row["anomaly"] == status_cmd.ANOMALY_NOT_ATTACHED


def test_a_lease_from_a_previous_boot_is_flagged_distinctly_not_as_not_attached(cfg, fake_state):
    """PHASE.md task 7: after a reboot, status must recognise the lease is
    from a previous boot rather than just reporting it as unattached."""
    fake_state["devices"] = [CP2102_SHARED]
    _write_lease(cfg, boot_id="an-older-boot")
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["boot_matches"] is False
    assert row["anomaly"] == status_cmd.ANOMALY_PREVIOUS_BOOT


def test_a_lease_from_the_current_boot_matches(cfg, fake_state):
    _write_lease(cfg, boot_id=BOOT_ID)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["boot_matches"] is True


def test_a_lease_with_no_recorded_boot_id_has_an_unknown_match(cfg, fake_state):
    _write_lease(cfg, boot_id=None)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["boot_matches"] is None


def test_an_unreadable_current_boot_id_warns_and_leaves_matches_unknown(cfg, fake_state, monkeypatch):
    monkeypatch.setattr(bootid, "current_boot_id", lambda refresh=False: None)
    _write_lease(cfg, boot_id="an-older-boot")
    envelope = status_cmd.handle(None, _info(cfg))
    (row,) = envelope["data"]["leases"]
    assert row["boot_matches"] is None
    assert any("LastBootUpTime" in w for w in envelope["warnings"])


# ── CLI surface ──────────────────────────────────────────────────────────


def test_json_envelope(cfg, fake_state):
    _write_lease(cfg)
    code, out, _ = run(["--json", "status"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["ok"] is True and envelope["command"] == "status"
    assert envelope["data"]["leases"][0]["id"] == DEVICE_ID


def test_human_output_lists_the_lease_table(cfg, fake_state):
    _write_lease(cfg)
    code, out, _ = run(["status"])
    assert code == 0
    assert "uart-bench-3v3" in out
    assert "3-3" in out
    assert "lab-vm-01" in out


def test_human_output_shows_the_anomaly_column(cfg, fake_state):
    fake_state["devices"] = [CP2102_SHARED]
    _write_lease(cfg)
    code, out, _ = run(["status"])
    assert code == 0
    assert status_cmd.ANOMALY_NOT_ATTACHED in out


def test_status_is_read_only(cfg, fake_state):
    """BUILD.md's fixed strict/lenient boundary: status is one of the
    read-only inspection commands and must not write state.json."""
    _write_lease(cfg)
    before = (cfg / "state.json").read_text()
    run(["status"])
    after = (cfg / "state.json").read_text()
    assert before == after


def test_status_degrades_gracefully_on_a_rejected_config(cfg, fake_state):
    """Read-only commands tolerate a rejected config rather than dying on
    it (non-negotiable 6's fixed boundary) -- name lookups are lost, the
    rest of the row still renders."""
    (cfg / "config.toml").write_text(
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\nmode = "until_reboot"\n'
    )
    _write_lease(cfg)
    code, out, _ = run(["--json", "status"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["ok"] is True
    assert any("config.toml" in w for w in envelope["warnings"])
    # No config name to fall back to, but the live device's own description
    # still resolves -- only the id fallback is unavailable here.
    assert envelope["data"]["leases"][0]["name"] == "CP2102 USB to UART Bridge Controller"


# ── closure D5: status shows a forced bind ───────────────────────────────


def test_row_carries_forced_and_the_table_says_so(cfg, fake_state):
    fake_state["list"] = "3-3    10c4:ea60  CP2102 USB to UART Bridge Controller   Shared (forced)\n"
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["forced"] is True
    code, out, _ = run(["status"])
    assert code == 0
    assert "forced" in out


def test_row_forced_is_false_for_a_plain_shared_device(cfg, fake_state):
    _write_lease(cfg)
    (row,) = status_cmd.handle(None, _info(cfg))["data"]["leases"]
    assert row["forced"] is False

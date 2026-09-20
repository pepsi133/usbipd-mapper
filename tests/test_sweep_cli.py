"""``usbipd-mapper sweep`` (PHASE.md task 5).

The real ``usbipd detach`` is mocked at ``host.usbipd.detach`` — everything
this command decides happens before that call, and the attach/detach tests
already cover the wrapper itself. What is tested here is the deciding: what
counts as expired, what counts as gone, the debounce that stops a sweep
landing in the post-detach blind spot from dropping every lease it owns,
that a failed detach keeps its lease rather than orphaning an attachment,
and that a ttl lease survives a host reboot un-attached rather than being
misreported as expired.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli, context
from usbipd_mapper.commands import sweep as sweep_cmd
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
[[vm]]
name = "lab-vm-01"
ssh = "user@192.0.2.11"
ssh_key = "/nonexistent/key"
host_ip = "192.0.2.10"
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
    state = {"devices": [CP2102_ATTACHED], "policy": POLICY_TEXT, "detached": []}
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: state["devices"])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: state["policy"])
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")
    monkeypatch.setattr(usbipd, "detach", lambda exe, busid: state["detached"].append(busid))
    monkeypatch.setattr(bootid, "current_boot_id", lambda refresh=False: BOOT_ID)
    return state


def _info(config_dir: Path) -> context.RuntimeInfo:
    return context.RuntimeInfo(context=context.Context.WSL, config_dir=config_dir)


def _write_lease(cfg: Path, **over) -> leases_mod.Lease:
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
    lease = leases_mod.Lease(**base)
    leases_mod.save(cfg / "state.json", [lease])
    return lease


def _devices(cfg: Path):
    from usbipd_mapper.commands import _common

    return _common.refresh(_info(cfg)).devices


def _sweep(cfg, devices=None, **kw):
    kw.setdefault("recheck", lambda: devices if devices is not None else _devices(cfg))
    return sweep_cmd.run_sweep(_info(cfg), devices if devices is not None else _devices(cfg), **kw)


# ── nothing to do ────────────────────────────────────────────────────────


def test_no_leases_is_a_clean_no_op(cfg, fake_state):
    outcome = _sweep(cfg)
    assert outcome.swept == [] and outcome.kept == []
    assert fake_state["detached"] == []


def test_an_unexpired_attached_lease_is_kept(cfg, fake_state):
    _write_lease(cfg)
    outcome = _sweep(cfg)
    assert outcome.swept == []
    assert [e["busid"] for e in outcome.kept] == ["3-3"]
    assert fake_state["detached"] == []
    assert len(leases_mod.load(cfg / "state.json")) == 1


# ── expiry ───────────────────────────────────────────────────────────────


def test_an_expired_ttl_lease_is_detached_and_dropped(cfg, fake_state):
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    outcome = _sweep(cfg)
    assert [(e["busid"], e["reason"], e["detached"]) for e in outcome.swept] == [("3-3", "ttl", True)]
    assert fake_state["detached"] == ["3-3"]
    assert leases_mod.load(cfg / "state.json") == []


def test_a_permanent_lease_never_expires_on_the_clock(cfg, fake_state):
    _write_lease(cfg, mode=leases_mod.MODE_PERMANENT, expires_at=None)
    outcome = _sweep(cfg)
    assert outcome.swept == []
    assert [e["busid"] for e in outcome.kept] == ["3-3"]


def test_an_expired_lease_whose_device_is_already_detached_is_dropped_quietly(cfg, fake_state):
    """PHASE.md task 5: the user detached it by hand, or the guest rebooted.
    There is nothing to detach."""
    fake_state["devices"] = [CP2102_SHARED]
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    outcome = _sweep(cfg)
    assert outcome.swept[0]["detached"] is False
    assert fake_state["detached"] == []
    assert leases_mod.load(cfg / "state.json") == []


def test_a_failed_detach_keeps_the_lease_for_the_next_sweep(cfg, fake_state, monkeypatch):
    from usbipd_mapper import errors

    def boom(exe, busid):
        raise errors.UsbipdCallError("usbipd detach 3-3 failed: nope")

    monkeypatch.setattr(usbipd, "detach", boom)
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    outcome = _sweep(cfg)
    assert outcome.swept == []
    assert any("detach failed" in w for w in outcome.warnings)
    assert len(leases_mod.load(cfg / "state.json")) == 1


# ── verify against reality, with a debounce ──────────────────────────────


def test_a_lease_over_a_device_that_is_no_longer_attached_is_dropped(cfg, fake_state):
    """The untested-suspend case (docs/MEASURED.md "Host suspend"): the
    lease looks valid, the attachment is gone. Reality wins."""
    _write_lease(cfg)
    fake_state["devices"] = [CP2102_SHARED]
    outcome = _sweep(cfg)
    assert [(e["busid"], e["reason"]) for e in outcome.swept] == [("3-3", "gone")]
    assert fake_state["detached"] == []  # nothing to detach -- it isn't attached
    assert leases_mod.load(cfg / "state.json") == []


def test_a_lease_whose_device_vanished_entirely_is_dropped(cfg, fake_state):
    _write_lease(cfg)
    fake_state["devices"] = []
    outcome = _sweep(cfg)
    assert outcome.swept[0]["reason"] == "gone"


def test_the_post_detach_blind_spot_never_drops_a_lease(cfg, fake_state):
    """docs/MEASURED.md "Timing": a device is absent from `usbipd state`
    entirely for under a second right after a detach, then returns as
    Shared. A sweep landing in that window must re-read before concluding
    anything."""
    _write_lease(cfg)
    outcome = _sweep(cfg, devices=[], recheck=lambda: [d for d in _devices(cfg)])
    assert outcome.swept == []
    assert [e["busid"] for e in outcome.kept] == ["3-3"]
    assert len(leases_mod.load(cfg / "state.json")) == 1


def test_the_recheck_only_runs_when_a_lease_looks_gone(cfg, fake_state):
    calls = []

    def recheck():
        calls.append(1)
        return _devices(cfg)

    _write_lease(cfg)
    _sweep(cfg, recheck=recheck)
    assert calls == []  # attached on the first read -- no reason to pay 1.5s


def test_a_still_gone_lease_after_the_recheck_is_dropped(cfg, fake_state):
    _write_lease(cfg)
    outcome = _sweep(cfg, devices=[], recheck=lambda: [])
    assert outcome.swept[0]["reason"] == "gone"


def test_an_unreadable_current_boot_id_warns_about_a_suspect_lease(cfg, fake_state, monkeypatch):
    monkeypatch.setattr(bootid, "current_boot_id", lambda refresh=False: None)
    _write_lease(cfg)
    fake_state["devices"] = [CP2102_SHARED]
    outcome = _sweep(cfg)
    assert outcome.boot_id is None
    assert any("LastBootUpTime" in w for w in outcome.warnings)


# ── --dry-run ────────────────────────────────────────────────────────────


def test_dry_run_reports_but_changes_nothing(cfg, fake_state):
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    outcome = _sweep(cfg, dry_run=True)
    assert outcome.swept[0]["reason"] == "ttl"
    assert outcome.swept[0]["detached"] is False
    assert fake_state["detached"] == []
    assert len(leases_mod.load(cfg / "state.json")) == 1


# ── CLI surface ──────────────────────────────────────────────────────────


def test_json_envelope(cfg, fake_state):
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    code, out, _ = run(["--json", "sweep"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["ok"] is True and envelope["command"] == "sweep"
    assert envelope["data"]["swept"][0]["busid"] == "3-3"
    assert envelope["data"]["dry_run"] is False


def test_human_output(cfg, fake_state):
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    code, out, _ = run(["sweep"])
    assert code == 0
    assert "swept 1 lease(s)" in out
    assert "3-3  lab-vm-01  ttl expired (detached)" in out


def test_human_output_when_there_is_nothing_to_do(cfg, fake_state):
    code, out, _ = run(["sweep"])
    assert code == 0
    assert out.strip() == "nothing to sweep"


def test_dry_run_flag_reaches_the_handler(cfg, fake_state):
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    code, out, _ = run(["sweep", "--dry-run"])
    assert code == 0
    assert "would sweep 1 lease(s)" in out
    assert fake_state["detached"] == []


def test_dry_run_is_genuinely_read_only(cfg, fake_state):
    """PHASE.md acceptance item 8."""
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    before = (cfg / "state.json").read_text()
    run(["sweep", "--dry-run"])
    after = (cfg / "state.json").read_text()
    assert before == after
    assert fake_state["detached"] == []


def test_handle_uses_a_real_delayed_recheck_by_default(cfg, fake_state, monkeypatch):
    """The default path must actually re-read rather than trusting one
    observation -- with the sleep stubbed so the suite stays fast."""
    slept = []
    monkeypatch.setattr(sweep_cmd.time, "sleep", lambda s: slept.append(s))
    _write_lease(cfg)
    fake_state["devices"] = [CP2102_SHARED]
    sweep_cmd.handle(argparse.Namespace(dry_run=False), _info(cfg))
    assert slept == [sweep_cmd.RECHECK_DELAY]


def test_sweep_never_prompts_even_under_json(cfg, fake_state):
    """PHASE.md task 5: sweep never prompts. There is nothing here that
    could -- expiry is unelevated -- but pin the exit code stays 0 with no
    interactive path taken under --json, the same contract every other
    mutating command holds."""
    _write_lease(cfg, expires_at="2020-01-01T00:00:00Z")
    code, out, err = run(["--json", "sweep"])
    assert code == 0
    assert err == ""


# ── a ttl lease across a host reboot (PHASE.md task 7) ────────────────────


def test_a_ttl_lease_survives_a_host_reboot_un_attached(cfg, fake_state):
    """A reboot severs every USB/IP link at once, so the device is not
    attached, and dropping the lease as "gone" would make `--ttl 2h` behave
    exactly like an attachment that really ended -- the one thing PHASE.md
    task 7 says must not happen. The boot id says the attachment ended at
    the restart, so the lease is kept and goes on ticking down to its own
    expiry, reported distinctly rather than folded into "swept"."""
    _write_lease(cfg, boot_id="the-boot-before-this-one")
    fake_state["devices"] = [CP2102_SHARED]  # enrolled, not attached: post-reboot

    outcome = _sweep(cfg)

    assert outcome.swept == []
    assert [e["busid"] for e in outcome.carried] == ["3-3"]
    assert outcome.carried[0]["note"]
    assert len(leases_mod.load(cfg / "state.json")) == 1
    assert fake_state["detached"] == []


def test_a_carried_ttl_lease_is_not_re_attached(cfg, fake_state):
    """The design decision this build has to make explicitly: a surviving
    lease persists *un-attached* until it expires. There is no daemon here
    that could re-attach it, and none is added to make this case tidier."""
    _write_lease(cfg, boot_id="the-boot-before-this-one")
    fake_state["devices"] = [CP2102_SHARED]
    _sweep(cfg)
    assert fake_state["devices"] == [CP2102_SHARED]  # nothing attached anything


def test_a_ttl_lease_whose_device_went_away_in_this_boot_is_still_dropped(cfg, fake_state):
    """The narrowness of the exception: same boot id, so the device really
    is gone."""
    _write_lease(cfg, boot_id=BOOT_ID)
    fake_state["devices"] = [CP2102_SHARED]
    outcome = _sweep(cfg)
    assert [e["reason"] for e in outcome.swept] == ["gone"]
    assert outcome.carried == []


def test_a_permanent_lease_is_not_carried_across_a_reboot(cfg, fake_state):
    """`permanent` has no expiry to bound a kept record, so it keeps the
    plain "gone" behaviour rather than accumulating forever."""
    _write_lease(cfg, mode=leases_mod.MODE_PERMANENT, expires_at=None, boot_id="an-older-boot")
    fake_state["devices"] = [CP2102_SHARED]
    outcome = _sweep(cfg)
    assert [e["reason"] for e in outcome.swept] == ["gone"]
    assert outcome.carried == []


def test_a_ttl_lease_with_no_boot_id_is_not_carried(cfg, fake_state):
    """Nothing to compare, so nothing is assumed -- a lease written while
    `powershell.exe` was down keeps the old behaviour rather than being kept
    on a guess."""
    _write_lease(cfg, boot_id=None)
    fake_state["devices"] = [CP2102_SHARED]
    outcome = _sweep(cfg)
    assert [e["reason"] for e in outcome.swept] == ["gone"]


def test_an_expired_lease_is_detached_at_the_busid_the_device_is_in_now(cfg, fake_state):
    """docs/MEASURED.md "Bus addressing" applied to sweep's own detach. The
    lease records where the device was when it was written; after a reboot
    renumbers the bus that address may belong to something else entirely,
    and detaching it would pull a device this lease was never about."""
    _write_lease(cfg, busid="10-2", expires_at="2020-01-01T00:00:00Z")
    outcome = _sweep(cfg)  # the device is live at 3-3, matched by canonical id
    assert outcome.swept[0]["detached"] is True
    assert fake_state["detached"] == ["3-3"]

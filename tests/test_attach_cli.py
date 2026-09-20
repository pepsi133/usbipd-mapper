"""End-to-end ``attach`` tests (PHASE.md task 2-3, acceptance).

``host.elevate.run_elevated`` and ``host.ssh.run_in_guest`` are the
boundaries mocked here — actually shelling out to ``powershell.exe``/UAC or
``ssh`` is impossible in CI. ``vm.is_reachable`` is mocked too: it is a real
TCP probe in production and this suite never opens a socket.

No ``--yes`` here — non-negotiable 2 removes the override entirely.
``--ttl`` (PHASE.md phase 5 task 4) is exercised further down; there is no
``--until-reboot`` in this build (see ``common/leases.py``'s module
docstring for why).
"""

import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli, errors
from usbipd_mapper.host import elevate, ssh, usbipd, vm as vm_mod

GUID = "11111111-2222-3333-4444-555555555555"

DEVICE_A = {  # 3-3, CP2102, starts NotShared
    "BusId": "3-3",
    "ClientIPAddress": None,
    "Description": "CP2102 USB to UART Bridge Controller",
    "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
    "PersistedGuid": None,
}
DEVICE_ASIX = {  # builtin protected (LOCAL.md / common/protect.py BUILTIN)
    "BusId": "1-23",
    "ClientIPAddress": None,
    "Description": "ASIX USB to Gigabit Ethernet Family Adapter",
    "InstanceId": r"USB\VID_0B95&PID_1790\5&3B5FD5D2&0&9",
    "PersistedGuid": None,
}
POLICY_TEXT = "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n"

CONFIG_TEXT = """
[[vm]]
name = "lab-vm-01"
ssh = "user@192.0.2.11"
ssh_key = "/nonexistent/key"
host_ip = "192.0.2.10"

[[rule]]
name = "cp2102-rule"
match = { vid_pid = "10c4:ea60" }
vm = "lab-vm-01"
"""


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def isolated_config_dir(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.toml").write_text(CONFIG_TEXT)
    return cfg


@pytest.fixture
def fake_usbipd(monkeypatch):
    # Copies, not the module-level dicts themselves: fake_ssh/fake_elevate
    # mutate a device's ClientIPAddress/PersistedGuid in place, and the
    # module-level DEVICE_A/DEVICE_ASIX must stay pristine across tests.
    state = {"devices": [dict(DEVICE_A), dict(DEVICE_ASIX)], "policy": POLICY_TEXT}
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: state["devices"])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: state["policy"])
    monkeypatch.setattr(usbipd, "list_text", lambda exe: state.get("list", ""))
    # Every successful attach records a lease with a boot id (attach.py ->
    # host/bootid.py), which is a real `powershell.exe` launch against
    # whatever host this suite runs on -- unmocked, tests/conftest.py's
    # hardware guard now catches it (phase 6.1 task 1 found this live: this
    # fixture used to let it through for real on a WSL box with Windows
    # interop). Mocked here, once, for every test that uses this fixture.
    from usbipd_mapper.host import bootid

    monkeypatch.setattr(bootid, "current_boot_id", lambda refresh=False: "BOOT-1")
    return state


@pytest.fixture
def fake_elevate(monkeypatch, fake_usbipd):
    """Same fake as tests/test_enroll_release_cli.py: stands in for a
    UAC-accepted ``run_elevated`` that actually ran ``policy add`` against
    ``fake_usbipd``. Records every batch so a test can assert UAC count."""
    calls: list[list[elevate.ElevatedCommand]] = []

    def fake_run_elevated(info, exe, commands):
        calls.append(commands)
        for command in commands:
            args = command.args
            if args[:2] == ["policy", "add"]:
                busid = args[args.index("--busid") + 1]
                fake_usbipd["policy"] += f"{GUID}  Allow  AutoBind  {busid}  -\n"
            elif args[:2] == ["policy", "remove"]:
                guid = args[args.index("--guid") + 1]
                fake_usbipd["policy"] = "\n".join(
                    line for line in fake_usbipd["policy"].splitlines() if guid not in line
                ) + "\n"
            elif args[0] == "unbind":
                busid = args[args.index("--busid") + 1]
                for dev in fake_usbipd["devices"]:
                    if dev.get("BusId") == busid:
                        dev["PersistedGuid"] = None
            elif args[0] == "bind" and "--force" in args:
                busid = args[args.index("--busid") + 1]
                for dev in fake_usbipd["devices"]:
                    if dev.get("BusId") == busid:
                        dev["PersistedGuid"] = dev.get("PersistedGuid") or GUID
                fake_usbipd["list"] = fake_usbipd.get("list", "") + f"{busid}    0000:0000  device   Shared (forced)\n"
        return {c.name: 0 for c in commands}

    monkeypatch.setattr(elevate, "run_elevated", fake_run_elevated)
    return calls


@pytest.fixture
def fake_reachable(monkeypatch):
    monkeypatch.setattr(vm_mod, "is_reachable", lambda vm, timeout=3.0: True)


@pytest.fixture
def fake_ssh(monkeypatch, fake_usbipd):
    """Stands in for the SSH hop. On a "successful" raw `usbip attach`,
    mutates the matching device's ClientIPAddress so the host-side
    verification poll (attach.py's own authoritative check) sees it land --
    exactly the behaviour a real guest attach would produce on the host."""
    outcome = {"rc": 0, "out": "", "err": ""}
    calls: list[dict] = []

    def fake_run_in_guest(info, vm, argv, input_text=None, timeout=None):
        calls.append({"vm": vm.name, "argv": argv})
        if outcome["rc"] == 0 and argv[:3] == ["sudo", "usbip", "attach"]:
            busid = argv[-1]
            for dev in fake_usbipd["devices"]:
                if dev.get("BusId") == busid:
                    dev["ClientIPAddress"] = vm.host
        return outcome["rc"], outcome["out"], outcome["err"]

    monkeypatch.setattr(ssh, "run_in_guest", fake_run_in_guest)
    return calls, outcome


# --------------------------------------------------------------------- guards


def test_attach_protected_device_exits_5_no_uac_no_ssh(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    """acceptance item: protected-device refusal, demonstrated live via CLI."""
    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "1-23", "--vm", "lab-vm-01"])
    assert code == 5
    assert json.loads(out)["error"]["code"] == "protected"
    assert fake_elevate == []
    assert calls == []


def test_attach_no_vm_and_no_matching_rule_is_usage_error(isolated_config_dir, fake_usbipd, fake_elevate, fake_ssh):
    """A device that is neither protected nor matched by any [[rule]], with
    no --vm given, is a usage error -- not a security refusal."""
    calls, _ = fake_ssh
    other = {
        "BusId": "5-1",
        "ClientIPAddress": None,
        "Description": "Other widget",
        "InstanceId": r"USB\VID_1234&PID_5678\SERIALX",
        "PersistedGuid": None,
    }
    fake_usbipd["devices"] = [other]
    code, out, _ = run(["--json", "attach", "5-1"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"
    assert fake_elevate == []
    assert calls == []


def test_attach_no_yes_flag_exists(isolated_config_dir, fake_usbipd, fake_elevate, fake_ssh):
    """non-negotiable 2: there is no override flag in v1, full stop."""
    code, out, err = run(["--json", "attach", "3-3", "--vm", "lab-vm-01", "--yes"])
    assert code == 2
    assert "unrecognized" in err or json.loads(out)["error"]["code"] == "usage_error"


def test_attach_unreachable_vm_enrolls_nothing_no_uac(isolated_config_dir, fake_usbipd, fake_elevate, monkeypatch, fake_ssh):
    monkeypatch.setattr(vm_mod, "is_reachable", lambda vm, timeout=3.0: False)
    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert json.loads(out)["error"]["code"] == "ssh_failed"
    assert fake_elevate == []  # not enrolled -- exposure never widened for an unreachable guest
    assert calls == []


# ------------------------------------------------------------- identity refusal


def _allow_3_3_for(fake_usbipd, isolated_config_dir, owner_id):
    from usbipd_mapper.common import store as store_mod

    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    path = isolated_config_dir / store_mod.STATE_FILENAME
    state = store_mod.load(path)
    state.records[owner_id] = store_mod.HistoryRecord(
        id=owner_id,
        first_seen="2026-08-30T10:00:00Z",
        last_seen="2026-08-30T10:00:00Z",
        descriptions=["a different device"],
        policy_guid=GUID,
    )
    store_mod.save(path, state)


def test_attach_mismatch_refuses_no_uac_nothing_reaches_guest(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    """acceptance item 4: the identity check fires through a real `attach`,
    not just in unit tests -- mismatch refuses with no UAC and no SSH call."""
    calls, _ = fake_ssh
    _allow_3_3_for(fake_usbipd, isolated_config_dir, "1915:521f/STRANGERSERIAL")

    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 5
    envelope = json.loads(out)
    assert envelope["error"]["code"] == "enrollment_identity"
    assert envelope["error"]["detail"]["status"] == "mismatch"
    assert fake_elevate == []
    assert calls == []


def test_attach_unrecorded_policy_refuses(isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh):
    calls, _ = fake_ssh
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"  # no state.json record claims it

    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 5
    envelope = json.loads(out)
    assert envelope["error"]["code"] == "enrollment_identity"
    assert envelope["error"]["detail"]["status"] == "unrecorded"
    assert fake_elevate == []
    assert calls == []


def test_attach_hardware_id_policy_warns_but_proceeds(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    from usbipd_mapper.common import store as store_mod

    hw_guid = "bbbbbbbb-1111-2222-3333-444444444444"
    fake_usbipd["policy"] = POLICY_TEXT + f"{hw_guid}  Allow  AutoBind        10c4:ea60\n"
    path = isolated_config_dir / store_mod.STATE_FILENAME
    state = store_mod.load(path)
    state.records["10c4:ea60/0001"] = store_mod.HistoryRecord(
        id="10c4:ea60/0001",
        first_seen="2026-08-30T10:00:00Z",
        last_seen="2026-08-30T10:00:00Z",
        descriptions=["CP2102 USB to UART Bridge Controller"],
        policy_guid=hw_guid,
    )
    store_mod.save(path, state)

    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 0
    envelope = json.loads(out)
    assert any("covers every 10c4:ea60" in w for w in envelope["warnings"])
    assert fake_elevate == []  # already Allowed, no re-enroll
    assert len(calls) == 1


# --------------------------------------------------------------------- success


def test_attach_full_flow_enrolls_then_attaches_via_rule(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    """acceptance item 6: enroll (one UAC) then attach, resolving the VM from
    the matching [[rule]] rather than an explicit --vm."""
    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["busid"] == "3-3"
    assert envelope["data"]["vm"] == "lab-vm-01"
    assert envelope["data"]["client_ip"] == "192.0.2.11"
    assert len(fake_elevate) == 1  # one UAC prompt, for the enroll
    assert len(calls) == 1
    assert calls[0]["argv"] == ["sudo", "usbip", "attach", "-r", "192.0.2.10", "-b", "3-3"]


def test_attach_explicit_vm_overrides_rule(isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh):
    (isolated_config_dir / "config.toml").write_text(
        CONFIG_TEXT
        + '\n[[vm]]\nname = "lab-vm-02"\nssh = "user@192.0.2.12"\nssh_key = "/nonexistent/key"\nhost_ip = "192.0.2.10"\n'
    )
    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-02"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["vm"] == "lab-vm-02"
    assert calls[0]["vm"] == "lab-vm-02"


def test_attach_already_allowed_skips_enroll(isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh):
    from usbipd_mapper.common import store as store_mod

    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    path = isolated_config_dir / store_mod.STATE_FILENAME
    state = store_mod.load(path)
    state.records["10c4:ea60/0001"] = store_mod.HistoryRecord(
        id="10c4:ea60/0001", first_seen="2026-08-30T10:00:00Z", last_seen="2026-08-30T10:00:00Z", policy_guid=GUID
    )
    store_mod.save(path, state)

    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 0
    assert fake_elevate == []
    assert len(calls) == 1


def test_attach_with_no_ttl_records_a_permanent_lease(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    """PHASE.md task 4: every attach records a lease, so `status` (task 6)
    has something to show even when nothing expires it."""
    from usbipd_mapper.common import leases as leases_mod

    code, out, _ = run(["--json", "attach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["lease"] == {"mode": "permanent", "expires_at": None}

    (lease,) = leases_mod.load(isolated_config_dir / "state.json")
    assert lease.id == "10c4:ea60/0001"
    assert lease.mode == leases_mod.MODE_PERMANENT
    assert lease.expires_at is None
    assert lease.vm == "lab-vm-01"


def test_attach_with_ttl_records_an_expiring_lease(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh, monkeypatch
):
    from usbipd_mapper.common import leases as leases_mod
    from usbipd_mapper.host import bootid

    monkeypatch.setattr(bootid, "current_boot_id", lambda: "BOOT-1")

    code, out, _ = run(["--json", "attach", "3-3", "--ttl", "2h"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["lease"]["mode"] == "ttl"
    assert envelope["data"]["lease"]["expires_at"]

    (lease,) = leases_mod.load(isolated_config_dir / "state.json")
    assert lease.mode == leases_mod.MODE_TTL
    assert lease.expires_at is not None
    assert lease.boot_id == "BOOT-1"


def test_attach_rejects_a_malformed_ttl_before_anything_else(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    """A bad --ttl is validated at the top of `handle`, before any live
    action -- not after enrollment/SSH have already happened."""
    calls, _ = fake_ssh
    code, out, _ = run(["--json", "attach", "3-3", "--ttl", "soon"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"
    assert fake_elevate == []  # no UAC -- nothing was enrolled
    assert calls == []  # no SSH hop either

    from usbipd_mapper.common import leases as leases_mod

    assert leases_mod.load(isolated_config_dir / "state.json") == []


def test_attach_ssh_level_failure_exits_1(isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh):
    calls, outcome = fake_ssh
    outcome["rc"] = 255
    outcome["err"] = "Permission denied (publickey)."
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert json.loads(out)["error"]["code"] == "ssh_failed"


def test_attach_guest_side_nonzero_exits_1(isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh):
    calls, outcome = fake_ssh
    outcome["rc"] = 1
    outcome["err"] = "usbip: error: could not attach"
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert "could not attach" in json.loads(out)["error"]["message"]


def test_attach_host_never_confirms_attached_exits_1(isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, monkeypatch):
    """The guest's `usbip attach` exits 0, but the host's own `usbipd state`
    never shows Attached -- the host view is authoritative, not the SSH exit
    code (docs/MEASURED.md "Guest side": `usbip port` under/over-reports)."""

    def fake_run_in_guest(info, vm, argv, input_text=None, timeout=None):
        return 0, "", ""  # exits 0 but never mutates ClientIPAddress

    monkeypatch.setattr(ssh, "run_in_guest", fake_run_in_guest)
    from usbipd_mapper.commands import attach as attach_cmd

    monkeypatch.setattr(attach_cmd, "_VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(attach_cmd, "_VERIFY_INTERVAL", 0.01)

    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert "does not show Attached" in json.loads(out)["error"]["message"]


# ── closure D4: the verify poll ────────────────────────────────────────────


@pytest.fixture
def fake_clock(monkeypatch):
    """A fake monotonic clock that only advances through ``time.sleep``, so
    the 30 s poll budget costs the suite nothing."""
    import time

    clock = {"now": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(time, "sleep", lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
    return clock


@pytest.fixture
def ssh_lands_on_third_poll(monkeypatch, fake_usbipd):
    """The guest's `usbip attach` exits 0 with nothing landed yet; the host
    then shows Attached on the third `usbipd state` read after the SSH hop
    -- the shape of a real attach that takes a few seconds to settle."""
    polls = {"after_ssh": 0, "ssh_done": False}
    real_state = usbipd.state

    def counting_state(exe):
        if polls["ssh_done"]:
            polls["after_ssh"] += 1
            if polls["after_ssh"] == 3:
                for dev in fake_usbipd["devices"]:
                    if dev.get("BusId") == "3-3":
                        dev["ClientIPAddress"] = "192.0.2.11"
        return real_state(exe)

    def fake_run_in_guest(info, vm, argv, input_text=None, timeout=None):
        polls["ssh_done"] = True
        return 0, "", ""

    monkeypatch.setattr(usbipd, "state", counting_state)
    monkeypatch.setattr(ssh, "run_in_guest", fake_run_in_guest)
    return polls


def test_attach_poll_budget_is_thirty_seconds_at_one_second():
    from usbipd_mapper.commands import attach as attach_cmd

    assert attach_cmd._VERIFY_TIMEOUT == 30.0
    assert attach_cmd._VERIFY_INTERVAL == 1.0


def test_attach_reports_wait_seconds_and_prints_progress_in_human_mode(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_clock, ssh_lands_on_third_poll
):
    code, out, err = run(["attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 0, err
    # Three polls saw the flip; the settled-state refresh after it reads once more.
    assert ssh_lands_on_third_poll["after_ssh"] >= 3
    assert "attached to lab-vm-01" in out
    # One stderr line per poll that did not yet see Attached.
    assert "waiting for 3-3 to reach Attached, 0 s" in err
    assert "waiting for 3-3 to reach Attached, 1 s" in err
    assert err.count("waiting for 3-3 to reach Attached") == 2


def test_attach_json_carries_wait_seconds_and_prints_nothing_extra(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_clock, ssh_lands_on_third_poll
):
    code, out, err = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 0, err
    envelope = json.loads(out)
    assert envelope["data"]["attach_wait_seconds"] == 2
    assert out.count("\n") == 1  # one JSON line, nothing else on stdout
    assert "waiting for" not in err


def test_attach_timeout_names_the_last_state_and_waited_seconds(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_clock, monkeypatch
):
    def fake_run_in_guest(info, vm, argv, input_text=None, timeout=None):
        return 0, "", ""  # exits 0 but never lands

    monkeypatch.setattr(ssh, "run_in_guest", fake_run_in_guest)
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    error = json.loads(out)["error"]
    assert "does not show Attached" in error["message"]
    assert "last observed state: Allowed" in error["message"]
    assert error["detail"]["waited_seconds"] == 30
    assert error["detail"]["state"] == "Allowed"


# ── closure D5: a failed attach against plain Shared suggests --force ──────

FORCE_HINT = "the device is Shared but not forced. A Windows driver still owns it. Re-enroll with --force."


def _shared_not_forced(fake_usbipd):
    fake_usbipd["devices"][0]["PersistedGuid"] = GUID
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    fake_usbipd["list"] = "3-3    10c4:ea60  CP2102 USB to UART Bridge Controller   Shared\n"


def _record_enrollment(isolated_config_dir):
    from usbipd_mapper.common import store as store_mod

    path = isolated_config_dir / store_mod.STATE_FILENAME
    state = store_mod.load(path)
    state.records["10c4:ea60/0001"] = store_mod.HistoryRecord(
        id="10c4:ea60/0001", first_seen="2026-08-30T10:00:00Z", last_seen="2026-08-30T10:00:00Z", policy_guid=GUID
    )
    store_mod.save(path, state)


def test_attach_guest_failure_against_plain_shared_suggests_force(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_ssh
):
    _shared_not_forced(fake_usbipd)
    _record_enrollment(isolated_config_dir)
    _, outcome = fake_ssh
    outcome.update(rc=1, err="usbip: error: Attach Request for 3-3 failed - Device busy (exported)")
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert FORCE_HINT in json.loads(out)["error"]["message"]


def test_attach_timeout_against_plain_shared_suggests_force(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_clock, monkeypatch
):
    _shared_not_forced(fake_usbipd)
    _record_enrollment(isolated_config_dir)
    monkeypatch.setattr(ssh, "run_in_guest", lambda info, vm, argv, input_text=None, timeout=None: (0, "", ""))
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert FORCE_HINT in json.loads(out)["error"]["message"]


def test_attach_timeout_against_forced_shared_gives_no_force_hint(
    isolated_config_dir, fake_usbipd, fake_elevate, fake_reachable, fake_clock, monkeypatch
):
    _shared_not_forced(fake_usbipd)
    fake_usbipd["list"] = "3-3    10c4:ea60  CP2102 USB to UART Bridge Controller   Shared (forced)\n"
    _record_enrollment(isolated_config_dir)
    monkeypatch.setattr(ssh, "run_in_guest", lambda info, vm, argv, input_text=None, timeout=None: (0, "", ""))
    code, out, _ = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    assert code == 1
    assert FORCE_HINT not in json.loads(out)["error"]["message"]

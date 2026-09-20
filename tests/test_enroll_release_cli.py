"""End-to-end ``enroll``/``release`` tests (PHASE.md tasks 4-5, acceptance).

``host.elevate.run_elevated`` is the boundary mocked here — actually shelling
out to ``powershell.exe``/UAC is impossible in CI. ``tests/test_elevate.py``
covers that module's own subprocess/log-parsing logic (including the
``&&``-in-ArgumentList trap) directly; here the fake stands in for "the
elevated commands ran and usbipd did what it says on the tin", so these tests
exercise enroll/release's own orchestration: protected checks, no-op
detection, and GUID bookkeeping.

No ``--vm``/``--ttl``/``--until-reboot``/``--all`` here — the rule engine,
leases, and bulk release are all out of scope for this phase (PHASE.md
"Explicitly NOT in this phase"; non-negotiable 7 for ``--all`` specifically).
"""

import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli, errors
from usbipd_mapper.host import elevate, usbipd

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
    # module-level DEVICE_A/DEVICE_ASIX must stay pristine across tests.
    state = {"devices": [dict(DEVICE_A), dict(DEVICE_ASIX)], "policy": POLICY_TEXT}
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: state["devices"])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: state["policy"])
    monkeypatch.setattr(usbipd, "list_text", lambda exe: state.get("list", ""))

    def fake_detach(exe, busid):
        for dev in state["devices"]:
            if dev.get("BusId") == busid:
                dev["ClientIPAddress"] = None

    monkeypatch.setattr(usbipd, "detach", fake_detach)
    return state


@pytest.fixture
def fake_elevate(monkeypatch, fake_usbipd):
    """Stand in for a UAC-accepted ``run_elevated`` that actually ran
    ``policy add``/``policy remove``/``unbind`` against ``fake_usbipd``'s
    device list and policy text. Records every batch it was called with, so
    tests can assert how many UAC prompts a command produced."""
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


# --------------------------------------------------------------------- enroll


def test_enroll_adds_policy_and_records_guid(fake_usbipd, fake_elevate, isolated_config_dir):
    """acceptance item 6: enroll 3-3 -> one UAC prompt, Allowed, GUID recorded."""
    code, out, _ = run(["--json", "enroll", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["state"] == "Allowed"
    assert envelope["data"]["policy_guid"] == GUID
    assert len(fake_elevate) == 1  # one UAC prompt

    from usbipd_mapper.common import store

    state = store.load(isolated_config_dir / store.STATE_FILENAME)
    rec = next(r for r in state.records.values() if r.busids_seen and r.busids_seen[-1] == "3-3")
    assert rec.policy_guid == GUID


def test_enroll_protected_device_exits_5_no_uac(fake_usbipd, fake_elevate):
    """acceptance item 3: enroll 1-23 -> exit 5, REFUSED, no UAC prompt at all."""
    code, out, _ = run(["--json", "enroll", "1-23"])
    assert code == 5
    assert json.loads(out)["error"]["code"] == "protected"
    assert fake_elevate == []


def test_enroll_already_allowed_is_a_noop(fake_usbipd, fake_elevate):
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    code, out, _ = run(["--json", "enroll", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["warnings"]
    assert fake_elevate == []


def test_enroll_selector_not_found_exits_4_no_uac(fake_usbipd, fake_elevate):
    code, out, _ = run(["--json", "enroll", "9-9"])
    assert code == 4
    assert fake_elevate == []


def test_enroll_no_vm_flag_exists():
    """PHASE.md "Explicitly NOT in this phase": the rule engine and leases
    are out of scope, so `enroll` must not accept `--vm`/`--ttl`/
    `--until-reboot` -- those write [[rule]] entries this phase doesn't
    implement."""
    code, out, err = run(["--json", "enroll", "3-3", "--vm", "somewhere"])
    assert code == 2
    assert "unrecognized" in err or json.loads(out)["error"]["code"] == "usage_error"


# ------------------------------------------------------------------ 2-arg denylist


def test_enroll_noop_records_guid_from_existing_policy(fake_usbipd, fake_elevate):
    """enroll on an already-Allowed device -> warns, no UAC, policy_guid
    populated from `policy list`."""
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    code, out, _ = run(["--json", "enroll", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["warnings"]
    assert envelope["data"]["policy_guid"] == GUID
    assert fake_elevate == []


def test_enroll_noop_without_policy_rule_warns(fake_usbipd, fake_elevate):
    """Bound by hand with `usbipd bind`, not `policy add` -- worth a warning
    since no AutoBind rule backs the share."""
    fake_usbipd["devices"] = [
        {
            "BusId": "3-5",
            "ClientIPAddress": None,
            "Description": "Other widget",
            "InstanceId": r"USB\VID_1234&PID_5678\SERIALX",
            "PersistedGuid": "pre-existing-guid",
        }
    ]
    code, out, _ = run(["--json", "enroll", "3-5"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["policy_guid"] is None
    assert any("without a policy rule" in w for w in envelope["warnings"])
    assert fake_elevate == []


# -------------------------------------------------------------------- release


def test_release_full_cycle_from_attached(fake_usbipd, fake_elevate):
    """acceptance item 8: release 3-3 -> one UAC prompt, back to NotShared."""
    fake_usbipd["devices"] = [
        dict(DEVICE_A, ClientIPAddress="192.0.2.10", PersistedGuid=GUID),
        DEVICE_ASIX,
    ]
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"

    code, out, _ = run(["--json", "release", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["released"] == [{"id": envelope["data"]["released"][0]["id"], "busid": "3-3"}]
    assert envelope["warnings"] == []
    assert len(fake_elevate) == 1  # one UAC prompt

    code, out, _ = run(["--json", "list"])
    row = next(d for d in json.loads(out)["data"]["devices"] if d["busid"] == "3-3")
    assert row["state"] == "NotShared"


def test_release_noop_when_already_notshared(fake_usbipd, fake_elevate):
    code, out, _ = run(["--json", "release", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["released"] == []
    assert envelope["warnings"]
    assert fake_elevate == []


def test_release_uac_declined_exits_3(fake_usbipd, monkeypatch):
    fake_usbipd["devices"] = [dict(DEVICE_A, ClientIPAddress="192.0.2.10", PersistedGuid=GUID)]

    def declining(info, exe, commands):
        raise errors.UacDeclinedError("the UAC elevation prompt was declined")

    monkeypatch.setattr(elevate, "run_elevated", declining)

    code, out, _ = run(["--json", "release", "3-3"])
    assert code == 3
    assert json.loads(out)["error"]["code"] == "uac_declined"


def test_release_missing_selector_is_usage_error(fake_usbipd, fake_elevate):
    code, out, _ = run(["--json", "release"])
    assert code == 2
    assert fake_elevate == []


def test_release_has_no_all_flag(fake_usbipd, fake_elevate):
    """non-negotiable 7 / PHASE.md task 5: there is no --all in this build
    and there must never be one."""
    code, out, err = run(["--json", "release", "--all"])
    assert code == 2
    assert fake_elevate == []


def test_release_unbind_nonzero_rc_named_in_error(fake_usbipd, monkeypatch):
    fake_usbipd["devices"] = [dict(DEVICE_A, ClientIPAddress="192.0.2.10", PersistedGuid=GUID)]

    def fake_run_elevated(info, exe, commands):
        return {c.name: (3 if c.name.startswith("unbind_") else 0) for c in commands}

    monkeypatch.setattr(elevate, "run_elevated", fake_run_elevated)

    code, out, _ = run(["--json", "release", "3-3"])
    assert code == 1
    envelope = json.loads(out)
    assert "unbind" in envelope["error"]["message"]
    assert "3" in envelope["error"]["message"]
    assert envelope["error"]["detail"]["rc"] == 3


# ── adopting an existing rule ─────────────────────────────────────────────

STRANGER_ID = "1915:521f/0A1B2C3D4E5F"
ADOPT_POLICY = (
    "Policy rules:\n"
    "GUID                                  EFFECT  OPERATION  BUSID  VID:PID  \n"
    f"{GUID}  Allow   AutoBind   3-3             \n"
)


def _claim(cfg: Path, owner_id: str) -> None:
    from usbipd_mapper.common import store as store_mod

    path = cfg / store_mod.STATE_FILENAME
    state = store_mod.load(path)
    state.records[owner_id] = store_mod.HistoryRecord(
        id=owner_id,
        first_seen="2026-08-30T10:00:00Z",
        last_seen="2026-08-30T10:00:00Z",
        descriptions=["nRF52 USB Serial Device"],
        policy_guid=GUID,
    )
    store_mod.save(path, state)


def test_enroll_adopting_a_stranger_rule_says_so_and_clears_the_old_claim(isolated_config_dir, fake_usbipd):
    """The reboot-renumbering case replayed through the remedy a refusal
    would recommend. The adopt branch must not write the GUID onto the new
    device silently, turning a detected mismatch into a match, nor leave the
    old record claiming it too."""
    from usbipd_mapper.common import store as store_mod

    fake_usbipd["policy"] = ADOPT_POLICY  # 3-3 is Allowed by the stranger's rule
    _claim(isolated_config_dir, STRANGER_ID)

    code, out, _ = run(["--json", "enroll", "3-3"])

    assert code == 0
    warnings = json.loads(out)["warnings"]
    assert any(STRANGER_ID in w and "10c4:ea60/0001" in w for w in warnings)

    state = store_mod.load(isolated_config_dir / store_mod.STATE_FILENAME)
    assert state.records[STRANGER_ID].policy_guid is None
    assert state.records["10c4:ea60/0001"].policy_guid == GUID


def test_enroll_on_its_own_rule_adopts_quietly(isolated_config_dir, fake_usbipd):
    """Re-running `enroll` against the device that already owns the rule is
    a no-op -- no displacement, no warning."""
    fake_usbipd["policy"] = ADOPT_POLICY
    _claim(isolated_config_dir, "10c4:ea60/0001")

    code, out, _ = run(["--json", "enroll", "3-3"])

    assert code == 0
    assert not any("was recorded for" in w for w in json.loads(out)["warnings"])


def test_release_drops_the_lease(fake_usbipd, fake_elevate, isolated_config_dir):
    """closure D3: a released device has no attachment left for a lease to
    describe. Before the fix `status` kept showing it as a lease with the
    anomaly `not attached`, forever."""
    from usbipd_mapper.common import leases as leases_mod

    fake_usbipd["devices"] = [
        dict(DEVICE_A, ClientIPAddress="192.0.2.10", PersistedGuid=GUID),
        DEVICE_ASIX,
    ]
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    state_path = isolated_config_dir / "state.json"
    other = leases_mod.Lease(id="0403:6001/OTHER", busid="6-4", vm="lab-vm-01", mode="permanent", attached_at="x")
    mine = leases_mod.Lease(id="10c4:ea60/0001", busid="3-3", vm="lab-vm-01", mode="permanent", attached_at="x")
    leases_mod.save(state_path, [other, mine])

    code, _, _ = run(["--json", "release", "3-3"])
    assert code == 0
    assert [lease.id for lease in leases_mod.load(state_path)] == [other.id]


# ── closure D5: enroll --force ─────────────────────────────────────────────


def test_enroll_force_runs_policy_add_and_forced_bind_behind_one_uac(fake_usbipd, fake_elevate):
    code, out, _ = run(["--json", "enroll", "3-3", "--force"])
    assert code == 0, out
    envelope = json.loads(out)
    assert envelope["data"]["state"] == "Shared"
    assert envelope["data"]["forced"] is True
    assert len(fake_elevate) == 1  # one UAC prompt
    assert [c.args for c in fake_elevate[0]] == [
        ["policy", "add", "--effect", "Allow", "--operation", "AutoBind", "--busid", "3-3"],
        ["bind", "--busid", "3-3", "--force"],
    ]


def test_enroll_without_force_runs_no_bind(fake_usbipd, fake_elevate):
    code, out, _ = run(["--json", "enroll", "3-3"])
    assert code == 0
    assert json.loads(out)["data"]["forced"] is False
    assert [c.args[0] for c in fake_elevate[0]] == ["policy"]


def test_enroll_force_on_an_already_allowed_device_runs_the_bind_alone(fake_usbipd, fake_elevate):
    """The attach hint says "re-enroll with --force" about a device that is
    already Shared, so the already-enrolled branch must honour the flag."""
    fake_usbipd["policy"] = POLICY_TEXT + f"{GUID}  Allow  AutoBind  3-3  -\n"
    code, out, _ = run(["--json", "enroll", "3-3", "--force"])
    assert code == 0, out
    envelope = json.loads(out)
    assert envelope["data"]["forced"] is True
    assert len(fake_elevate) == 1
    assert [c.args for c in fake_elevate[0]] == [["bind", "--busid", "3-3", "--force"]]


def test_enroll_force_that_does_not_land_is_an_error(fake_usbipd, monkeypatch):
    def fake_run_elevated(info, exe, commands):
        for command in commands:
            if command.args[:2] == ["policy", "add"]:
                fake_usbipd["policy"] += f"{GUID}  Allow  AutoBind  3-3  -\n"
        return {c.name: (3 if c.name.startswith("bind_") else 0) for c in commands}

    monkeypatch.setattr(elevate, "run_elevated", fake_run_elevated)
    code, out, _ = run(["--json", "enroll", "3-3", "--force"])
    assert code == 1
    error = json.loads(out)["error"]
    assert "forced bind returned 3" in error["message"]
    assert error["detail"]["rc"] == 3

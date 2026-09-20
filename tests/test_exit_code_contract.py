"""PHASE.md task 3 — the exit-code contract, and proof every code is real.

BUILD.md non-negotiable 4: "Every documented exit code must be reachable by
some real path. A documented code nothing returns is a lie in the README."
Two classes used to fail that test outright: ``NotImplementedYetError`` (7)
and ``InputNeededError`` (8) were declared in ``errors.py`` but never raised
anywhere in the codebase — dead codes documented as if they were live.
Removed in phase 6 (``errors.py``'s module docstring); this file is what
would have caught it, and is what stops it recurring.

Two things are checked, deliberately kept apart:

1. **The contract is closed and each ``code`` is distinct**
   (:func:`test_every_error_class_maps_to_the_documented_table`) — a static
   check against every :class:`errors.UsbipdMapperError` subclass, so an
   added/removed/renumbered class fails here before it can drift out of sync
   with the README's own copy of this table.
2. **Every documented code is actually reachable** — one test per ``code``,
   each driving a real subcommand through ``cli.main()`` with only the
   external I/O boundary (a subprocess call, a file's existence, a TCP
   probe) faked, never the ``errors.py`` raise site itself. Internal
   correctness of any one raise condition (duration parsing, sudoers
   parsing, ...) is that module's own test's job; this file only proves the
   wire from "the condition happened" to "the documented exit code came out
   of ``cli.main()``" is unbroken.

Where a scenario can be made real with zero mocking (this dev box has no
``usbipd.exe``... except it does, so that one *is* mocked; it genuinely has
no ``/usr/sbin/usbip`` or ``usbip`` on PATH, so :data:`usbip_not_found` and
:data:`ssh_failed` need no subprocess mock at all) the comment says so.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
from pathlib import Path

import pytest

from usbipd_mapper import cli, context, errors
from usbipd_mapper.common import store as store_mod
from usbipd_mapper.guest import usbip as guest_usbip
from usbipd_mapper.host import elevate, ssh, usbipd
from usbipd_mapper.host import vm as vm_mod

# ── the closed table ─────────────────────────────────────────────────────

# (class_name, exit_code, code) for every member of the contract, base class
# included — `attach.py` raises the bare `UsbipdMapperError` itself for two
# conditions of its own (see test_error_reachable_via_attachs_own_generic_failure
# below), so `code = "error"` is part of the documented table, not just an
# unexpected-crash safety net.
EXPECTED_CONTRACT = {
    "UsbipdMapperError": (1, "error"),
    "UsageError": (2, "usage_error"),
    "AccessDeniedError": (3, "access_denied"),
    "UacDeclinedError": (3, "uac_declined"),
    "SelectorNotFoundError": (4, "not_found"),
    "ProtectedDeviceError": (5, "protected"),
    "EnrollmentIdentityError": (5, "enrollment_identity"),
    "SelectorAmbiguousError": (6, "ambiguous"),
    "ConfigError": (9, "config_rejected"),
    "NoDurableMatchError": (10, "no_durable_match"),
    "StateError": (1, "state_error"),
    "UsbipdNotFoundError": (1, "usbipd_not_found"),
    "UsbipdCallError": (1, "usbipd_call_failed"),
    "UsbipNotFoundError": (1, "usbip_not_found"),
    "UsbipCallError": (1, "usbip_call_failed"),
    "NotAttachedError": (4, "not_attached"),
    "SshError": (1, "ssh_failed"),
}


def _all_subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _all_subclasses(sub)


def test_every_error_class_maps_to_the_documented_table():
    """Closed-world check: every class in ``errors.py`` is in the table
    above with the right (exit_code, code), and nothing in the table is
    missing from ``errors.py``. Catches a class added without updating the
    README's copy of this table, or a documented code nothing declares any
    more (the exact shape of the 7/8 bug this file exists to prevent)."""
    live = {errors.UsbipdMapperError.__name__: (errors.UsbipdMapperError.exit_code, errors.UsbipdMapperError.code)}
    for cls in _all_subclasses(errors.UsbipdMapperError):
        live[cls.__name__] = (cls.exit_code, cls.code)

    assert live == EXPECTED_CONTRACT

    codes = [code for _exit, code in EXPECTED_CONTRACT.values()]
    assert len(codes) == len(set(codes)), "two error classes documented under the same `code` string"


# ── CLI plumbing ─────────────────────────────────────────────────────────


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


@pytest.fixture(autouse=True)
def _never_really_elevate(monkeypatch):
    """Safety net, not a scenario fixture: a real ``elevate.run_elevated``
    shells out to ``powershell.exe -Verb RunAs`` against whatever host this
    suite happens to run on (this file was written, and once briefly run, on
    a real WSL box with a real Windows host reachable through interop — see
    ``docs/IMPLEMENTATION-NOTES.md``). Every test that legitimately needs an
    elevation outcome monkeypatches ``run_elevated`` itself, which overrides
    this default; nothing else in this file may reach it."""

    def _blocked(*_a, **_k):
        raise AssertionError(
            "elevate.run_elevated was called without being mocked by the test -- "
            "this must never shell out to the real host from this suite"
        )

    monkeypatch.setattr(elevate, "run_elevated", _blocked)


def _fake_usbipd(monkeypatch, devices_raw=(), policy_text="GUID  EFFECT  OPERATION  BUSID  VID:PID\n"):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: list(devices_raw))
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: policy_text)
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")


def _assert_exit(code, out, exit_code, error_code):
    assert code == exit_code, f"expected exit {exit_code}, got {code}: {out}"
    envelope = json.loads(out)
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == error_code


# ── exit 2: usage_error ──────────────────────────────────────────────────


def test_usage_error_reachable_via_unknown_subcommand(cfg):
    code, out, _err = run(["--json", "not-a-real-command"])
    _assert_exit(code, out, 2, "usage_error")


# ── exit 3: access_denied, uac_declined ─────────────────────────────────


@pytest.mark.allow_hardware
def test_access_denied_reachable_via_list_when_usbipd_refuses(cfg, monkeypatch):
    """The real ``_run``/``state`` parsing in ``host/usbipd.py`` -- only
    ``subprocess.run`` itself is faked, matching how it actually fails on a
    real host (docs/MEASURED.md "Privilege boundary"). ``allow_hardware``
    (tests/conftest.py, PHASE.md phase 6.1 task 1): this test's whole point
    is exercising the real ``_run``, with ``subprocess.run`` faked directly
    below -- no real process is ever spawned."""
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=a, returncode=1, stdout="", stderr=usbipd._ACCESS_DENIED_MESSAGE
        ),
    )
    code, out, _err = run(["--json", "list"])
    _assert_exit(code, out, 3, "access_denied")


def test_uac_declined_reachable_via_enroll(cfg, monkeypatch):
    """``elevate.run_elevated`` is the boundary mocked -- same convention as
    ``test_enroll_release_cli.py``/``test_attach_cli.py``: actually popping a
    UAC dialog is impossible in CI, and ``elevate.py``'s own declined-prompt
    logic is ``test_elevate.py``'s job. This proves the wire from there to
    ``cli.main``'s exit code."""
    dev = {
        "BusId": "5-2",
        "ClientIPAddress": None,
        "Description": "CP2102 USB to UART Bridge Controller",
        "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
        "PersistedGuid": None,
    }
    _fake_usbipd(monkeypatch, [dev])

    def declined(info, exe, commands):
        raise errors.UacDeclinedError("the UAC elevation prompt was declined", detail={})

    monkeypatch.setattr(elevate, "run_elevated", declined)
    code, out, _err = run(["--json", "enroll", "5-2"])
    _assert_exit(code, out, 3, "uac_declined")


# ── exit 4: not_found, not_attached ──────────────────────────────────────


def test_not_found_reachable_via_match_with_no_matching_device(cfg, monkeypatch):
    _fake_usbipd(monkeypatch, [])
    code, out, _err = run(["--json", "match", "9-9"])
    _assert_exit(code, out, 4, "not_found")


def test_not_attached_reachable_via_guest_detach_of_an_untracked_device(cfg, monkeypatch):
    monkeypatch.setattr(context, "detect_context", lambda: context.Context.GUEST)
    (cfg / "config.toml").write_text('host_ip = "192.0.2.10"\n')

    remote_dev = {"busid": "1-1", "description": "CP2102", "vid": "10c4", "pid": "ea60", "serial": "0001"}
    monkeypatch.setattr(guest_usbip, "find_usbip_binary", lambda: Path("/fake/usbip"))
    monkeypatch.setattr(guest_usbip, "list_remote", lambda exe, host_ip: [remote_dev])
    # No attached.json entry for this device at all -- nothing tracked to detach.
    monkeypatch.setattr(guest_usbip, "imported_local_busids", lambda: {})

    code, out, _err = run(["--json", "detach", "10c4:ea60/0001"])
    _assert_exit(code, out, 4, "not_attached")


# ── exit 5: protected, enrollment_identity ───────────────────────────────


def test_protected_reachable_via_enroll_on_a_builtin_denylisted_device(cfg, monkeypatch):
    asix = {  # LOCAL.md / common/protect.py BUILTIN — the host's own uplink NIC
        "BusId": "1-23",
        "ClientIPAddress": None,
        "Description": "ASIX USB to Gigabit Ethernet Family Adapter",
        "InstanceId": r"USB\VID_0B95&PID_1790\5&3B5FD5D2&0&9",
        "PersistedGuid": None,
    }
    _fake_usbipd(monkeypatch, [asix])
    code, out, _err = run(["--json", "enroll", "1-23"])
    _assert_exit(code, out, 5, "protected")


MISMATCH_GUID = "33333333-3333-3333-3333-333333333333"


def test_enrollment_identity_reachable_via_attach_on_a_stale_socket(cfg, monkeypatch):
    """A reboot renumbered the bus (docs/MEASURED.md "Bus addressing"): the
    policy at 10-1 was created for the nRF, and a Poly headset now occupies
    that socket. ``attach`` must refuse before any elevation or SSH is
    attempted -- ``vm.is_reachable`` is never mocked here because it must
    never be called."""
    headset = {
        "BusId": "10-1",
        "ClientIPAddress": None,
        "Description": "Poly headset",
        "InstanceId": r"USB\VID_047F&PID_0000\5&AAAAAAAA&0&1",
        "PersistedGuid": MISMATCH_GUID,
    }
    policy_text = f"GUID  EFFECT  OPERATION  BUSID  VID:PID\n{MISMATCH_GUID}  Allow  AutoBind  10-1\n"
    _fake_usbipd(monkeypatch, [headset], policy_text)
    (cfg / "config.toml").write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nssh_key = "/nonexistent/key"\n'
        'host_ip = "192.0.2.10"\n'
    )
    store_mod.save(
        cfg / store_mod.STATE_FILENAME,
        store_mod.StateDoc(
            records={
                "1915:5211/OLDSERIAL": store_mod.HistoryRecord(
                    id="1915:5211/OLDSERIAL",
                    first_seen="t0",
                    last_seen="t0",
                    policy_guid=MISMATCH_GUID,
                    descriptions=["The nRF this policy was created for"],
                ),
            }
        ),
    )

    def never_reached(vm):
        raise AssertionError("is_reachable must not be called -- identity is checked first")

    monkeypatch.setattr(vm_mod, "is_reachable", never_reached)

    code, out, _err = run(["--json", "attach", "10-1", "--vm", "lab-vm-01"])
    _assert_exit(code, out, 5, "enrollment_identity")


# ── exit 6: ambiguous ─────────────────────────────────────────────────────


def test_ambiguous_reachable_via_match_on_a_bare_vid_pid(cfg, monkeypatch):
    """Two connected FTDIs sharing ``vid_pid`` with no configured name and no
    ``/serial`` suffix in the selector -- the bare vid:pid level matches
    both (``common/selector.py``)."""
    ftdi_a = {
        "BusId": "2-1",
        "ClientIPAddress": None,
        "Description": "USB Serial Converter",
        "InstanceId": r"USB\VID_0403&PID_6001\SERIALA",
        "PersistedGuid": None,
    }
    ftdi_b = {
        "BusId": "2-2",
        "ClientIPAddress": None,
        "Description": "USB Serial Converter",
        "InstanceId": r"USB\VID_0403&PID_6001\SERIALB",
        "PersistedGuid": None,
    }
    _fake_usbipd(monkeypatch, [ftdi_a, ftdi_b])
    code, out, _err = run(["--json", "match", "0403:6001"])
    _assert_exit(code, out, 6, "ambiguous")


# ── exit 9: config_rejected ───────────────────────────────────────────────


def test_config_rejected_reachable_via_name_on_a_bad_config(cfg, monkeypatch):
    _fake_usbipd(monkeypatch, [])
    (cfg / "config.toml").write_text(
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60"}\nmode = "until_reboot"\n'
    )
    code, out, _err = run(["--json", "name", "3-3", "somename"])
    _assert_exit(code, out, 9, "config_rejected")


# ── exit 10: no_durable_match ─────────────────────────────────────────────


def test_no_durable_match_reachable_via_name_on_a_serialless_device(cfg, monkeypatch):
    no_serial = {
        "BusId": "6-2",
        "ClientIPAddress": None,
        "Description": "Some webcam with no serial",
        "InstanceId": r"USB\VID_0AAA&PID_0BBB",  # no trailing \<serial> segment at all
        "PersistedGuid": None,
    }
    _fake_usbipd(monkeypatch, [no_serial])
    code, out, _err = run(["--json", "name", "6-2", "webcam"])
    _assert_exit(code, out, 10, "no_durable_match")


# ── exit 1: state_error, usbipd_not_found, usbipd_call_failed,
#            usbip_not_found, usbip_call_failed, ssh_failed, error ────────


def test_state_error_reachable_via_history_on_a_handwritten_state_json(cfg, monkeypatch):
    _fake_usbipd(monkeypatch, [])
    (cfg / store_mod.STATE_FILENAME).write_text(
        json.dumps({"schema": 2, "devices": [{"id": "bad"}], "leases": []})
    )
    code, out, _err = run(["--json", "history"])
    _assert_exit(code, out, 1, "state_error")


@pytest.mark.allow_hardware
def test_usbipd_not_found_reachable_via_list_with_no_usbipd_anywhere(cfg, monkeypatch):
    """No mocking of ``find_usbipd_exe`` itself -- only the two things it
    would otherwise find: ``PATH`` and the hardcoded Windows install path,
    which genuinely doesn't exist on this box (a POSIX ``Path`` with
    backslashes is just a filename it never finds). ``allow_hardware``
    (tests/conftest.py, PHASE.md phase 6.1 task 1): the real
    ``find_usbipd_exe`` never reaches a subprocess -- it only does a
    filesystem/PATH check, which is the thing under test here."""
    monkeypatch.setattr(usbipd.shutil, "which", lambda name: None)
    code, out, _err = run(["--json", "list"])
    _assert_exit(code, out, 1, "usbipd_not_found")


@pytest.mark.allow_hardware  # real `_run`, `subprocess.run` faked directly below -- see conftest.py
def test_usbipd_call_failed_reachable_via_list_on_an_unparsed_failure(cfg, monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(args=a, returncode=1, stdout="", stderr="usbipd: internal error"),
    )
    code, out, _err = run(["--json", "list"])
    _assert_exit(code, out, 1, "usbipd_call_failed")


def test_usbip_not_found_reachable_via_guest_list(cfg, monkeypatch):
    """closure D8: ``find_usbip_binary`` is patched to raise, the way the
    sibling test below patches it to succeed. This test used to rely on
    the dev box having no ``usbip`` at all, and failed on a box that has
    one (the hardware backstop then caught the real spawn)."""
    monkeypatch.setattr(context, "detect_context", lambda: context.Context.GUEST)
    (cfg / "config.toml").write_text('host_ip = "192.0.2.10"\n')

    def missing():
        raise errors.UsbipNotFoundError("usbip not found at /usr/sbin/usbip or on PATH", detail={})

    monkeypatch.setattr(guest_usbip, "find_usbip_binary", missing)
    code, out, _err = run(["--json", "list"])
    _assert_exit(code, out, 1, "usbip_not_found")


def test_usbip_call_failed_reachable_via_guest_list(cfg, monkeypatch):
    monkeypatch.setattr(context, "detect_context", lambda: context.Context.GUEST)
    (cfg / "config.toml").write_text('host_ip = "192.0.2.10"\n')
    monkeypatch.setattr(guest_usbip, "find_usbip_binary", lambda: Path("/fake/usbip"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(args=a, returncode=1, stdout="", stderr="usbip: no such device"),
    )
    code, out, _err = run(["--json", "list"])
    _assert_exit(code, out, 1, "usbip_call_failed")


@pytest.mark.allow_hardware
def test_ssh_failed_reachable_via_sync_with_a_missing_key_file(cfg, monkeypatch):
    """``ssh.run_in_guest`` is never mocked -- ``ssh`` itself is on ``PATH``
    on this box, so the real ``resolve_key`` check runs and fails on the
    genuinely-missing key file, exactly as it would against a real host.
    ``allow_hardware`` (tests/conftest.py, PHASE.md phase 6.1 task 1): safe
    because ``resolve_key`` raises before ``run_in_guest`` ever builds a
    command line, let alone spawns ``ssh``."""
    _fake_usbipd(monkeypatch, [])
    (cfg / "config.toml").write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nssh_key = "/nonexistent/key"\n'
        'host_ip = "192.0.2.10"\n'
    )
    code, out, _err = run(["--json", "sync", "--vm", "lab-vm-01"])
    _assert_exit(code, out, 1, "ssh_failed")


CONSISTENT_GUID = "11111111-1111-1111-1111-111111111111"


def test_error_reachable_via_attachs_own_generic_failure(cfg, monkeypatch):
    """``attach.py`` raises the bare ``errors.UsbipdMapperError`` itself (not
    a subclass) when the guest's own ``usbip attach`` exits non-zero for a
    reason that isn't an SSH-level failure -- ``code = "error"`` is part of
    the documented contract, not just the top-level crash safety net.

    ``PersistedGuid`` is set and matched by a ``state.json`` record up front
    so the device is already ``Shared`` -- ``dev.state != NotShared`` means
    ``attach`` never takes its enroll-first branch, so ``elevate.run_elevated``
    is never called and no elevated command reaches the real host (see the
    module docstring: only I/O boundaries are ever faked here, and a real
    UAC-elevated ``usbipd`` call is never one of them)."""
    dev = {
        "BusId": "3-3",
        "ClientIPAddress": None,
        "Description": "CP2102 USB to UART Bridge Controller",
        "InstanceId": r"USB\VID_10C4&PID_EA60\0001",
        "PersistedGuid": CONSISTENT_GUID,
    }
    policy_text = f"GUID  EFFECT  OPERATION  BUSID  VID:PID\n{CONSISTENT_GUID}  Allow  AutoBind  3-3\n"
    _fake_usbipd(monkeypatch, [dev], policy_text)
    (cfg / "config.toml").write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nssh_key = "/nonexistent/key"\n'
        'host_ip = "192.0.2.10"\n'
    )
    store_mod.save(
        cfg / store_mod.STATE_FILENAME,
        store_mod.StateDoc(
            records={
                "10c4:ea60/0001": store_mod.HistoryRecord(
                    id="10c4:ea60/0001",
                    first_seen="t0",
                    last_seen="t0",
                    policy_guid=CONSISTENT_GUID,
                    descriptions=["CP2102 USB to UART Bridge Controller"],
                ),
            }
        ),
    )
    monkeypatch.setattr(vm_mod, "is_reachable", lambda vm: True)
    monkeypatch.setattr(ssh, "run_in_guest", lambda info, vm, argv, **kw: (1, "", "usbip: device busy"))
    code, out, _err = run(["--json", "attach", "3-3", "--vm", "lab-vm-01"])
    _assert_exit(code, out, 1, "error")

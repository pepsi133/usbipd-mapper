"""End-to-end guest-context CLI tests (PHASE.md task 3 acceptance) — the
whole ``list``/``attach``/``status``/``detach``/``doctor`` flow dispatched
through ``cli.main()`` with ``guest.usbip``/``guest.sysfs``'s actual
subprocess calls mocked out at the module boundary, the same way
``test_enroll_release_cli.py`` mocks ``host.elevate.run_elevated``.
"""

import contextlib
import io
import json

import pytest

from usbipd_mapper import cli, context
from usbipd_mapper.guest import sysfs, usbip

RAW_DEVICES = [
    {"busid": "3-3", "description": "CP2102 USB to UART Bridge Controller", "vid": "10c4", "pid": "ea60", "serial": "0001"},
    {
        "busid": "10-1",
        "description": "Nordic Semiconductor ASA CDC-ACM",
        "vid": "1915",
        "pid": "521f",
        "serial": "SERIALNRF01",
    },
]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(autouse=True)
def guest_context(tmp_path, monkeypatch):
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    # host_ip pre-sync fallback (guest.cache.resolve_host_ip) — the guest's
    # own stopgap for "usable before its first sync".
    (config_dir / "config.toml").write_text('host_ip = "192.0.2.10"\n')

    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(context, "detect_context", lambda: context.Context.GUEST)
    monkeypatch.setattr(usbip, "find_usbip_binary", lambda: __import__("pathlib").Path("/usr/sbin/usbip"))
    monkeypatch.setattr(usbip, "list_remote", lambda exe, host_ip: RAW_DEVICES)
    # attached.json reconciliation (guest.attached.reconcile) checks kernel
    # presence on every attach/detach/status — the fake kernel here always
    # has whatever this tool just attached, so it doesn't interfere with the
    # roundtrip below. test_guest_attached.py covers reconcile itself.
    monkeypatch.setattr(sysfs, "device_present", lambda vid, pid, serial: True)
    # guest.attached.live_imports (PHASE.md task 2, the adopt path) shells
    # out to `usbip port` for real if not stubbed — no foreign imports by
    # default; test_adopts_a_device_the_host_attached below overrides this.
    monkeypatch.setattr(usbip, "imported_local_busids", lambda: {})
    return config_dir


def test_list_shows_devices_from_usbip_list_r(capsys):
    code, out, err = run(["list"])
    assert code == 0
    assert "3-3" in out
    assert "10-1" in out
    assert err == ""


def test_json_list_shape():
    code, out, _ = run(["--json", "list"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["ok"] is True
    busids = {d["busid"] for d in envelope["data"]["devices"]}
    assert busids == {"3-3", "10-1"}


def test_attach_then_status_then_detach_roundtrip(monkeypatch):
    monkeypatch.setattr(usbip, "attach", lambda host_ip, busid: {"3-3": "00", "10-1": "01"}[busid])
    monkeypatch.setattr(sysfs, "poll_dev_nodes", lambda vid, pid, serial: [])
    monkeypatch.setattr(sysfs, "find_dev_nodes", lambda vid, pid, serial: [])

    code, out, _ = run(["--json", "attach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["busid"] == "3-3"
    assert envelope["data"]["port"] == "00"

    code, out, _ = run(["--json", "attach", "10-1"])
    assert code == 0

    code, out, _ = run(["--json", "status"])
    assert code == 0
    rows = json.loads(out)["data"]["attached"]
    assert {r["busid"] for r in rows} == {"3-3", "10-1"}

    detach_calls = []
    monkeypatch.setattr(usbip, "detach", lambda port: detach_calls.append(port))

    code, out, _ = run(["--json", "detach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["detached"] == [{"id": "10c4:ea60/0001", "busid": "3-3", "port": "00"}]
    assert detach_calls == ["00"]

    # The other device must still be tracked — this is the port↔busid
    # tracking correctness check the acceptance script exists for.
    code, out, _ = run(["--json", "status"])
    rows = json.loads(out)["data"]["attached"]
    assert [r["busid"] for r in rows] == ["10-1"]

    code, out, _ = run(["--json", "detach", "--all"])
    assert code == 0
    assert json.loads(out)["data"]["detached"] == [{"id": "1915:521f/SERIALNRF01", "busid": "10-1", "port": "01"}]

    code, out, _ = run(["--json", "status"])
    assert json.loads(out)["data"]["attached"] == []


def test_detach_selector_not_tracked_is_exit_4(monkeypatch):
    code, out, _ = run(["--json", "detach", "3-3"])
    assert code == 4
    envelope = json.loads(out)
    assert envelope["error"]["code"] == "not_attached"


def test_attach_unknown_selector_is_exit_4():
    code, out, _ = run(["--json", "attach", "9-9"])
    assert code == 4
    assert json.loads(out)["error"]["code"] == "not_found"


def test_attach_warns_when_no_dev_node_appears(monkeypatch):
    monkeypatch.setattr(usbip, "attach", lambda host_ip, busid: "00")
    monkeypatch.setattr(sysfs, "poll_dev_nodes", lambda vid, pid, serial: [])

    code, out, _ = run(["--json", "attach", "3-3"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["warnings"], "expected a warning when no /dev node showed up"


def test_stale_attached_entry_is_cleared_and_warned(monkeypatch):
    """The self-healing fix for guest.attached's never-port predecessor: an
    entry the kernel no longer has a device for is dropped, not carried
    forever."""
    monkeypatch.setattr(usbip, "attach", lambda host_ip, busid: "00")
    monkeypatch.setattr(sysfs, "poll_dev_nodes", lambda vid, pid, serial: [])
    code, out, _ = run(["--json", "attach", "3-3"])
    assert code == 0

    # Now the kernel has nothing at all — as if the guest had rebooted.
    monkeypatch.setattr(sysfs, "device_present", lambda vid, pid, serial: False)
    monkeypatch.setattr(sysfs, "find_dev_nodes", lambda vid, pid, serial: [])

    code, out, _ = run(["--json", "status"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["attached"] == []
    assert any("stale" in w for w in envelope["warnings"])

    # And it stayed cleared — reconciliation persisted the cleanup.
    monkeypatch.setattr(sysfs, "device_present", lambda vid, pid, serial: True)
    code, out, _ = run(["--json", "status"])
    assert json.loads(out)["data"]["attached"] == []


def test_human_status_output_lists_dev_nodes(monkeypatch):
    monkeypatch.setattr(usbip, "attach", lambda host_ip, busid: "00")
    monkeypatch.setattr(sysfs, "poll_dev_nodes", lambda vid, pid, serial: [])
    run(["--json", "attach", "3-3"])

    monkeypatch.setattr(
        sysfs,
        "find_dev_nodes",
        lambda vid, pid, serial: [sysfs.DevNode(kind="tty", name="ttyUSB0", path="/dev/ttyUSB0", by_id=None)],
    )
    code, out, _ = run(["status"])
    assert code == 0
    assert "3-3  port 00" in out
    assert "/dev/ttyUSB0" in out


def test_adopts_a_device_the_host_attached_and_it_is_detachable(monkeypatch):
    """PHASE.md task 2 / phase 5 acceptance item 3: a device attached from
    the host (never through `guest attach`, so attached.json never got an
    entry for it) must still show up in `guest status` and be detachable by
    `guest detach` -- resolved by canonical id, the same as any other
    tracked entry, via guest.attached.reconcile's adopt path."""
    monkeypatch.setattr(usbip, "imported_local_busids", lambda: {"07": "1-9"})
    monkeypatch.setattr(sysfs, "device_at", lambda local_busid: ("10c4", "ea60", "0001") if local_busid == "1-9" else None)

    code, out, _ = run(["--json", "status"])
    assert code == 0
    envelope = json.loads(out)
    rows = envelope["data"]["attached"]
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "10c4:ea60/0001"
    assert row["port"] == "07"
    assert row["busid"] is None
    assert row["adopted"] is True
    assert any("adopted" in w for w in envelope["warnings"])

    detach_calls = []

    def fake_detach(port):
        detach_calls.append(port)
        # A real `usbip detach` removes the kernel's import -- simulate that
        # so the next `imported_local_busids()` call agrees, the same way a
        # real reboot/detach would stop reporting the port.
        monkeypatch.setattr(usbip, "imported_local_busids", lambda: {})

    monkeypatch.setattr(usbip, "detach", fake_detach)
    code, out, _ = run(["--json", "detach", "10c4:ea60/0001"])
    assert code == 0
    assert detach_calls == ["07"]
    assert json.loads(out)["data"]["detached"] == [{"id": "10c4:ea60/0001", "busid": None, "port": "07"}]

    code, out, _ = run(["--json", "status"])
    assert json.loads(out)["data"]["attached"] == []


def test_status_lists_two_adopted_imports(monkeypatch):
    """D17 (closure): attached.save sorted on busid, which is None for an
    adopted entry, so two adopted entries raised TypeError on the save."""
    monkeypatch.setattr(usbip, "imported_local_busids", lambda: {"00": "1-1", "01": "1-2"})
    kernel = {"1-1": ("10c4", "ea60", "0001"), "1-2": ("1915", "521f", "SERIALNRF01")}
    monkeypatch.setattr(sysfs, "device_at", lambda local_busid: kernel.get(local_busid))

    code, out, _ = run(["--json", "status"])
    assert code == 0
    rows = json.loads(out)["data"]["attached"]
    assert [(r["id"], r["port"], r["adopted"]) for r in rows] == [
        ("10c4:ea60/0001", "00", True),
        ("1915:521f/SERIALNRF01", "01", True),
    ]


def test_status_lists_a_tracked_entry_before_an_adopted_one(monkeypatch):
    """D17 (closure): a mixed set, one entry this tool attached and one it
    adopted, raised the same TypeError. The tracked entry sorts first."""
    monkeypatch.setattr(usbip, "attach", lambda host_ip, busid: "00")
    monkeypatch.setattr(sysfs, "poll_dev_nodes", lambda vid, pid, serial: [])
    code, _, _ = run(["--json", "attach", "3-3"])
    assert code == 0

    monkeypatch.setattr(usbip, "imported_local_busids", lambda: {"00": "1-1", "07": "1-9"})
    monkeypatch.setattr(sysfs, "device_at", lambda local_busid: ("1915", "521f", "SERIALNRF01") if local_busid == "1-9" else None)

    code, out, _ = run(["--json", "status"])
    assert code == 0
    rows = json.loads(out)["data"]["attached"]
    assert [(r["id"], r["busid"], r["port"], r["adopted"]) for r in rows] == [
        ("10c4:ea60/0001", "3-3", "00", False),
        ("1915:521f/SERIALNRF01", None, "07", True),
    ]


def test_stale_adopted_entry_warning_names_the_entry_without_none(monkeypatch):
    """D16 (closure): an adopted entry has no host busid. When the kernel
    later drops it, the stale-entry warning must say so in words, not print
    the literal ``None``."""
    monkeypatch.setattr(usbip, "imported_local_busids", lambda: {"07": "1-9"})
    monkeypatch.setattr(sysfs, "device_at", lambda local_busid: ("10c4", "ea60", "0001") if local_busid == "1-9" else None)
    code, out, _ = run(["--json", "status"])
    assert code == 0
    assert json.loads(out)["data"]["attached"][0]["adopted"] is True

    # The import is gone and the kernel has no matching device: the adopted
    # entry is now stale.
    monkeypatch.setattr(usbip, "imported_local_busids", lambda: {})
    monkeypatch.setattr(sysfs, "device_present", lambda vid, pid, serial: False)
    code, out, _ = run(["--json", "status"])
    assert code == 0
    envelope = json.loads(out)
    assert envelope["data"]["attached"] == []
    stale_warnings = [w for w in envelope["warnings"] if "stale" in w]
    assert len(stale_warnings) == 1
    assert "None" not in stale_warnings[0]
    assert "unknown (adopted) (port 07)" in stale_warnings[0]


def test_doctor_reports_guest_checks(monkeypatch):
    monkeypatch.setattr(usbip, "list_remote", lambda exe, host_ip: [])
    from usbipd_mapper.commands import guest_doctor

    monkeypatch.setattr(
        guest_doctor,
        "run",
        lambda info: [{"name": "vhci_hcd loaded", "ok": True, "detail": None, "remedy": None}],
    )
    code, out, _ = run(["doctor"])
    assert code == 0
    assert "vhci_hcd loaded" in out

    code, out, _ = run(["--json", "doctor"])
    envelope = json.loads(out)
    assert envelope["data"]["guest"]["ok"] is True

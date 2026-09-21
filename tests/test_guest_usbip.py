"""``guest.usbip`` — ``list -r`` parsing, port attach/detach, sudo-declined
mapping (PHASE.md task 3).
"""

from pathlib import Path

import pytest

from usbipd_mapper import errors
from usbipd_mapper.guest import usbip

# Shape per docs/MEASURED.md "Guest side" — one single-interface device
# (CP2102) and one two-interface device (nRF52840, CDC-ACM: control + data).
LIST_R_OUTPUT = (
    "Exportable USB devices\n"
    "======================\n"
    " - 192.0.2.10\n"
    "        3-3: Silicon Labs : CP210x UART Bridge (10c4:ea60)\n"
    "           : USB\\VID_10C4&PID_EA60\\0001\n"
    "           : (Defined at Interface level) (00/00/00)\n"
    "           :  0 - Vendor Specific Class / unknown subclass / unknown protocol (ff/00/00)\n"
    "\n"
    "       10-1: Nordic Semiconductor ASA : unknown product (1915:521f)\n"
    "           : USB\\VID_1915&PID_521F\\SERIALNRF01\n"
    "           : (Defined at Interface level) (00/00/00)\n"
    "           :  0 - Communications / Abstract (modem) / None (02/02/00)\n"
    "           :  1 - CDC Data / Unused / unknown protocol (0a/00/00)\n"
)

PORT_OUTPUT_TWO = (
    "Imported USB devices\n"
    "====================\n"
    "Port 00: <Port in Use> at Full Speed(12Mbps)\n"
    "       Silicon Labs : CP210x UART Bridge (10c4:ea60)\n"
    "       1-1 -> unknown host, remote port and remote busid\n"
    "           -> remote bus/dev 003/003\n"
    "Port 01: <Port in Use> at Full Speed(12Mbps)\n"
    "       Nordic Semiconductor ASA : unknown product (1915:521f)\n"
    "       1-2 -> unknown host, remote port and remote busid\n"
    "           -> remote bus/dev 010/001\n"
)

PORT_OUTPUT_NONE = "Imported USB devices\n====================\n"


def test_list_remote_parses_both_devices(monkeypatch):
    monkeypatch.setattr(usbip, "_run_unprivileged", lambda exe, args: LIST_R_OUTPUT)
    devices = usbip.list_remote(Path("/usr/sbin/usbip"), "192.0.2.10")
    assert devices == [
        {"busid": "3-3", "description": "Silicon Labs : CP210x UART Bridge", "vid": "10c4", "pid": "ea60", "serial": "0001"},
        {
            "busid": "10-1",
            "description": "Nordic Semiconductor ASA : unknown product",
            "vid": "1915",
            "pid": "521f",
            "serial": "SERIALNRF01",
        },
    ]


# D14 (closure): ``usbip list -r`` builds the header from a fixed-size buffer,
# so a long vendor/product string is cut off and the ``(vid:pid)`` suffix
# never makes it onto the line. The InstanceId line beneath still carries
# the vid/pid, so the device must not be dropped.
LIST_R_OUTPUT_TRUNCATED = (
    "Exportable USB devices\n"
    "======================\n"
    " - 192.0.2.10\n"
    "        3-3: Silicon Labs : CP210x UART Bridge (10c4:ea60)\n"
    "           : USB\\VID_10C4&PID_EA60\\0001\n"
    "           : (Defined at Interface level) (00/00/00)\n"
    "           :  0 - Vendor Specific Class / unknown subclass / unknown protocol (ff/00/00)\n"
    "\n"
    "        5-2: Example Vendor Long Name Incorporated : Composite Android Device With A Very Long Product Descri\n"
    "           : USB\\VID_18D1&PID_4EE7\\SERIALPHONE01\n"
    "           : (Defined at Interface level) (00/00/00)\n"
    "           :  0 - Vendor Specific Class / unknown subclass / unknown protocol (ff/42/01)\n"
)


def test_list_remote_keeps_a_device_with_a_truncated_header(monkeypatch):
    monkeypatch.setattr(usbip, "_run_unprivileged", lambda exe, args: LIST_R_OUTPUT_TRUNCATED)
    devices = usbip.list_remote(Path("/usr/sbin/usbip"), "192.0.2.10")
    assert [(d["busid"], d["vid"], d["pid"], d["serial"]) for d in devices] == [
        ("3-3", "10c4", "ea60", "0001"),
        ("5-2", "18d1", "4ee7", "SERIALPHONE01"),
    ]
    assert devices[1]["description"].startswith("Example Vendor Long Name Incorporated : ")


def test_list_remote_empty_output_is_empty_list(monkeypatch):
    monkeypatch.setattr(usbip, "_run_unprivileged", lambda exe, args: "Exportable USB devices\n======================\n - 192.0.2.10\n")
    assert usbip.list_remote(Path("/usr/sbin/usbip"), "192.0.2.10") == []


def test_devices_from_remote_builds_device_records():
    raw = [{"busid": "3-3", "description": "CP2102", "vid": "10c4", "pid": "ea60", "serial": "0001"}]
    devices = usbip.devices_from_remote(raw)
    assert len(devices) == 1
    dev = devices[0]
    assert dev.busid == "3-3"
    assert dev.vid_pid == "10c4:ea60"
    assert dev.serial == "0001"
    assert dev.is_serial is True
    assert dev.connected is True
    assert dev.id == "10c4:ea60/0001"


def test_ports_in_use_parses_port_lines_only(monkeypatch):
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: PORT_OUTPUT_TWO)
    assert usbip.ports_in_use() == {"00", "01"}


def test_ports_in_use_empty(monkeypatch):
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: PORT_OUTPUT_NONE)
    assert usbip.ports_in_use() == set()


def test_imported_local_busids_reads_the_pointer_line_only(monkeypatch):
    """PHASE.md task 2: only the Port NN: header and the local-busid pointer
    beneath it are read -- never the vendor/product line above it, which is
    the device-identity text docs/MEASURED.md calls unreliable."""
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: PORT_OUTPUT_TWO)
    assert usbip.imported_local_busids() == {"00": "1-1", "01": "1-2"}


def test_imported_local_busids_empty(monkeypatch):
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: PORT_OUTPUT_NONE)
    assert usbip.imported_local_busids() == {}


def test_attach_diffs_ports_to_find_the_new_one(monkeypatch):
    # before: nothing attached; after the (mocked) attach call: port 00 in use.
    calls = {"n": 0}

    def fake_ports():
        calls["n"] += 1
        return {"00"} if calls["n"] > 1 else set()

    monkeypatch.setattr(usbip, "ports_in_use", fake_ports)
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: "")
    port = usbip.attach("192.0.2.10", "3-3")
    assert port == "00"


def test_attach_polls_when_the_port_record_lags(monkeypatch):
    """Live race (module docstring): `usbip attach` can return before `usbip
    port` reflects it. A single-shot diff must not be trusted — poll until
    the new port shows up or the timeout expires."""
    calls = {"n": 0}

    def fake_ports():
        calls["n"] += 1
        # First call is "before". Next two calls (racing "after" checks)
        # still show nothing; only the fourth call sees the new port.
        return {"01"} if calls["n"] >= 4 else set()

    monkeypatch.setattr(usbip, "ports_in_use", fake_ports)
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: "")
    port = usbip.attach("192.0.2.10", "10-1", port_poll_timeout=1.0)
    assert port == "01"


def test_attach_raises_if_no_new_port_ever_appears(monkeypatch):
    monkeypatch.setattr(usbip, "ports_in_use", lambda: set())
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: "")
    with pytest.raises(errors.UsbipCallError):
        usbip.attach("192.0.2.10", "3-3", port_poll_timeout=0.05)


def test_run_privileged_maps_sudo_password_prompt_to_access_denied(monkeypatch):
    class FakeCompleted:
        returncode = 1
        stderr = "sudo: a password is required\n"
        stdout = ""

    monkeypatch.setattr(usbip, "_run", lambda args: FakeCompleted())
    with pytest.raises(errors.AccessDeniedError):
        usbip._run_privileged(["attach", "-r", "192.0.2.10", "-b", "3-3"])


def test_detach_calls_privileged_with_port(monkeypatch):
    seen = {}
    monkeypatch.setattr(usbip, "_run_privileged", lambda args: seen.setdefault("args", args) or "")
    usbip.detach("00")
    assert seen["args"] == ["detach", "-p", "00"]

"""``guest.sysfs`` — ``/dev`` node resolution against a fake ``/sys`` tree
(PHASE.md task 3).

Two shapes, both exercised (docs/MEASURED.md "Guest side") — a resolver
written against the CP2102 alone silently fails on the CDC-ACM dongle, which
has a different interface layout:

- usb-serial (cp210x/ftdi_sio): ``<intf>/<ttyname>/tty/<ttyname>``.
- CDC-ACM (the nRF52840 dongle): ``<intf>/tty/<ttyname>`` directly, on only
  one of its two interfaces.
"""

import os
from pathlib import Path

import pytest

from usbipd_mapper.guest import sysfs

# The fake tree mirrors real sysfs names, and a USB interface directory is
# called e.g. ``1-1:1.0``. ``:`` is the drive separator on Windows, so these
# fixtures cannot be created on NTFS at all (``WinError 123``). ``guest.sysfs``
# only ever runs in the Linux guest, so skipping here loses no coverage of a
# path that can actually execute.
pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="sysfs fixture dirs contain ':' — not a legal Windows filename"
)


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _make_device(root: Path, busid: str, vid: str, pid: str, serial: str | None) -> Path:
    dev_dir = root / busid
    dev_dir.mkdir(parents=True, exist_ok=True)
    _write(dev_dir / "idVendor", vid + "\n")
    _write(dev_dir / "idProduct", pid + "\n")
    if serial is not None:
        _write(dev_dir / "serial", serial + "\n")
    return dev_dir


def test_find_dev_nodes_usb_serial_shape(tmp_path, monkeypatch):
    """cp210x/ftdi_sio: <intf>/<ttyname>/tty/<ttyname>."""
    root = tmp_path / "sys-bus-usb-devices"
    dev_dir = _make_device(root, "1-1", "10c4", "ea60", "0001")
    intf = dev_dir / "1-1:1.0"
    _write(intf / "ttyUSB0" / "tty" / "ttyUSB0", "")

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)
    monkeypatch.setattr(sysfs, "BY_ID_DIR", tmp_path / "no-such-dir")

    nodes = sysfs.find_dev_nodes("10c4", "ea60", "0001")
    assert len(nodes) == 1
    assert nodes[0].kind == "tty"
    assert nodes[0].name == "ttyUSB0"
    assert nodes[0].path == "/dev/ttyUSB0"
    assert nodes[0].by_id is None


def test_find_dev_nodes_cdc_acm_shape_two_interfaces(tmp_path, monkeypatch):
    """nRF52840 dongle: tty hangs off interface 0 (control) directly; interface
    1 (data) has no tty child at all — must not be mistaken for a second node."""
    root = tmp_path / "sys-bus-usb-devices"
    dev_dir = _make_device(root, "1-2", "1915", "521f", "SERIALNRF01")
    _write(dev_dir / "1-2:1.0" / "tty" / "ttyACM0", "")
    (dev_dir / "1-2:1.1").mkdir(parents=True)  # data interface, no tty child

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)
    monkeypatch.setattr(sysfs, "BY_ID_DIR", tmp_path / "no-such-dir")

    nodes = sysfs.find_dev_nodes("1915", "521f", "SERIALNRF01")
    assert len(nodes) == 1
    assert nodes[0].name == "ttyACM0"


def test_find_dev_nodes_by_id_symlink_resolved(tmp_path, monkeypatch):
    root = tmp_path / "sys-bus-usb-devices"
    dev_dir = _make_device(root, "1-1", "10c4", "ea60", "0001")
    _write(dev_dir / "1-1:1.0" / "ttyUSB0" / "tty" / "ttyUSB0", "")

    by_id = tmp_path / "by-id"
    by_id.mkdir()
    (by_id / "usb-Silicon_Labs_CP2102-if00-port0").symlink_to("../../ttyUSB0")

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)
    monkeypatch.setattr(sysfs, "BY_ID_DIR", by_id)

    nodes = sysfs.find_dev_nodes("10c4", "ea60", "0001")
    assert nodes[0].by_id == str(by_id / "usb-Silicon_Labs_CP2102-if00-port0")


def test_find_dev_nodes_no_match_returns_empty(tmp_path, monkeypatch):
    root = tmp_path / "sys-bus-usb-devices"
    _make_device(root, "1-1", "10c4", "ea60", "0001")

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)
    monkeypatch.setattr(sysfs, "BY_ID_DIR", tmp_path / "no-such-dir")

    assert sysfs.find_dev_nodes("ffff", "ffff", None) == []


def test_find_dev_nodes_serial_mismatch_excludes_device(tmp_path, monkeypatch):
    """Two devices sharing a vid:pid (e.g. two factory-default CP2102s) must
    not cross-match on serial."""
    root = tmp_path / "sys-bus-usb-devices"
    dev_dir = _make_device(root, "1-1", "10c4", "ea60", "0001")
    _write(dev_dir / "1-1:1.0" / "ttyUSB0" / "tty" / "ttyUSB0", "")

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)
    monkeypatch.setattr(sysfs, "BY_ID_DIR", tmp_path / "no-such-dir")

    assert sysfs.find_dev_nodes("10c4", "ea60", "OTHER_SERIAL") == []


def test_poll_dev_nodes_returns_once_it_appears(tmp_path, monkeypatch):
    """The kernel binds the driver asynchronously — the node may not exist on
    the very first check."""
    root = tmp_path / "sys-bus-usb-devices"
    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)
    monkeypatch.setattr(sysfs, "BY_ID_DIR", tmp_path / "no-such-dir")

    calls = {"n": 0}
    real_find = sysfs.find_dev_nodes

    def flaky_find(vid, pid, serial):
        calls["n"] += 1
        if calls["n"] < 3:
            return []
        return real_find(vid, pid, serial)

    dev_dir = _make_device(root, "1-1", "10c4", "ea60", "0001")
    _write(dev_dir / "1-1:1.0" / "ttyUSB0" / "tty" / "ttyUSB0", "")

    monkeypatch.setattr(sysfs, "find_dev_nodes", flaky_find)
    nodes = sysfs.poll_dev_nodes("10c4", "ea60", "0001", timeout=1.0, interval=0.01)
    assert len(nodes) == 1
    assert calls["n"] == 3


def test_device_present_true_regardless_of_node_kind(tmp_path, monkeypatch):
    """A device with no tty/net child at all (e.g. mass storage) must still
    read as present — device_present is kind-agnostic (module docstring;
    guest.attached relies on this to reconcile without misclassifying a
    genuinely-attached non-serial device as gone)."""
    root = tmp_path / "sys-bus-usb-devices"
    _make_device(root, "1-1", "0781", "5581", "AA11BB22")  # no interface dirs at all

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)

    assert sysfs.device_present("0781", "5581", "AA11BB22") is True


def test_device_present_false_when_nothing_matches(tmp_path, monkeypatch):
    root = tmp_path / "sys-bus-usb-devices"
    _make_device(root, "1-1", "10c4", "ea60", "0001")

    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)

    assert sysfs.device_present("ffff", "ffff", None) is False


def test_device_present_false_when_root_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", tmp_path / "no-such-dir")
    assert sysfs.device_present("10c4", "ea60", "0001") is False


def test_device_at_reads_identity_by_local_busid(tmp_path, monkeypatch):
    """PHASE.md task 2 (guest.attached's adopt path): identity is read
    straight from the busid's own sysfs attributes, not from anything
    `usbip port` printed about it."""
    root = tmp_path / "sys-bus-usb-devices"
    _make_device(root, "1-9", "10c4", "ea60", "0001")
    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)

    assert sysfs.device_at("1-9") == ("10c4", "ea60", "0001")


def test_device_at_none_when_no_serial(tmp_path, monkeypatch):
    root = tmp_path / "sys-bus-usb-devices"
    _make_device(root, "1-9", "0403", "6001", None)
    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", root)

    assert sysfs.device_at("1-9") == ("0403", "6001", None)


def test_device_at_none_when_busid_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(sysfs, "USB_DEVICES_ROOT", tmp_path / "no-such-dir")
    assert sysfs.device_at("1-9") is None

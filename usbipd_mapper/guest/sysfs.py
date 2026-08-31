"""Resolve an attached device's ``/dev`` node from sysfs (PHASE.md task 3).

``usbip port`` cannot be trusted for this (guest.usbip module docstring), so
after attach the kernel's own view is walked directly:

1. Match ``idVendor``/``idProduct`` (and ``serial`` when the device has a real
   one) under ``/sys/bus/usb/devices/*/`` — this is the *local* (vhci-side)
   busid, unrelated to the host's busid used for attach.
2. Descend into each of that device's interfaces (``<dev>:<cfg>.<intf>/``)
   and look for a ``tty`` or ``net`` child.

docs/MEASURED.md "Guest side" names two driver shapes, and they are NOT the
same — this walk has to work for both:

- usb-serial (``cp210x``/``ftdi_sio``): the tty lives one level deeper, at
  ``<intf>/<ttyname>/tty/<ttyname>`` — e.g. ``3-3:1.0/ttyUSB0/tty/ttyUSB0``.
- cdc_acm: the tty hangs directly off the *control* interface, at
  ``<intf>/tty/<ttyname>`` — e.g. ``10-1:1.0/tty/ttyACM0``. Its second (data)
  interface has no ``tty`` child at all.

So each interface is checked for a ``tty``/``net`` child both directly and
one level down, rather than assuming either shape alone.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

USB_DEVICES_ROOT = Path("/sys/bus/usb/devices")
BY_ID_DIR = Path("/dev/serial/by-id")

_NODE_KINDS = ("tty", "net")


@dataclass(frozen=True)
class DevNode:
    kind: str  # "tty" | "net"
    name: str  # e.g. "ttyUSB0", "ttyACM0"
    path: str  # "/dev/ttyUSB0"
    by_id: str | None  # "/dev/serial/by-id/usb-..." when one exists, else None


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _device_matches(dev_dir: Path, vid: str, pid: str, serial: str | None) -> bool:
    if _read(dev_dir / "idVendor") != vid.lower():
        return False
    if _read(dev_dir / "idProduct") != pid.lower():
        return False
    if serial is not None and _read(dev_dir / "serial") != serial:
        return False
    return True


def _children_named(kind_dir: Path) -> list[str]:
    if not kind_dir.is_dir():
        return []
    return sorted(p.name for p in kind_dir.iterdir())


def _interface_nodes(intf_dir: Path) -> list[tuple[str, str]]:
    """``[(kind, name), ...]`` for one interface dir, checking both the
    cdc_acm shape (``<intf>/tty/x``) and the usb-serial shape
    (``<intf>/x/tty/x``, module docstring)."""
    found: list[tuple[str, str]] = []
    for kind in _NODE_KINDS:
        for name in _children_named(intf_dir / kind):
            found.append((kind, name))
    for child in intf_dir.iterdir():
        if not child.is_dir():
            continue
        for kind in _NODE_KINDS:
            for name in _children_named(child / kind):
                found.append((kind, name))
    return found


def _by_id_for(name: str) -> str | None:
    if not BY_ID_DIR.is_dir():
        return None
    for link in BY_ID_DIR.iterdir():
        try:
            target = os.readlink(link)
        except OSError:
            continue
        # A device with multiple interfaces (module docstring) gets several
        # by-id symlinks for the same tty name — report the first found
        # rather than every alias.
        if Path(target).name == name:
            return str(link)
    return None


def device_present(vid: str, pid: str, serial: str | None) -> bool:
    """Does *any* currently-enumerated sysfs USB device match ``vid``/``pid``
    (and ``serial``, when given)?

    Kind-agnostic on purpose — unlike :func:`find_dev_nodes`, which only
    looks for a ``tty``/``net`` child, this only asks whether the device
    itself is still present in the kernel's own view, matching every USB
    device class (storage, HID, ... not just the serial-ish ones this tool's
    test devices happen to be). ``guest.attached`` uses this to tell a
    genuinely-vanished import (the kernel has no matching device at all: a
    guest reboot silently drops the vhci import — docs/MEASURED.md "Guest
    side") from one that just hasn't finished driver binding yet — never
    ``usbip port``, which is unreliable (module docstring elsewhere in this
    package).
    """
    if not USB_DEVICES_ROOT.is_dir():
        return False
    for dev_dir in USB_DEVICES_ROOT.iterdir():
        if ":" in dev_dir.name:
            continue  # an interface entry (e.g. "1-2:1.0"), not a device
        if _device_matches(dev_dir, vid, pid, serial):
            return True
    return False


def device_at(local_busid: str) -> tuple[str, str, str | None] | None:
    """``(vid, pid, serial)`` read directly from
    ``/sys/bus/usb/devices/<local_busid>/``, or ``None`` if nothing is
    enumerated there.

    Used by ``guest.attached.live_imports`` (PHASE.md task 2, the adopt
    path): ``usbip port`` prints a local busid pointer (e.g. ``"1-1 ->
    ..."``) alongside a vendor/product line docs/MEASURED.md calls
    unreliable. This reads the identity straight from that busid's own
    sysfs attributes instead of trusting anything ``usbip port`` printed —
    the same authority :func:`device_present` already relies on, just
    looked up by busid rather than by vid/pid/serial.
    """
    dev_dir = USB_DEVICES_ROOT / local_busid
    vid = _read(dev_dir / "idVendor")
    pid = _read(dev_dir / "idProduct")
    if not vid or not pid:
        return None
    return vid, pid, _read(dev_dir / "serial") or None


def find_dev_nodes(vid: str, pid: str, serial: str | None) -> list[DevNode]:
    """Every ``/dev`` node (one per interface) for the first currently
    attached device matching ``vid``/``pid``/``serial``.

    Returns ``[]`` rather than raising when nothing matches yet — the kernel
    binds the driver asynchronously after attach, so an empty result right
    after attach is expected, not an error.
    """
    if not USB_DEVICES_ROOT.is_dir():
        return []

    nodes: list[DevNode] = []
    for dev_dir in sorted(USB_DEVICES_ROOT.iterdir()):
        if ":" in dev_dir.name:
            continue  # an interface entry (e.g. "1-2:1.0"), not a device
        if not _device_matches(dev_dir, vid, pid, serial):
            continue
        for intf_dir in sorted(dev_dir.iterdir()):
            if not intf_dir.name.startswith(dev_dir.name + ":"):
                continue
            for kind, name in _interface_nodes(intf_dir):
                nodes.append(DevNode(kind=kind, name=name, path=f"/dev/{name}", by_id=_by_id_for(name)))
    return nodes


def poll_dev_nodes(
    vid: str,
    pid: str,
    serial: str | None,
    timeout: float = 3.0,
    interval: float = 0.2,
) -> list[DevNode]:
    """:func:`find_dev_nodes`, retrying for up to ``timeout`` seconds.

    Needed right after ``attach`` — the kernel's driver-bind message can
    arrive after the attach call has already returned."""
    deadline = time.monotonic() + timeout
    while True:
        nodes = find_dev_nodes(vid, pid, serial)
        if nodes or time.monotonic() >= deadline:
            return nodes
        time.sleep(interval)

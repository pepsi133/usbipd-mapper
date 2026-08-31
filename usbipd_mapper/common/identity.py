"""Canonical device identity and collision detection (non-negotiable 1).

``usbipd`` gives us only a Windows ``InstanceId`` and a ``BusId`` that changes
on every unplug/replug. Per docs/MEASURED.md, most devices carry a real
serial in their InstanceId tail; some carry a Windows *port path* instead,
recognisable because it contains ``&``. Worse, a device this tool exists to
manage can report the same factory-default serial on every unit (Silicon
Labs CP2102 boards commonly report ``0001``). A scheme that assumes
"serial => unique" breaks on the second one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # avoid a real import cycle — device.py imports this module
    from .device import Device


def is_serial(tail: str | None) -> bool:
    """Is an InstanceId tail a real serial rather than a Windows port path?

    A port path looks like ``5&3B5FD5D2&0&9`` — the ``&`` is the tell.
    ``None``/empty (unparsed InstanceId, e.g. a root hub) is neither.
    """
    return bool(tail) and "&" not in tail


def serial_key(vid: str, pid: str, tail: str | None) -> str | None:
    """``vid:pid/serial`` when ``tail`` is a real serial, else ``None``.

    Deliberately returns ``None`` rather than a false key for a port path —
    callers fall back to :func:`canonical_id`'s busid-keyed form instead of
    treating a port path as if it discriminated devices.
    """
    if not is_serial(tail):
        return None
    return f"{vid}:{pid}/{tail}"


def canonical_id(vid: str, pid: str, tail: str | None, busid: str | None) -> str:
    """Stable id for a device: ``serial_key`` when present, else
    ``vid:pid@busid`` (non-negotiable 1: an address is never persisted as
    identity, only used here as the fallback key for a device with no
    discriminating serial).

    A port-path device with no current ``busid`` (persisted but unplugged)
    has no live socket to key on either, so fall back to the port-path tail
    itself (it already encodes the same hub location a busid would) and
    only then to a literal ``unknown``, so a call here always returns
    *something* usable as a dict key rather than raising.
    """
    key = serial_key(vid, pid, tail)
    if key:
        return key
    socket = busid or tail or "unknown"
    return f"{vid}:{pid}@{socket}"


def find_collisions(devices: list[Device]) -> dict[str, list[Device]]:
    """Group *currently connected* devices that share a ``serial_key``.

    A serial that isn't discriminating (two live CP2102s both reporting
    ``0001``) must surface as a warning, never a silent pick-the-first.
    Only serial-keyed devices can collide here by construction — the
    busid-keyed fallback in ``canonical_id`` is unique by definition of
    ``busid``.
    """
    by_key: dict[str, list[Device]] = {}
    for dev in devices:
        if not dev.connected:
            continue
        key = serial_key(dev.vid, dev.pid, dev.serial)
        if key:
            by_key.setdefault(key, []).append(dev)
    return {key: devs for key, devs in by_key.items() if len(devs) > 1}

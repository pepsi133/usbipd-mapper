"""Selector resolution against live devices + config.

How a user names a device on the command line. Resolution order, first hit
wins -- a hit with more than one candidate is ambiguous (exit 6) rather than
falling through to the next level:

1. a configured device name
2. a BUSID, e.g. ``3-3``
3. ``vid:pid/serial``, e.g. ``10c4:ea60/0001``
4. ``vid:pid``, e.g. ``10c4:ea60`` (only if it matches exactly one device)

A busid is valid here as a **within-session address** -- ``attach 6-2``
typed now, resolved against what is plugged in right now -- and invalid as
anything durable, which is the whole reason ``common/rules.py`` refuses to
write one into config (non-negotiable 1). This module never persists a
selector; it only resolves one against the current live snapshot.
"""

from __future__ import annotations

import re

import tomlkit

from .. import errors
from . import config as config_mod
from .device import Device

BUSID_RE = re.compile(r"^\d+-\d+$")
VID_PID_RE = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{4}$", re.IGNORECASE)
VID_PID_SERIAL_RE = re.compile(r"^([0-9a-f]{4}:[0-9a-f]{4})/(.+)$", re.IGNORECASE)


def _ambiguous(selector: str, matches: list[Device]) -> errors.SelectorAmbiguousError:
    return errors.SelectorAmbiguousError(
        f"selector {selector!r} matches more than one device",
        detail={"selector": selector, "candidates": [d.busid for d in matches]},
    )


def resolve(selector: str, devices: list[Device], doc: tomlkit.TOMLDocument) -> Device:
    """Resolve ``selector`` to exactly one currently-known ``Device``.

    Raises :class:`errors.SelectorNotFoundError` (exit 4) if nothing matches,
    :class:`errors.SelectorAmbiguousError` (exit 6) if a level matches more
    than one device.
    """
    by_device_name = [d for d in devices if config_mod.find_device_name(doc, d) == selector]
    if by_device_name:
        if len(by_device_name) > 1:
            raise _ambiguous(selector, by_device_name)
        return by_device_name[0]

    if BUSID_RE.match(selector):
        by_busid = [d for d in devices if d.busid == selector]
        if by_busid:
            if len(by_busid) > 1:  # pragma: no cover - busid is unique by definition
                raise _ambiguous(selector, by_busid)
            return by_busid[0]

    vid_pid_serial = VID_PID_SERIAL_RE.match(selector)
    if vid_pid_serial:
        vid_pid, serial = vid_pid_serial.group(1).lower(), vid_pid_serial.group(2)
        by_serial = [d for d in devices if d.vid_pid == vid_pid and d.serial == serial]
        if by_serial:
            if len(by_serial) > 1:
                raise _ambiguous(selector, by_serial)
            return by_serial[0]

    if VID_PID_RE.match(selector):
        by_vid_pid = [d for d in devices if d.vid_pid == selector.lower()]
        if by_vid_pid:
            if len(by_vid_pid) > 1:
                raise _ambiguous(selector, by_vid_pid)
            return by_vid_pid[0]

    raise errors.SelectorNotFoundError(
        f"no device matches selector {selector!r}",
        detail={"selector": selector},
    )


def looks_like_selector(name: str) -> bool:
    """Would ``name`` be mistaken for a BUSID/``vid:pid``[/serial] pattern?

    Naming a device something that also parses as one of these would make
    resolution ambiguous by construction -- checked independently of
    whatever names are already configured.
    """
    return bool(BUSID_RE.match(name) or VID_PID_RE.match(name) or VID_PID_SERIAL_RE.match(name))


def validate_new_name(name: str, doc: tomlkit.TOMLDocument) -> None:
    """Raise :class:`errors.UsageError` if ``name`` can't be used as a new
    device name -- already taken, or shaped like a selector itself."""
    if looks_like_selector(name):
        raise errors.UsageError(
            f"name {name!r} looks like a BUSID or vid:pid pattern -- selector resolution would become ambiguous",
            detail={"name": name},
        )
    existing = config_mod.all_names(doc)
    if name in existing:
        raise errors.UsageError(
            f"name {name!r} is already in use",
            detail={"name": name},
        )

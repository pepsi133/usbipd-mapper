"""Durable device-match construction, with refusal (non-negotiable 1).

The predecessor's ``match_for`` (its ``common/config.py``) wrote three tiers
in decreasing durability: a real serial, else a socket's location path, else
the busid. This build keeps **only the first**. Tiers 2 and 3 are both
addresses -- a location path is a stable address, a busid a volatile one --
and non-negotiable 1 forbids persisting an address as identity, full stop.
Dropping only the busid tier would still fall a no-serial device through to
the location tier, which is exactly the same forbidden shape wearing a more
stable coat of paint; both are deleted together.

The rule after surgery is a refusal, not a fallback:

    serial present and discriminating -> {vid_pid, serial}
    no usable serial                  -> refuse, and name the options

"No usable serial" covers three cases, and all three take the same refusal
path: an absent serial, a Windows port-path tail masquerading as one
(``identity.is_serial`` already knows the difference), and a real serial that
does not discriminate because another currently-connected unit of the same
model reports the same value (a factory-default Silicon Labs CP2102 commonly
reports ``0001`` on every board -- see docs/MEASURED.md "Identity"). The
third case needs the live device list, not just the one device, to detect.
"""

from __future__ import annotations

from .. import errors
from . import identity
from .device import Device


def durable_match_for(dev: Device, devices: list[Device]) -> dict[str, str]:
    """The single-tier ``[[device]]``/``[[rule]]`` match ``dev`` can be
    identified by durably, or raise :class:`errors.NoDurableMatchError`.

    ``devices`` is the current live snapshot, used only to check whether
    ``dev``'s serial collides with another connected unit of the same model
    right now -- not to resolve ``dev`` itself.
    """
    if not identity.is_serial(dev.serial):
        reason = "no serial at all" if not dev.serial else "a Windows port-path tail, not a real serial"
        raise errors.NoDurableMatchError(
            f"{dev.vid_pid} at {dev.busid or dev.id} has {reason}, so no match can be written for this "
            "specific unit. This command will not write a match on vid_pid alone -- that would cover "
            f"every {dev.vid_pid} device, stated plainly because two same-model devices with no serial "
            "cannot be told apart. If that model-wide reach is what you want, hand-write it into "
            f"config.toml yourself: [[device]] name = \"...\" match = {{vid_pid = \"{dev.vid_pid}\"}} -- "
            "there is no flag for this, deliberately. Otherwise, use a device that has a real, unique "
            "serial.",
            detail={"vid_pid": dev.vid_pid, "busid": dev.busid, "serial": dev.serial, "id": dev.id},
        )

    collisions = identity.find_collisions(devices)
    key = identity.serial_key(dev.vid, dev.pid, dev.serial)
    if key in collisions:
        colliding_busids = [d.busid for d in collisions[key] if d.busid]
        raise errors.NoDurableMatchError(
            f"{dev.vid_pid} serial {dev.serial!r} is also reported by another connected unit "
            f"(busid(s) {', '.join(colliding_busids)}), so it does not discriminate this device from "
            "that one -- a factory-default serial shared by two units cannot be told apart. This "
            f"command will not write a match on vid_pid alone -- that would cover every {dev.vid_pid} "
            "device. If that model-wide reach is what you want, hand-write it into config.toml "
            f"yourself: [[device]] name = \"...\" match = {{vid_pid = \"{dev.vid_pid}\"}} -- there is no "
            "flag for this, deliberately. Otherwise, use a device that has a real, unique serial.",
            detail={"vid_pid": dev.vid_pid, "serial": dev.serial, "colliding_busids": colliding_busids},
        )

    return {"vid_pid": dev.vid_pid, "serial": dev.serial}

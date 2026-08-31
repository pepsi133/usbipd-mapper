"""Guest-context ``usbipd-mapper list`` (PHASE.md task 3).

Not the host's ``list`` (``commands/list.py``, which reads ``usbipd state``)
— this reads ``usbip list -r <host_ip>``, the only inventory view a guest
gets. Row shape matches ``commands/list.py``'s so ``cli.render_human``'s
existing ``list`` table rendering works unmodified.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context
from ..common import config as config_mod
from ..common.device import Device
from ..common import result
from ..guest import cache, usbip


def _row(dev: Device, doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": dev.id,
        "name": config_mod.find_device_name(doc, dev),
        "busid": dev.busid,
        "vid": dev.vid,
        "pid": dev.pid,
        "serial": dev.serial,
        "is_serial": dev.is_serial,
        "description": dev.description,
        "state": dev.state,
        "connected": dev.connected,
        # `usbip list -r` only ever names a device the host currently exports
        # (at least Allowed) — being in this listing at all is what
        # "policy_covers" means here, unlike the host's own `list`, which
        # derives it from `usbipd policy list`.
        "policy_covers": True,
    }


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    host_ip = cache.resolve_host_ip(info)
    exe = usbip.find_usbip_binary()
    raw_devices = usbip.list_remote(exe, host_ip)
    devices = usbip.devices_from_remote(raw_devices)

    doc = cache.to_config_doc(cache.load(info.config_dir / cache.CACHE_FILENAME))
    rows = [_row(dev, doc) for dev in devices]
    return result.ok("list", {"devices": rows})

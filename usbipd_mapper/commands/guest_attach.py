"""Guest-context ``usbipd-mapper attach <selector>`` (PHASE.md task 3).

Not the host's ``attach --vm`` (``commands/attach.py``, which SSHes in and
runs *this* command remotely) — this is the thing that SSH lands on: a bare
selector, resolved against ``usbip list -r`` plus the read-only name cache,
then ``sudo usbip attach``. Records the port in ``attached.json``
(``guest.attached``) since ``usbip port`` can't be trusted to say which port
holds which busid.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context
from ..common import result
from ..common import selector
from ..guest import attached, cache, sysfs, usbip
from . import _common


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    host_ip = cache.resolve_host_ip(info)
    exe = usbip.find_usbip_binary()
    raw_devices = usbip.list_remote(exe, host_ip)
    devices = usbip.devices_from_remote(raw_devices)
    doc = cache.to_config_doc(cache.load(info.config_dir / cache.CACHE_FILENAME))

    dev = selector.resolve(args.selector, devices, doc)

    attached_path = info.config_dir / attached.ATTACHED_FILENAME
    entries, stale, adopted = attached.reconcile(
        attached.load(attached_path), sysfs.device_present, attached.live_imports
    )

    port = usbip.attach(host_ip, dev.busid)

    entries[dev.id] = attached.AttachedEntry(
        id=dev.id,
        busid=dev.busid,
        vid=dev.vid,
        pid=dev.pid,
        serial=dev.serial,
        port=port,
        attached_at=_common.now_iso(),
    )
    attached.save(attached_path, entries)

    # A real serial discriminates a sysfs match; a port-path-shaped `serial`
    # does not, so only pass it through when it's the real thing.
    match_serial = dev.serial if dev.is_serial else None
    nodes = sysfs.poll_dev_nodes(dev.vid, dev.pid, match_serial)

    warnings = []
    if stale:
        warnings.append(
            f"cleared {len(stale)} stale attached.json entr{'y' if len(stale) == 1 else 'ies'} the "
            "kernel no longer has a matching device for: "
            + ", ".join(f"{e.busid} (port {e.port})" for e in stale)
        )
    if adopted:
        warnings.append(
            f"adopted {len(adopted)} import{'s' if len(adopted) != 1 else ''} this tool didn't "
            "attach itself: " + ", ".join(f"{e.id} (port {e.port})" for e in adopted)
        )
    if not nodes:
        warnings.append(
            f"{dev.busid} attached to port {port} but no /dev node appeared within the poll "
            "window — the driver may still be binding; check `status` shortly"
        )

    data = {
        "id": dev.id,
        "busid": dev.busid,
        "port": port,
        "dev_nodes": [{"kind": n.kind, "path": n.path, "by_id": n.by_id} for n in nodes],
    }
    return result.ok("attach", data, warnings)


def render(data: dict[str, Any]) -> str:
    nodes = ", ".join(n["path"] for n in data["dev_nodes"]) or "none yet"
    return f"{data['busid']}  attached to local port {data['port']}  dev nodes: {nodes}"

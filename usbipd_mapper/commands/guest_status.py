"""Guest-context ``usbipd-mapper status`` (PHASE.md task 3).

Not the host's ``status`` (leases/daemon state — out of scope this phase,
PHASE.md "Explicitly NOT in this phase") — this reports what
``attached.json`` (``guest.attached``), reconciled against the kernel's own
sysfs view, currently has attached, plus each entry's live ``/dev`` node(s)
resolved fresh from sysfs (``guest.sysfs``) so a node that changed number
since attach (or vanished) shows correctly rather than replaying what attach
saw at the time.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context
from ..common import result
from ..guest import attached, sysfs


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    attached_path = info.config_dir / attached.ATTACHED_FILENAME
    entries, stale = attached.reconcile(attached.load(attached_path), sysfs.device_present)
    if stale:
        attached.save(attached_path, entries)

    rows = []
    for entry in sorted(entries.values(), key=lambda e: e.busid):
        nodes = sysfs.find_dev_nodes(entry.vid, entry.pid, entry.serial)
        rows.append(
            {
                "id": entry.id,
                "busid": entry.busid,
                "port": entry.port,
                "vid": entry.vid,
                "pid": entry.pid,
                "serial": entry.serial,
                "attached_at": entry.attached_at,
                "dev_nodes": [{"kind": n.kind, "path": n.path, "by_id": n.by_id} for n in nodes],
            }
        )

    warnings = []
    if stale:
        warnings.append(
            f"cleared {len(stale)} stale attached.json entr{'y' if len(stale) == 1 else 'ies'} the "
            "kernel no longer has a matching device for: "
            + ", ".join(f"{e.busid} (port {e.port})" for e in stale)
        )
    return result.ok("status", {"attached": rows}, warnings)


def render(data: dict[str, Any]) -> str:
    if not data["attached"]:
        return "nothing attached"
    lines = []
    for row in data["attached"]:
        nodes = ", ".join(n["path"] for n in row["dev_nodes"]) or "none"
        lines.append(f"{row['busid']}  port {row['port']}  dev nodes: {nodes}")
    return "\n".join(lines)

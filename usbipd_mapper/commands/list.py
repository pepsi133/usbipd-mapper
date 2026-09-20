"""``usbipd-mapper list`` (PHASE.md 0.7).

Every device ``usbipd state`` currently reports — connected or
persisted-but-absent — with its canonical id, configured name (if any), and
whether a policy currently covers its socket. Read-only: this phase adopts
the host as found and changes nothing on it.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context
from ..common import result
from ..common.device import STATE_NOT_SHARED, Device
from . import _common


def _row(dev: Device, snapshot: _common.Snapshot) -> dict[str, Any]:
    return {
        "id": dev.id,
        "name": _common.device_name(snapshot, dev),
        "busid": dev.busid,
        "vid": dev.vid,
        "pid": dev.pid,
        "serial": dev.serial,
        "is_serial": dev.is_serial,
        "description": dev.description,
        "state": dev.state,
        # closure D5: bound with --force, so no Windows driver holds it.
        "forced": dev.forced,
        "connected": dev.connected,
        # Derived from `dev.state`, not re-parsed: `usbipd state` reports
        # `Allowed` byte-identical to `NotShared` (docs/MEASURED.md), so
        # `Device.from_raw` already had to cross-reference `policy list` to
        # tell them apart — this is that same fact, restated for the caller.
        "policy_covers": dev.state != STATE_NOT_SHARED,
    }


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    snapshot = _common.gather(info)
    rows = [_row(dev, snapshot) for dev in snapshot.devices]
    warnings = _common.collision_warnings(snapshot.devices)
    if snapshot.config_error is not None:
        warnings.append(f"config.toml ignored for name lookups: {snapshot.config_error.message}")
    return result.ok("list", {"devices": rows}, warnings=warnings)


def render_table(rows: list[dict[str, Any]]) -> str:
    headers = ["NAME", "BUSID", "VID:PID", "STATE", "POLICY", "SERIAL", "DEVICE"]
    lines_cells = []
    for row in rows:
        lines_cells.append(
            [
                row.get("name") or "-",
                row["busid"] or "-",
                f"{row['vid']}:{row['pid']}" if row["vid"] else "-",
                f"{row['state']} (forced)" if row.get("forced") else row["state"],
                "covered" if row["policy_covers"] else "-",
                row["serial"] or "-",
                row["description"] or "-",
            ]
        )

    widths = [len(h) for h in headers]
    for cells in lines_cells:
        for i, cell in enumerate(cells[:-1]):  # last column (DEVICE) isn't padded
            widths[i] = max(widths[i], len(cell))

    def fmt(cells: list[str]) -> str:
        padded = [cells[i].ljust(widths[i]) for i in range(len(cells) - 1)]
        return "  ".join(padded + [cells[-1]])

    lines = [fmt(headers)]
    lines.extend(fmt(cells) for cells in lines_cells)
    return "\n".join(lines)

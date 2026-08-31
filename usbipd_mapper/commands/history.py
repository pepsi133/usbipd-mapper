"""``usbipd-mapper history`` (PHASE.md task 6).

Reads ``state.json`` and shows what this tool has seen -- read-only, same
lenient config load as ``list``/``match`` (non-negotiable 6). Records are
currently empty (phase 0.5b cleared them), so the empty case must say so
plainly rather than printing a table with no rows and no explanation.

A record may legitimately note the busids a device has been *seen at*
(``HistoryRecord.busids_seen``) as an observation. Nothing here matches on
it -- a record is looked up and shown by its own canonical ``id``, never by
walking ``busids_seen`` to find one, since an address is never identity
(non-negotiable 1). ``busids_seen`` is surfaced in the row purely as
history, the same way it's stored.
"""

from __future__ import annotations

import argparse
from typing import Any

import tomlkit

from .. import context
from ..common import config as config_mod
from ..common import identity
from ..common import protect as protect_mod
from ..common import result
from ..common.device import Device
from ..common.store import HistoryRecord
from . import _common


def _record_as_device(rec: HistoryRecord) -> Device:
    """A stand-in ``Device`` for name/protected lookup against a record that
    may no longer be live. Its ``busid`` is the most recently *seen* socket
    -- an observation, per the module docstring, never used to look the
    record up."""
    return Device(
        id=rec.id,
        instance_id="",
        busid=rec.busids_seen[-1] if rec.busids_seen else None,
        vid=rec.vid,
        pid=rec.pid,
        serial=rec.serial,
        description=rec.descriptions[-1] if rec.descriptions else "",
        client_ip=None,
        persisted_guid=None,
        state=rec.last_state,
        is_serial=identity.is_serial(rec.serial),
    )


def _row(
    rec: HistoryRecord,
    live_by_id: dict[str, Device],
    doc: tomlkit.TOMLDocument,
    protected: dict[str, protect_mod.ProtectedEntry],
) -> dict[str, Any]:
    live = live_by_id.get(rec.id)
    synthetic = live if live is not None else _record_as_device(rec)
    name = config_mod.find_device_name(doc, synthetic)
    is_protected, reason = protect_mod.is_protected(synthetic.vid_pid, protected)
    return {
        "id": rec.id,
        "name": name,
        "vid": rec.vid,
        "pid": rec.pid,
        "serial": rec.serial,
        "is_serial": identity.is_serial(rec.serial),
        "description": rec.descriptions[-1] if rec.descriptions else "",
        "last_state": rec.last_state,
        "currently_connected": bool(live and live.connected),
        "busids_seen": list(rec.busids_seen),
        "first_seen": rec.first_seen,
        "last_seen": rec.last_seen,
        "protected": is_protected,
        "protected_reason": reason,
    }


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    snapshot = _common.gather(info)
    doc = snapshot.config_doc if snapshot.config_doc is not None else tomlkit.document()
    protected = _common.protected(snapshot.config_doc)
    live_by_id = {dev.id: dev for dev in snapshot.devices}

    warnings = _common.collision_warnings(snapshot.devices)
    if snapshot.config_error is not None:
        warnings.append(f"config.toml ignored for name lookups: {snapshot.config_error.message}")

    records = sorted(snapshot.state.records.values(), key=lambda r: r.last_seen, reverse=True)
    rows = [_row(rec, live_by_id, doc, protected) for rec in records]
    message = None if rows else "no history recorded yet -- state.json has no device records"
    return result.ok("history", {"devices": rows, "message": message}, warnings)


def render(data: dict[str, Any]) -> str:
    if not data["devices"]:
        return data["message"]
    headers = ["ID", "NAME", "STATE", "SEEN-AT", "FIRST SEEN", "LAST SEEN"]
    lines_cells = []
    for row in data["devices"]:
        busids = ",".join(row["busids_seen"]) or "-"
        lines_cells.append(
            [
                row["id"],
                row.get("name") or "-",
                row["last_state"] + (" (connected)" if row["currently_connected"] else ""),
                busids,
                row["first_seen"],
                row["last_seen"],
            ]
        )

    widths = [len(h) for h in headers]
    for cells in lines_cells:
        for i, cell in enumerate(cells[:-1]):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells: list[str]) -> str:
        padded = [cells[i].ljust(widths[i]) for i in range(len(cells) - 1)]
        return "  ".join(padded + [cells[-1]])

    lines = [fmt(headers)]
    lines.extend(fmt(cells) for cells in lines_cells)
    return "\n".join(lines)

"""``usbipd-mapper match`` (PHASE.md task 4).

Given a device or a selector, show which config entry matches it and why:
the ``[[device]]`` and/or ``[[rule]]`` entry, in config order with first
match winning; whether that match is model-wide (``vid_pid`` only, covering
every device of that model) or serial-scoped to one unit; the device's
protected status (non-negotiable 3); and, for a device with no usable
serial, what that means for matching it durably (``common/rules.py``).

Read-only inspection -- loads leniently and reports config rejections
(non-negotiable 6). Nothing here writes anything or attaches/detaches a
device; there is no rule *engine* in this phase, only the ``[[device]]``/
``[[rule]]`` match-table lookup ``common/config.py`` already does.
"""

from __future__ import annotations

import argparse
from typing import Any

import tomlkit

from .. import context, errors
from ..common import config as config_mod
from ..common import protect as protect_mod
from ..common import result, rules as rules_mod
from ..common import selector
from ..common.device import Device, display_serial
from . import _common


def _device_summary(dev: Device) -> dict[str, Any]:
    return {
        "id": dev.id,
        "busid": dev.busid,
        "vid_pid": dev.vid_pid,
        "serial": dev.serial,
        "is_serial": dev.is_serial,
        "description": dev.description,
        "connected": dev.connected,
    }


def _entry_summary(entry: Any) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {
        "name": entry.get("name"),
        "match": dict(entry.get("match", {})),
        "model_wide": config_mod.is_model_wide(entry),
    }


def _durable_summary(dev: Device, devices: list[Device]) -> tuple[dict[str, str] | None, str | None]:
    try:
        return rules_mod.durable_match_for(dev, devices), None
    except errors.NoDurableMatchError as exc:
        return None, exc.message


def _match_row(
    dev: Device,
    doc: tomlkit.TOMLDocument,
    protected: dict[str, protect_mod.ProtectedEntry],
    devices: list[Device],
) -> dict[str, Any]:
    device_entry = config_mod.find_device_entry(doc, dev)
    rule_entry = config_mod.find_rule_entry(doc, dev)
    is_protected, reason = protect_mod.is_protected(dev.vid_pid, protected)
    durable_match, durable_refusal = _durable_summary(dev, devices)
    return {
        "device": _device_summary(dev),
        "device_match": _entry_summary(device_entry),
        "rule_match": _entry_summary(rule_entry),
        "protected": is_protected,
        "protected_reason": reason,
        "durable_match": durable_match,
        "durable_match_refusal": durable_refusal,
    }


def _model_wide_warnings(rows: list[dict[str, Any]]) -> list[str]:
    """One warning per model-wide match -- a ``vid_pid``-only entry must
    never look the same as a serial-scoped one (PHASE.md task 4, acceptance
    3)."""
    warnings: list[str] = []
    for row in rows:
        dev = row["device"]
        for kind, table in (("device_match", "device"), ("rule_match", "rule")):
            entry = row[kind]
            if entry is not None and entry["model_wide"]:
                warnings.append(
                    f"[[{table}]] {entry['name']!r} matches {dev['vid_pid']} by vid_pid alone -- it "
                    f"covers every {dev['vid_pid']} device, not just {dev['id']}"
                )
    return warnings


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    snapshot = _common.gather(info)
    doc = snapshot.config_doc if snapshot.config_doc is not None else tomlkit.document()
    protected = _common.protected(snapshot.config_doc)

    warnings = _common.collision_warnings(snapshot.devices)
    if snapshot.config_error is not None:
        warnings.append(f"config.toml ignored for matching: {snapshot.config_error.message}")

    if args.selector:
        dev = selector.resolve(args.selector, snapshot.devices, doc)
        row = _match_row(dev, doc, protected, snapshot.devices)
        warnings += _model_wide_warnings([row])
        return result.ok("match", {"device": row}, warnings)

    rows = [_match_row(dev, doc, protected, snapshot.devices) for dev in snapshot.devices if dev.connected]
    warnings += _model_wide_warnings(rows)
    return result.ok("match", {"devices": rows}, warnings)


def _match_label(entry: dict[str, Any] | None) -> str:
    if entry is None:
        return "-"
    scope = "model-wide" if entry["model_wide"] else "serial"
    return f"{entry['name']} ({scope})"


def render_table(rows: list[dict[str, Any]]) -> str:
    headers = ["BUSID", "VID:PID", "DEVICE-MATCH", "RULE-MATCH", "PROTECTED"]
    lines_cells = []
    for row in rows:
        dev = row["device"]
        lines_cells.append(
            [
                dev["busid"] or "-",
                dev["vid_pid"],
                _match_label(row["device_match"]),
                _match_label(row["rule_match"]),
                "yes" if row["protected"] else "-",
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


def render_device(row: dict[str, Any]) -> str:
    dev = row["device"]
    lines = [
        f"device {dev['busid'] or dev['id']}  {dev['vid_pid']}  "
        f"serial={display_serial(dev['serial'])}  \"{dev['description']}\""
    ]
    lines.append(f"  [[device]] match: {_match_label(row['device_match'])}")
    lines.append(f"  [[rule]] match:   {_match_label(row['rule_match'])}")
    protected_line = f"yes -- {row['protected_reason']}" if row["protected"] else "no"
    lines.append(f"  protected:        {protected_line}")
    if row["durable_match"] is not None:
        lines.append(f"  durable match:    {row['durable_match']}")
    else:
        lines.append(f"  durable match:    refused -- {row['durable_match_refusal']}")
    return "\n".join(lines)

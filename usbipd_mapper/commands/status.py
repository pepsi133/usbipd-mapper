"""Host-side ``usbipd-mapper status`` (PHASE.md task 6).

What this tool believes is attached (a lease), checked against what is
actually attached (``usbipd state``). Where the two disagree, say so —
``doctor`` already sets the precedent (enrollment drift) for reporting a
disagreement rather than smoothing it over, and this is the same idea
applied to leases.

Read-only and unelevated — one of the fixed-boundary lenient commands
(BUILD.md "Which commands are strict is a fixed boundary"), so it loads
config the same tolerant way ``list``/``doctor``/``match``/``history`` do and
never touches ``state.json``.

**Adapted, not ported whole** (BUILD.md port table): the archive's version
also reports a background daemon's liveness (a lock file), policy drift
(``host/enrollment.py``, already ``doctor``'s job here), pending enrollment,
and a per-lease dev-node column populated by a guest-side JSON envelope this
build's host `attach` never receives (host `attach` always runs the guest's
raw ``usbip attach`` over SSH — PHASE.md "Explicitly NOT in this phase" for
routing host attach through the guest client). None of that exists in this
build; what is left is exactly PHASE.md task 6's own list: the lease, its
VM, its expiry, whether the boot id still matches, and the live state.

Not the guest's own ``status`` (``commands/guest_status.py``), which lists
what the guest currently has attached; ``cli.dispatch`` picks between them by
context.
"""

from __future__ import annotations

import argparse
from typing import Any

import tomlkit

from .. import context
from ..common import config as config_mod
from ..common import leases as leases_mod
from ..common import result
from ..common import store as store_mod
from ..common.device import STATE_ATTACHED, Device
from ..host import bootid
from . import _common

# The most relevant disagreement between "we believe this is attached" and
# reality, one label per lease -- checked in this order because a boot
# mismatch explains *why* a lease looks unattached, and that explanation
# matters more than the bare fact once it is known (PHASE.md task 7: "sweep
# must not report it as expired when the truth is the host restarted" — the
# same distinction, here for display rather than for sweep's own decision).
ANOMALY_PREVIOUS_BOOT = "previous boot — host restarted since this lease was made"
ANOMALY_EXPIRED_BUT_ATTACHED = "expired but still attached — run `sweep`"
ANOMALY_NOT_ATTACHED = "not attached"


def _device_label(dev: Device | None, lease: leases_mod.Lease, doc: tomlkit.TOMLDocument | None) -> str:
    """The DEVICE column: the configured name if there is one, else the
    description, else the bare id — same precedence ``list``'s NAME column
    uses, but never blank, since this table has no other column identifying
    the thing."""
    if dev is not None:
        name = config_mod.find_device_name(doc, dev) if doc is not None else None
        if name:
            return name
        if dev.description:
            return dev.description
    return lease.id


def _anomaly(expired: bool, attached: bool, boot_matches: bool | None) -> str | None:
    if boot_matches is False and not attached:
        return ANOMALY_PREVIOUS_BOOT
    if expired and attached:
        return ANOMALY_EXPIRED_BUT_ATTACHED
    if not attached:
        return ANOMALY_NOT_ATTACHED
    return None


def _lease_row(
    lease: leases_mod.Lease,
    devices: list[Device],
    doc: tomlkit.TOMLDocument | None,
    now,
    boot_id: str | None,
) -> dict[str, Any]:
    dev = next((d for d in devices if d.id == lease.id), None)
    if dev is None and lease.busid:
        dev = next((d for d in devices if d.busid == lease.busid), None)

    attached = dev is not None and dev.state == STATE_ATTACHED and dev.client_ip is not None
    expired = leases_mod.is_expired(lease, now)
    boot_matches = None if not lease.boot_id or not boot_id else lease.boot_id == boot_id

    return {
        "id": lease.id,
        "name": _device_label(dev, lease, doc),
        # Where the device is *now*, not where it was when the lease was
        # written -- docs/MEASURED.md "Bus addressing": a reboot can renumber
        # the bus, so the recorded address can name an empty socket by the
        # time anyone reads this. `recorded_busid` keeps the original for a
        # caller that wants to see the drift.
        "busid": dev.busid if dev is not None and dev.busid else lease.busid,
        "recorded_busid": lease.busid,
        "vm": lease.vm,
        "mode": lease.mode,
        "attached_at": lease.attached_at,
        # Absolute UTC in the machine view; the "in 21h 48m" rendering is
        # built from it in `render` and never stored.
        "expires_at": lease.expires_at,
        "expires_human": leases_mod.format_remaining(lease, now),
        "boot_id": lease.boot_id,
        "boot_matches": boot_matches,
        "expired": expired,
        "attached": attached,
        # closure D5: the bind behind this lease took the device from its
        # Windows driver (`usbipd bind --force`). False for a plain share
        # and for a device that is not live.
        "forced": bool(dev is not None and dev.forced),
        "anomaly": _anomaly(expired, attached, boot_matches),
    }


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    snapshot = _common.gather(info)
    now = leases_mod.now_utc()
    boot_id = bootid.current_boot_id()

    leases = leases_mod.load(info.config_dir / store_mod.STATE_FILENAME)
    rows = [_lease_row(lease, snapshot.devices, snapshot.config_doc, now, boot_id) for lease in leases]
    rows.sort(key=lambda r: (r["busid"] or "", r["id"]))

    warnings: list[str] = []
    if boot_id is None:
        warnings.append(
            "could not read the host's LastBootUpTime — a lease from a previous boot cannot be "
            "distinguished from one whose device simply isn't attached right now"
        )
    if snapshot.config_error is not None:
        warnings.append(f"config.toml ignored for name lookups: {snapshot.config_error.message}")

    data = {"boot_id": boot_id, "leases": rows}
    return result.ok("status", data, warnings)


def render(data: dict[str, Any]) -> str:
    rows = data["leases"]
    if not rows:
        return "no leases"

    headers = ["DEVICE", "BUSID", "VM", "MODE", "EXPIRES", "STATUS"]
    cells = [
        [
            row["name"],
            row["busid"] or "-",
            row["vm"],
            row["mode"],
            row["expires_human"],
            (row["anomaly"] or "ok") + (", forced bind" if row.get("forced") else ""),
        ]
        for row in rows
    ]
    widths = [len(h) for h in headers]
    for cell_row in cells:
        for i, cell in enumerate(cell_row[:-1]):
            widths[i] = max(widths[i], len(cell))

    def fmt(values: list[str]) -> str:
        padded = [values[i].ljust(widths[i]) for i in range(len(values) - 1)]
        return "  ".join(padded + [values[-1]])

    lines = [fmt(headers)]
    lines.extend(fmt(c) for c in cells)
    return "\n".join(lines)

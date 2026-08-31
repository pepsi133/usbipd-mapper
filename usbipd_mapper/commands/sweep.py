"""``usbipd-mapper sweep [--dry-run]`` (PHASE.md task 5).

Expires due leases. Expiry is a ``usbipd detach`` — unelevated (docs/
MEASURED.md "Privilege boundary") — so this never prompts, and the device
lands back on ``Shared``: still bound, still enrolled. That is the whole
point: a lease governs the attachment, not the enrollment, and cleaning one
up must never need the UAC prompt an ``unbind`` would.

**No poll loop** (BUILD.md port table: "strip the poll-loop coupling, keep
the 1.5s recheck"). The archive exposed this as both a standalone command and
a function ``serve`` called on every poll with a device list it had already
read; there is no ``serve`` in this build, so ``sweep`` is only ever run by
hand or by a scheduler the user sets up themselves, and always reads its own
device list fresh.

Two things it deliberately does *not* trust:

- **the lease record.** A long suspend or an S4 hibernate can time out the
  USB/IP TCP connection while ``LastBootUpTime`` never changes, leaving a
  lease that looks perfectly valid over a device that is gone (docs/
  MEASURED.md "Host suspend"). So every surviving lease is verified against
  actual attachment state rather than believed.
- **a single observation.** A device is absent from ``usbipd state``
  entirely for under a second right after a ``detach``, returning as
  ``Shared`` (docs/MEASURED.md "Timing"). A sweep landing in that window
  would see every lease's device apparently vanish, so nothing is dropped as
  "gone" on one read — the check is repeated after a short pause first.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from .. import context, errors
from ..common import leases as leases_mod
from ..common import result
from ..common import store as store_mod
from ..common.device import STATE_ATTACHED, Device
from ..host import bootid, usbipd
from . import _common

# How long to wait before the confirming re-read (docs/MEASURED.md "Timing":
# the gap is "under a second"; one second past that is enough and costs a
# sweep nothing when no lease looks gone, since the re-read only happens if
# one does).
RECHECK_DELAY = 1.5

REASON_TTL = "ttl"
REASON_GONE = "gone"

_REASON_TEXT = {
    REASON_TTL: "ttl expired",
    REASON_GONE: "device is no longer attached",
}

# Why a lease that looked gone was kept anyway (PHASE.md task 7). Not a
# reason for sweeping -- the opposite -- so it rides in `note` rather than
# in `_REASON_TEXT`.
NOTE_CARRIED = "attachment ended at the host reboot; lease kept until its own expiry"


@dataclass
class SweepResult:
    swept: list[dict[str, Any]] = field(default_factory=list)
    kept: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    boot_id: str | None = None
    dry_run: bool = False
    # The subset of `kept` that would have been swept as "gone" and was
    # carried across a host reboot instead. Reported separately because
    # "your 2h lease survived the reboot un-attached" is a thing an operator
    # wants said out loud, not inferred from a lease still being in the list.
    carried: list[dict[str, Any]] = field(default_factory=list)

    def as_data(self) -> dict[str, Any]:
        return {
            "swept": self.swept,
            "kept": self.kept,
            "carried": self.carried,
            "boot_id": self.boot_id,
            "dry_run": self.dry_run,
        }


def _lease_device(lease: leases_mod.Lease, devices: list[Device]) -> Device | None:
    """The live device this lease is about.

    Canonical id first (survives a replug into another socket), busid only
    as a fallback for a lease written against a device whose id has since
    changed shape.
    """
    for dev in devices:
        if dev.id == lease.id:
            return dev
    if lease.busid:
        for dev in devices:
            if dev.busid == lease.busid:
                return dev
    return None


def _live_busid(lease: leases_mod.Lease, devices: list[Device]) -> str | None:
    """The busid the lease's device is at now, falling back to the recorded
    one when the device is not currently present to ask."""
    dev = _lease_device(lease, devices)
    return dev.busid if dev is not None and dev.busid else lease.busid


def _is_attached(lease: leases_mod.Lease, devices: list[Device]) -> bool:
    dev = _lease_device(lease, devices)
    return dev is not None and dev.state == STATE_ATTACHED and dev.client_ip is not None


def _entry(
    lease: leases_mod.Lease,
    reason: str | None,
    detached: bool | None = None,
    note: str | None = None,
    busid: str | None = None,
) -> dict[str, Any]:
    """One reported lease. ``busid`` overrides the recorded address with the
    one the device is at now -- a lease outlives renumbering, so the address
    it was written with can name an empty socket by the time anyone reads
    the report."""
    entry: dict[str, Any] = {
        "id": lease.id,
        "busid": busid or lease.busid,
        "recorded_busid": lease.busid,
        "vm": lease.vm,
        "mode": lease.mode,
        "expires_at": lease.expires_at,
    }
    if reason is not None:
        entry["reason"] = reason
        entry["reason_text"] = _REASON_TEXT.get(reason, reason)
    if detached is not None:
        entry["detached"] = detached
    if note is not None:
        entry["note"] = note
    return entry


def _default_recheck(info: context.RuntimeInfo) -> Callable[[], list[Device]]:
    def recheck() -> list[Device]:
        time.sleep(RECHECK_DELAY)
        # `live_devices`, not `refresh` -- a re-read purely to verify lease
        # state must not have the side effect of writing state.json's
        # device history, or `--dry-run` (which can still hit this path,
        # when a lease *looks* gone) would not be genuinely read-only.
        devices, _ = _common.live_devices(info)
        return devices

    return recheck


def run_sweep(
    info: context.RuntimeInfo,
    devices: list[Device],
    *,
    dry_run: bool = False,
    now: datetime | None = None,
    boot_id: str | None = None,
    recheck: Callable[[], list[Device]] | None = None,
) -> SweepResult:
    """Sweep against an already-read device list.

    ``devices`` is passed in rather than read here so a caller that already
    did a live read (``handle`` below) doesn't pay for a second one.
    ``recheck`` supplies the confirming second read (see the module
    docstring); passing ``None`` uses a real delayed re-read, and it is only
    ever called when at least one lease looks gone.
    """
    state_path = info.config_dir / store_mod.STATE_FILENAME
    leases = leases_mod.load(state_path)
    outcome = SweepResult(dry_run=dry_run)
    if not leases:
        return outcome

    moment = now or leases_mod.now_utc()
    if boot_id is None:
        boot_id = bootid.current_boot_id()
    outcome.boot_id = boot_id

    expired: list[tuple[leases_mod.Lease, str]] = []
    suspect: list[leases_mod.Lease] = []  # look un-attached; not believed on one read
    survivors: list[leases_mod.Lease] = []
    for lease in leases:
        reason = leases_mod.expiry_reason(lease, moment)
        if reason is not None:
            expired.append((lease, reason))
        elif _is_attached(lease, devices):
            survivors.append(lease)
        else:
            suspect.append(lease)

    if suspect:
        fresh = (recheck or _default_recheck(info))()
        still_suspect = []
        for lease in suspect:
            (survivors if _is_attached(lease, fresh) else still_suspect).append(lease)
        suspect = still_suspect

    if boot_id is None and suspect:
        outcome.warnings.append(
            "could not read the host's LastBootUpTime — a lease whose device isn't currently attached "
            "will be swept as gone rather than recognised as a previous-boot survivor this sweep"
        )

    # Not every un-attached lease is one whose device went away. A host
    # reboot severs all of them at once, and dropping every one made a
    # `--ttl 7d` indistinguishable from a lease that was really done
    # (PHASE.md task 7). `leases.survives_reboot` owns which leases that
    # applies to and why; here it is only the difference between "swept as
    # gone" and "kept, still un-attached, still ticking down to its own
    # expiry".
    carried: list[leases_mod.Lease] = []
    still_gone: list[leases_mod.Lease] = []
    for lease in suspect:
        (carried if leases_mod.survives_reboot(lease, boot_id) else still_gone).append(lease)
    suspect = still_gone

    exe = None
    remaining: list[leases_mod.Lease] = list(survivors) + carried
    for lease, reason in expired:
        attached = _is_attached(lease, devices)
        if not attached:
            # Already gone — the user detached it by hand, or the guest
            # rebooted. Drop the lease quietly; there is nothing to detach.
            outcome.swept.append(_entry(lease, reason, detached=False, busid=_live_busid(lease, devices)))
            continue
        if dry_run:
            outcome.swept.append(_entry(lease, reason, detached=False, busid=_live_busid(lease, devices)))
            continue
        if exe is None:
            exe = usbipd.find_usbipd_exe()
        # The lease's *recorded* busid is where the device was when the
        # lease was written, and a reboot can have renumbered the bus since
        # (docs/MEASURED.md "Bus addressing"). `_is_attached` just matched
        # this lease to a live device by canonical id, so detach the socket
        # that device is in now — detaching `lease.busid` could otherwise
        # pull a device this lease was never about.
        busid = _live_busid(lease, devices)
        try:
            usbipd.detach(exe, busid)
        except errors.UsbipdMapperError as exc:
            # Keep the lease so the next sweep retries: dropping it here
            # would leave a device attached with nothing left recording that
            # it should not be.
            outcome.warnings.append(f"{busid}: detach failed, lease kept for the next sweep — {exc.message}")
            remaining.append(lease)
            continue
        outcome.swept.append(_entry(lease, reason, detached=True, busid=busid))

    for lease in suspect:
        outcome.swept.append(_entry(lease, REASON_GONE, detached=False, busid=_live_busid(lease, devices)))

    carried_ids = {id(lease) for lease in carried}
    outcome.kept = [
        _entry(
            lease,
            None,
            note=NOTE_CARRIED if id(lease) in carried_ids else None,
            busid=_live_busid(lease, devices),
        )
        for lease in remaining
    ]
    outcome.carried = [entry for entry in outcome.kept if entry.get("note") == NOTE_CARRIED]

    if not dry_run and len(remaining) != len(leases):
        leases_mod.save(state_path, remaining)

    return outcome


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    # `live_devices`, not `refresh`: sweep's own writes are exactly the
    # lease-list rewrite `run_sweep` decides on below (skipped outright
    # under `--dry-run`), never the device-history merge `refresh` also
    # does -- that would make `--dry-run` change state.json's bytes despite
    # touching zero leases, which fails PHASE.md's "must be genuinely
    # read-only".
    devices, _ = _common.live_devices(info)
    outcome = run_sweep(info, devices, dry_run=bool(getattr(args, "dry_run", False)))
    return result.ok("sweep", outcome.as_data(), outcome.warnings)


def _carried_lines(data: dict[str, Any]) -> list[str]:
    """A lease kept across a reboot has to say so. Silence here reads
    exactly like the pre-task-7 behaviour that dropped it, and the whole
    point is that the operator can see their ``--ttl 7d`` outlived the
    restart."""
    carried = data.get("carried") or []
    if not carried:
        return []
    lines = [f"kept {len(carried)} lease(s) across the host reboot, still un-attached:"]
    for entry in carried:
        target = entry["busid"] or entry["id"]
        lines.append(f"  {target}  {entry['vm']}  {entry['mode']}  expires {entry['expires_at']}")
    return lines


def render(data: dict[str, Any]) -> str:
    swept = data["swept"]
    carried = _carried_lines(data)
    if not swept:
        kept = len(data["kept"])
        head = f"nothing to sweep ({kept} active lease(s))" if kept else "nothing to sweep"
        return "\n".join([head, *carried])
    prefix = "would sweep" if data["dry_run"] else "swept"
    lines = [f"{prefix} {len(swept)} lease(s)"]
    for entry in swept:
        target = entry["busid"] or entry["id"]
        detached = " (detached)" if entry.get("detached") else ""
        lines.append(f"  {target}  {entry['vm']}  {entry['reason_text']}{detached}")
    return "\n".join(lines + carried)

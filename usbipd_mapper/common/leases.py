"""Lease model, duration parsing and expiry (PHASE.md task 4).

A *lease* records that this tool attached a device, to which VM, when, and
optionally until when. Expiring one is a ``usbipd detach``, which needs no
elevation (docs/MEASURED.md "Privilege boundary") — so expiry never produces
a UAC prompt and the device lands back on ``Shared``, still bound, still
enrolled. Full release stays a deliberate ``release`` (phase 3).

Everything here is pure: parsing, the record shape, and the "is this lease
over?" decision. Reading live device state, detaching, and rewriting
``state.json`` belong to ``commands/sweep.py``; the host's boot id comes from
``host/bootid.py``.

Expiry is stored as an **absolute UTC instant**, never a remaining-duration
counter — a counter is wrong the moment the process stops, and the whole
point of persisting a lease is that it outlives the command that wrote it.

**Trimmed from the predecessor's version of this module** (BUILD.md's port
table: "port, minus anything the daemon needed"). The archive has two more
modes, ``until_reboot`` and ``once``, whose entire reason to exist is telling
``serve`` whether to re-attach a lease on its own after the device
reappears — by the archive's own docstring, "``once`` differs from
``until_reboot`` only in that ``serve`` never re-attaches it, which is
``serve``'s business, not this module's." There is no ``serve`` in this
build (PHASE.md "Explicitly NOT in this phase"), so that distinction has
nothing to attach to; both modes are dropped rather than shipped inert.
``permanent`` (no expiry) and ``ttl`` (an absolute clock instant) are the
only two modes v1 has any way to act on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import errors
from . import store as store_mod

MODE_PERMANENT = "permanent"
MODE_TTL = "ttl"
MODES = (MODE_PERMANENT, MODE_TTL)

_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60}
_DURATION_RE = re.compile(r"^(\d+[dhm])+$")
_DURATION_PART_RE = re.compile(r"(\d+)([dhm])")

DURATION_HINT = "use e.g. '10m', '2h', '1h30m', '7d'"


def parse_duration(text: str) -> int:
    """``"1h30m"`` -> ``5400`` seconds.

    A **bare integer is rejected on purpose**: ``--ttl 10`` is ambiguous,
    and silently guessing units here is how a device stays attached for days
    instead of minutes. So is a zero total — ``0m`` is far more likely a
    mistake than a request to detach immediately.
    """
    value = (text or "").strip()
    if not _DURATION_RE.match(value):
        raise errors.UsageError(
            f"{text!r} doesn't look like a duration — {DURATION_HINT}",
            detail={"value": text},
        )
    seconds = sum(int(n) * _UNIT_SECONDS[unit] for n, unit in _DURATION_PART_RE.findall(value))
    if seconds <= 0:
        raise errors.UsageError(
            f"{text!r} is a zero duration — a lease that expires immediately is almost certainly not what you meant",
            detail={"value": text},
        )
    return seconds


def is_duration(text: str | None) -> bool:
    """Non-raising :func:`parse_duration` — for validators that want to warn
    rather than fail (``config.validate``'s own ``ttl`` check)."""
    if not text:
        return False
    try:
        parse_duration(text)
    except errors.UsageError:
        return False
    return True


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso_utc(moment: datetime) -> str:
    """The one timestamp spelling this tool writes: UTC, second precision,
    ``Z``-suffixed — identical to ``commands/_common.now_iso()``."""
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(text: str | None) -> datetime | None:
    """Parse a timestamp this tool wrote. ``None``/unparseable -> ``None``:
    a lease record is user-editable JSON on disk, and one bad field must
    not take down a sweep of every other lease."""
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


@dataclass(frozen=True)
class Lease:
    """One attachment's lifetime, as persisted in ``state.json``'s
    ``"leases"`` list."""

    id: str
    busid: str | None
    vm: str
    mode: str
    attached_at: str
    expires_at: str | None = None
    boot_id: str | None = None

    @classmethod
    def from_dict(cls, entry: dict[str, Any]) -> "Lease":
        """Tolerant of a hand-edited or older record: missing keys default,
        unknown keys are dropped rather than raising (state.json is lenient
        by design — non-negotiable 6)."""
        return cls(
            id=entry.get("id", ""),
            busid=entry.get("busid"),
            vm=entry.get("vm", ""),
            mode=entry.get("mode") or MODE_PERMANENT,
            attached_at=entry.get("attached_at", ""),
            expires_at=entry.get("expires_at"),
            boot_id=entry.get("boot_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "busid": self.busid,
            "vm": self.vm,
            "mode": self.mode,
            "attached_at": self.attached_at,
            "expires_at": self.expires_at,
            "boot_id": self.boot_id,
        }

    @property
    def expires_dt(self) -> datetime | None:
        return parse_iso(self.expires_at)


def expiry_reason(lease: Lease, now: datetime) -> str | None:
    """``"ttl"`` once its absolute expiry has passed, else ``None``.

    Only ever ``"ttl"`` in this build — the archive's ``"reboot"`` reason
    belonged to the boot-scoped modes this module no longer has (module
    docstring). A host reboot's effect on a ``ttl`` lease is a separate
    question, :func:`survives_reboot`, deliberately not folded in here: a
    lease can be both "not yet expired by the clock" and "unattached because
    the host restarted" at the same time, and ``sweep`` needs to tell those
    apart, not collapse them into one boolean.
    """
    expires = lease.expires_dt
    if expires is not None and expires <= now:
        return "ttl"
    return None


def is_expired(lease: Lease, now: datetime) -> bool:
    return expiry_reason(lease, now) is not None


def survives_reboot(lease: Lease, boot_id: str | None) -> bool:
    """Should this lease be kept even though its device is no longer
    attached, because the host restarted?

    A reboot severs every USB/IP link at once, so at the first ``sweep``
    after one *no* lease's device is attached — treating every one of those
    as "the device went away, drop the lease" would make a fresh
    ``--ttl 7d`` and a lease that is genuinely done behave identically,
    reported the same way, in the one situation that most needs telling
    apart (PHASE.md task 7). The boot id recorded at attach time is what
    distinguishes "the device went away" from "the attachment ended because
    the machine restarted."

    Only ``ttl`` survives, deliberately: ``permanent`` has no expiry, so a
    kept-but-unattached ``permanent`` lease would sit in ``state.json``
    forever with nothing able to clear it (there is no ``serve`` to
    re-attach it and nothing else ever revisits a permanent lease). ``ttl``
    has an absolute ``expires_at``, so keeping it is bounded: it lapses on
    its own clock whether or not the device ever returns.

    A surviving lease is **not** re-attached — there is nothing in this
    build that could. It persists un-attached until it expires, and
    ``status`` shows it as attached-on-record but not live, with a boot-id
    mismatch called out, rather than pretending the mapping is still active.

    A lease that recorded no boot id (``powershell.exe`` unavailable at
    attach time), or a sweep that cannot read one now, keeps the safe
    default: it is dropped as gone rather than guessed at in the direction
    of keeping it.
    """
    if lease.mode != MODE_TTL:
        return False
    return bool(lease.boot_id) and bool(boot_id) and lease.boot_id != boot_id


def compute_expiry(mode: str, ttl: str | None, now: datetime | None = None) -> str | None:
    """The ``expires_at`` a new lease should carry. ``None`` for
    ``permanent``, the only mode in v1 whose end is not a clock instant."""
    if mode == MODE_TTL:
        if not ttl:
            raise errors.UsageError(f"mode {mode!r} needs a ttl — {DURATION_HINT}")
        reference = now or now_utc()
        return iso_utc(reference + timedelta(seconds=parse_duration(ttl)))
    return None


def remaining(lease: Lease, now: datetime) -> timedelta | None:
    expires = lease.expires_dt
    return None if expires is None else expires - now


def format_remaining(lease: Lease, now: datetime) -> str:
    """The human EXPIRES cell: ``in 21h 48m``, ``never``, ``expired``.
    ``--json`` gets the absolute timestamp instead — this rendering is
    deliberately lossy."""
    if is_expired(lease, now):
        return "expired"
    delta = remaining(lease, now)
    if delta is None:
        return "never"
    seconds = int(delta.total_seconds())
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return f"in {days}d {hours}h"
    if hours:
        return f"in {hours}h {minutes}m"
    if minutes:
        return f"in {minutes}m"
    return "in <1m"


def load(state_path: Path) -> list[Lease]:
    return [Lease.from_dict(entry) for entry in store_mod.load(state_path).leases]


def save(state_path: Path, leases: list[Lease]) -> None:
    """Rewrite only the ``"leases"`` list, through ``store.save``'s
    read-modify-write — history and ``pending_enrollment`` are round-tripped
    untouched, since they're read off the same :class:`store_mod.StateDoc`
    this only overwrites one field of."""
    doc = store_mod.load(state_path)
    doc.leases = [lease.to_dict() for lease in leases]
    store_mod.save(state_path, doc)


def replace(leases: list[Lease], new: Lease) -> list[Lease]:
    """``new``, plus every lease that isn't about the same device — one
    device holds at most one lease, and re-attaching replaces rather than
    accumulates."""
    return [lease for lease in leases if lease.id != new.id] + [new]


def remove(leases: list[Lease], dev_id: str) -> list[Lease]:
    """Every lease that isn't about ``dev_id`` (closure D3). ``release``
    ends the attachment a lease describes, so the lease goes with it --
    the counterpart of :func:`replace` on the way out."""
    return [lease for lease in leases if lease.id != dev_id]

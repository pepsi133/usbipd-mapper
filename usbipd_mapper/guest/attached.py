"""``~/.config/usbipd-mapper/attached.json`` — this tool's own record of
which local vhci port holds which host busid (PHASE.md task 3, "Track the
port↔busid mapping yourself. Do not parse it as truth").

**Not a port of the predecessor's module of the same name.** PHASE.md marks
that one never-port: "known-broken monotonic accumulator (five entries
recorded against zero kernel imports)". It wrote an entry on ``attach`` and
only ever removed one on a *successful* ``detach`` through this tool — so
anything that drops the kernel's vhci import out of band (a guest reboot:
docs/MEASURED.md "Guest side" says the link severs cleanly, but says nothing
about the local bookkeeping file, which just survives on disk unchanged) left
a stale entry forever. The file only ever grew.

The fix is :func:`reconcile`: before ``attach``/``detach``/``status`` trust
what's on disk, check every entry against the kernel's own sysfs view
(``guest.sysfs.device_present`` — kind-agnostic, so it works for any USB
device class, not just the serial-ish ones this tool's test devices happen to
be) and drop what the kernel no longer has. Deliberately not ``usbip port``
(docs/MEASURED.md: "unreliable — under-reports and over-reports") and
deliberately not "does it have a ``tty``/``net`` node" (``guest.sysfs.
find_dev_nodes``): a device with neither — mass storage, HID, anything not
serial-shaped — would look "gone" by that test while still genuinely
attached. sysfs device presence, independent of node kind, is the one signal
that's both trustworthy and general.

Reconciliation runs on every read that matters and persists what it found —
so the file self-heals instead of accumulating.

**PHASE 5 task 2 — the symmetric case.** This file is written only by
``guest_attach``, so a device the *host* attached (or anything else that
called ``usbip attach`` on this guest) never gets an entry here — and
``guest_detach`` resolves its target through this same cache, so such a
device could not be detached from the guest at all. :func:`reconcile`'s
``imported`` parameter closes this: it adopts every currently-imported
device the kernel has that no entry claims, keyed the same way a
guest-attached entry would be. The adopted entry's ``busid`` (the *host's*
busid) is ``None`` — the guest genuinely cannot learn it for an import it
did not create; ``usbip port``'s own output says as much for such a device
("unknown host, remote port and remote busid"). The local ``port`` is real,
read from the trusted ``Port NN:`` header (``guest.usbip.
imported_local_busids``), so an adopted entry is fully detachable the same
way a tracked one is — detach only ever needs ``port``, never ``busid``.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ..common import identity
from . import sysfs, usbip

ATTACHED_FILENAME = "attached.json"


@dataclass
class AttachedEntry:
    id: str  # canonical id (common.identity.canonical_id), keyed the same as the host
    busid: str | None  # the HOST's busid, e.g. "3-3" -- None for an adopted entry (see module docstring)
    vid: str
    pid: str
    serial: str | None
    port: str  # local vhci port, e.g. "00" — what `usbip detach -p` needs
    attached_at: str


def load(path: Path) -> dict[str, AttachedEntry]:
    """Missing file → nothing attached (yet), not an error. Raw load, no
    kernel reconciliation — see :func:`reconcile` for that, kept separate so
    this stays a pure, easily-tested read."""
    if not path.exists():
        return {}
    raw = json.loads(path.read_text())
    entries = raw.get("attached", []) if isinstance(raw, dict) else raw
    return {e["id"]: AttachedEntry(**e) for e in entries}


def save(path: Path, entries: dict[str, AttachedEntry]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # D17: an adopted entry has busid None, which does not compare with a
    # str or with another None. Tracked entries sort first by busid,
    # adopted entries last by port.
    ordered = sorted(entries.values(), key=lambda e: (e.busid is None, e.busid or "", e.port))
    payload = {"attached": [asdict(e) for e in ordered]}
    tmp_path = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2))
    os.replace(tmp_path, path)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def reconcile(
    entries: dict[str, AttachedEntry],
    present: Callable[[str, str, str | None], bool],
    imported: Callable[[], dict[str, tuple[str, str, str | None]]] | None = None,
) -> tuple[dict[str, AttachedEntry], list[AttachedEntry], list[AttachedEntry]]:
    """Split ``entries`` into ``(kept, stale, adopted)``.

    ``present`` (normally ``guest.sysfs.device_present``) and ``imported``
    (normally :func:`live_imports`) are both pure-callable seams so this
    policy is testable with fakes rather than real sysfs/``usbip port``.

    ``stale`` is every entry the kernel no longer has a matching device for
    at all — this tool's bookkeeping caught up with reality, not a detach
    that happened through this tool.

    ``adopted`` (module docstring, task 2) is every currently-imported
    device ``imported()`` reports on a port no *kept* entry already claims —
    something else attached it, and this call is the first time this tool's
    own bookkeeping has seen it. Skipped entirely when ``imported`` is
    ``None`` (always empty in that case), so existing callers that only care
    about the drop half keep working unchanged.

    A caller that mutates the file (attach/detach/status) should
    :func:`save` ``kept`` (which already includes ``adopted``) back and warn
    about both halves, so the file reflects what it just reconciled rather
    than silently drifting further from it on the next read.
    """
    kept: dict[str, AttachedEntry] = {}
    stale: list[AttachedEntry] = []
    for dev_id, entry in entries.items():
        if present(entry.vid, entry.pid, entry.serial):
            kept[dev_id] = entry
        else:
            stale.append(entry)

    adopted: list[AttachedEntry] = []
    if imported is not None:
        known_ports = {entry.port for entry in kept.values()}
        for port, (vid, pid, serial) in imported().items():
            if port in known_ports:
                continue
            # `busid=port`: a fallback-identity socket for *this session's*
            # dict key only, when the device has no discriminating serial —
            # never persisted as durable host-side identity (that rule is
            # about config.toml, non-negotiable 1). A device with a real
            # serial ignores this and keys the same way a guest-attached
            # entry for the same unit would.
            dev_id = identity.canonical_id(vid, pid, serial, busid=port)
            if dev_id in kept:
                continue
            entry = AttachedEntry(
                id=dev_id, busid=None, vid=vid, pid=pid, serial=serial, port=port, attached_at=_now_iso()
            )
            kept[dev_id] = entry
            adopted.append(entry)

    return kept, stale, adopted


def live_imports() -> dict[str, tuple[str, str, str | None]]:
    """``{port: (vid, pid, serial)}`` for every vhci import the kernel
    currently has, independent of what this tool ever recorded — the
    ``imported`` argument :func:`reconcile` expects.

    Bridges ``usbip.imported_local_busids`` (trusted: the ``Port NN:``
    header and the local-busid pointer beneath it) to
    ``sysfs.device_at`` (trusted: reads vid/pid/serial straight from that
    busid's own sysfs attributes) — never the device-identity text
    ``usbip port`` prints itself, which docs/MEASURED.md calls unreliable.
    Kept separate from :func:`reconcile` so that function stays pure and
    testable with fakes; this is the one live, non-pure edge, matching how
    callers already pass ``sysfs.device_present`` in for ``present``.
    """
    out: dict[str, tuple[str, str, str | None]] = {}
    for port, local_busid in usbip.imported_local_busids().items():
        info = sysfs.device_at(local_busid)
        if info is not None:
            out[port] = info
    return out

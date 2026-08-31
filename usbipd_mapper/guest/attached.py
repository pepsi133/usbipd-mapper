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
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

ATTACHED_FILENAME = "attached.json"


@dataclass
class AttachedEntry:
    id: str  # canonical id (common.identity.canonical_id), keyed the same as the host
    busid: str  # the HOST's busid, e.g. "3-3" — what `usbip attach -b` took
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
    payload = {"attached": [asdict(e) for e in sorted(entries.values(), key=lambda e: e.busid)]}
    tmp_path = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2))
    os.replace(tmp_path, path)


def reconcile(
    entries: dict[str, AttachedEntry],
    present: Callable[[str, str, str | None], bool],
) -> tuple[dict[str, AttachedEntry], list[AttachedEntry]]:
    """Split ``entries`` into ``(kept, stale)`` against ``present`` (normally
    ``guest.sysfs.device_present``), a pure function so this policy is
    testable with a fake presence check rather than real sysfs.

    ``stale`` is every entry the kernel no longer has a matching device for
    at all — this tool's bookkeeping caught up with reality, not a detach
    that happened through this tool. A caller that mutates the file (attach/
    detach/status) should :func:`save` the ``kept`` half back and warn about
    ``stale``, so the file reflects what it just reconciled rather than
    silently drifting further from it on the next read.
    """
    kept: dict[str, AttachedEntry] = {}
    stale: list[AttachedEntry] = []
    for dev_id, entry in entries.items():
        if present(entry.vid, entry.pid, entry.serial):
            kept[dev_id] = entry
        else:
            stale.append(entry)
    return kept, stale

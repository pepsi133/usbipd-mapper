"""``state.json`` load/save and history merge (non-negotiable 6).

Keyed on the canonical id — schema 2. Schema 1 (no ``"schema"`` key at all)
was keyed on the raw ``InstanceId``; :func:`load` migrates it forward rather
than silently discarding history the first time this runs against an old
file.

``state.json`` is a machine record, not human intent, and this build inherits
one written by a predecessor that models fields this build does not know
about (LOCAL.md). So every unknown key — at the top level and on each device
record — is round-tripped losslessly: :class:`StateDoc.extra` and
:class:`HistoryRecord.extra` capture whatever :func:`load` doesn't recognise,
and :func:`save` writes it straight back out. This is never
parse-and-reserialise: a caller that touches nothing still gets back
byte-equivalent unknown data, and only the fields this build actually
models can change.

Atomic replace matters for real here: a WSL write must not tear a file a
Windows process is reading, or vice versa (both resolve to the same
directory — see context.py).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import errors
from . import identity
from .device import Device, parse_instance_id

STATE_FILENAME = "state.json"
MAX_HISTORY = 500
STATE_SCHEMA_VERSION = 2
PENDING_KEY = "pending_enrollment"

_TOP_LEVEL_KEYS = frozenset({"schema", "devices", "leases", PENDING_KEY})


@dataclass
class HistoryRecord:
    id: str
    first_seen: str
    last_seen: str
    descriptions: list[str] = field(default_factory=list)
    busids_seen: list[str] = field(default_factory=list)
    # Deliberate: a record loaded without this key (or `last_state` below)
    # gets an affirmative default here rather than staying unset. No unknown
    # data is lost by it -- `from_dict`/`to_dict` round-trip `extra`
    # losslessly regardless -- this only ever affects a *known* field this
    # build itself omitted when it last wrote the record. Not a bug.
    connected: bool = False
    # The most recently observed four-state value. Needed so a record for a
    # device usbipd no longer reports at all (unbound + unplugged) still has
    # a state to show, without guessing — it's just the last one seen.
    last_state: str = "NotShared"
    # Kept directly rather than re-derived from `id`, since `id` is the
    # canonical id (a serial_key or a busid-keyed fallback) and is not
    # parseable as a Windows InstanceId the way a schema-1 id was.
    vid: str = ""
    pid: str = ""
    serial: str | None = None
    # The AutoBind policy rule's GUID this record's device was enrolled
    # under, if any. `None` for a device never enrolled by this tool, or
    # enrolled before this field existed.
    policy_guid: str | None = None
    # Every key this record carried on disk that the fields above don't
    # model — preserved verbatim across a load/save round trip.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    _KNOWN_FIELDS = (
        "id",
        "first_seen",
        "last_seen",
        "descriptions",
        "busids_seen",
        "connected",
        "last_state",
        "vid",
        "pid",
        "serial",
        "policy_guid",
    )

    # Fields with no dataclass default -- absent, `HistoryRecord(**known)`
    # raises a bare `TypeError` naming a Python constructor, not a
    # `state.json` record. `from_dict` turns that into a `StateError`
    # naming the file and the record instead (phase 0.1 task 5).
    _REQUIRED_FIELDS = ("id", "first_seen", "last_seen")

    @classmethod
    def from_dict(cls, raw: dict[str, Any], path: Path) -> "HistoryRecord":
        known = {k: v for k, v in raw.items() if k in cls._KNOWN_FIELDS}
        extra = {k: v for k, v in raw.items() if k not in cls._KNOWN_FIELDS}
        missing = [f for f in cls._REQUIRED_FIELDS if f not in known]
        if missing:
            raise errors.StateError(
                f"{path}: record {raw.get('id', '<missing id>')!r} is missing required field(s) "
                f"{', '.join(missing)} -- hand-edited, or written by an incompatible version.",
                detail={"file": str(path), "record_id": raw.get("id"), "missing": missing},
            )
        return cls(**known, extra=extra)

    def to_dict(self) -> dict[str, Any]:
        known = {name: getattr(self, name) for name in self._KNOWN_FIELDS}
        return {**self.extra, **known}


@dataclass
class StateDoc:
    """The whole of ``state.json``, read-modify-write with nothing dropped."""

    records: dict[str, HistoryRecord] = field(default_factory=dict)
    leases: list[Any] = field(default_factory=list)
    pending: list[Any] = field(default_factory=list)
    # Every top-level key this file carried that isn't schema/devices/leases/
    # pending_enrollment — preserved verbatim across a load/save round trip.
    extra: dict[str, Any] = field(default_factory=dict)


def load(path: Path) -> StateDoc:
    """Load ``state.json``; a missing file is empty history, not an error
    (first run on this machine)."""
    if not path.exists():
        return StateDoc()

    raw = json.loads(path.read_text())
    if isinstance(raw, list):
        # Schema 1: a bare array of device records, no wrapper object at all.
        schema, devices_raw, leases, pending, extra = 1, raw, [], [], {}
    else:
        schema = raw.get("schema", 1)
        devices_raw = raw.get("devices", [])
        leases = raw.get("leases", [])
        pending = raw.get(PENDING_KEY, [])
        extra = {k: v for k, v in raw.items() if k not in _TOP_LEVEL_KEYS}

    # Keyed off the record's own validated `id`, not `d["id"]` up front --
    # a record missing `id` entirely must still reach `from_dict` and raise
    # `StateError`, not a bare `KeyError` one line earlier.
    records = {}
    for d in devices_raw:
        rec = HistoryRecord.from_dict(d, path)
        records[rec.id] = rec
    if schema < STATE_SCHEMA_VERSION:
        records = _migrate_v1_to_v2(records)

    return StateDoc(records=records, leases=leases, pending=pending, extra=extra)


def save(path: Path, doc: StateDoc) -> None:
    """Write ``state.json`` via temp-file + ``os.replace`` (atomic on both
    NTFS and the Linux filesystems in play).

    Every record's :attr:`HistoryRecord.extra` and the document's own
    :attr:`StateDoc.extra` are written back unchanged, so a field this
    version of the tool doesn't model survives a save it didn't originate.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": STATE_SCHEMA_VERSION,
        "devices": [r.to_dict() for r in sorted(doc.records.values(), key=lambda r: r.id)],
        "leases": doc.leases,
        PENDING_KEY: doc.pending,
        **doc.extra,
    }
    tmp_path = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2))
    os.replace(tmp_path, path)


def _migrate_v1_to_v2(records: dict[str, HistoryRecord]) -> dict[str, HistoryRecord]:
    """Re-key schema-1 records (``id`` = raw InstanceId) onto the canonical
    id. The InstanceId itself still parses (schema 1 never stripped it), and
    the most recent busid — if any were ever seen — stands in for the live
    busid ``canonical_id`` normally uses.

    Two old records can collapse onto the same new id (e.g. two devices that
    both matched a factory-default serial) — merged rather than letting the
    second clobber the first in a dict comprehension.
    """
    migrated: dict[str, HistoryRecord] = {}
    for rec in records.values():
        vid, pid, serial = parse_instance_id(rec.id)
        busid = rec.busids_seen[-1] if rec.busids_seen else None
        rec.id = identity.canonical_id(vid, pid, serial, busid)
        rec.vid, rec.pid, rec.serial = vid, pid, serial
        existing = migrated.get(rec.id)
        migrated[rec.id] = _merge_records(existing, rec) if existing else rec
    return migrated


def _merge_records(a: HistoryRecord, b: HistoryRecord) -> HistoryRecord:
    newer, older = (a, b) if a.last_seen >= b.last_seen else (b, a)
    return HistoryRecord(
        id=newer.id,
        first_seen=min(a.first_seen, b.first_seen),
        last_seen=newer.last_seen,
        descriptions=list(dict.fromkeys(older.descriptions + newer.descriptions)),
        busids_seen=list(dict.fromkeys(older.busids_seen + newer.busids_seen)),
        connected=a.connected or b.connected,
        last_state=newer.last_state,
        vid=newer.vid,
        pid=newer.pid,
        serial=newer.serial,
        policy_guid=newer.policy_guid,
        extra={**older.extra, **newer.extra},
    )


def update(
    records: dict[str, HistoryRecord],
    devices: list[Device],
    now_iso: str,
) -> dict[str, HistoryRecord]:
    """Merge a fresh ``usbipd state`` read into history.

    Append-only for ``first_seen`` and the ``descriptions``/``busids_seen``
    sets. Every device this run touches gets ``last_seen``/``connected``/
    ``last_state`` refreshed; every record this run did *not* see (usbipd no
    longer reports it at all) just has ``connected`` flipped off — its
    ``last_seen`` stays where it was.
    """
    seen_ids = set()
    for dev in devices:
        seen_ids.add(dev.id)
        rec = records.get(dev.id)
        if rec is None:
            rec = HistoryRecord(
                id=dev.id,
                first_seen=now_iso,
                last_seen=now_iso,
                descriptions=[dev.description] if dev.description else [],
                busids_seen=[dev.busid] if dev.busid else [],
                connected=dev.connected,
                last_state=dev.state,
                vid=dev.vid,
                pid=dev.pid,
                serial=dev.serial,
            )
        else:
            rec.last_seen = now_iso
            rec.connected = dev.connected
            rec.last_state = dev.state
            rec.vid, rec.pid, rec.serial = dev.vid, dev.pid, dev.serial
            if dev.description and dev.description not in rec.descriptions:
                rec.descriptions.append(dev.description)
            if dev.busid and dev.busid not in rec.busids_seen:
                rec.busids_seen.append(dev.busid)
        records[dev.id] = rec

    for dev_id, rec in records.items():
        if dev_id not in seen_ids:
            rec.connected = False

    return _evict(records)


def _evict(records: dict[str, HistoryRecord]) -> dict[str, HistoryRecord]:
    """Cap at MAX_HISTORY, evicting oldest ``last_seen`` first."""
    if len(records) <= MAX_HISTORY:
        return records
    excess = len(records) - MAX_HISTORY
    oldest = sorted(records.values(), key=lambda r: r.last_seen)[:excess]
    for rec in oldest:
        del records[rec.id]
    return records

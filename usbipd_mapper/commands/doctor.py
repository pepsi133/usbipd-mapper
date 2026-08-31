"""``usbipd-mapper doctor`` (PHASE.md 0.8) — inventory and drift, read-only.

The substance of phase 0: cross-reference four sources — live devices,
``usbipd policy list``, the inherited ``state.json`` records, and any leases
in it — and classify every one of them as exactly one of :data:`CONSISTENT`,
:data:`DRIFTED_MISMATCH`, :data:`DRIFTED_VACANT`, :data:`FOREIGN`, or
:data:`ORPHANED_RECORD`.

Both drift variants matter for the same reason: an AutoBind policy is keyed
on a busid, not a device (docs/MEASURED.md "Bus addressing"), so a reboot
that renumbers the bus can hand a stale enrollment to a device nobody chose
— and an ``Allowed`` device skips this tool's own enrollment/attach checks
entirely (non-negotiable 3). ``doctor`` is how that shows up before anything
is attached.
"""

from __future__ import annotations

import argparse
import platform
from typing import Any

from .. import context, errors
from ..common import result
from ..common.device import STATE_NOT_SHARED, Device
from ..common.store import HistoryRecord
from ..host import policy as policy_mod
from . import _common

CONSISTENT = "consistent"
DRIFTED_MISMATCH = "drifted/mismatch"
DRIFTED_VACANT = "drifted/vacant"
FOREIGN = "foreign"
ORPHANED_RECORD = "orphaned_record"


def _describe(dev_id: str, description: str | None) -> str:
    return f"{dev_id} ({description})" if description else dev_id


def _record_for_guid(records: dict[str, HistoryRecord], guid: str) -> HistoryRecord | None:
    """The history record claiming ``guid``. GUIDs are unique per rule, so at
    most one record can, and a linear scan needs no index at this scale."""
    lowered = guid.lower()
    for rec in records.values():
        if rec.policy_guid and rec.policy_guid.lower() == lowered:
            return rec
    return None


def _lease_for(leases: list[Any], dev_id: str) -> dict[str, Any] | None:
    """The raw lease entry for ``dev_id``, if any — surfaced as-is. Full
    lease semantics (expiry, boot-scoping) belong to a later phase; here a
    lease is just cross-referenced evidence for the record it attaches to."""
    for entry in leases:
        if isinstance(entry, dict) and entry.get("id") == dev_id:
            return entry
    return None


def classify(
    devices: list[Device],
    records: dict[str, HistoryRecord],
    policy_text: str,
    leases: list[Any],
) -> list[dict[str, Any]]:
    """Every policy rule and every ``state.json`` record, classified.

    Walks policy rules first — each one is either matched to the
    ``state.json`` record that claims its GUID (consistent/mismatch/vacant)
    or has no claimant at all (foreign). Whatever's left in ``records``
    afterward is either still live under a policy the rule loop somehow
    didn't attribute to it (rare; folded into consistent) or genuinely
    orphaned: no live device, no policy.
    """
    live_by_busid = {dev.busid: dev for dev in devices if dev.busid}
    live_by_id = {dev.id: dev for dev in devices if dev.busid}
    entries: list[dict[str, Any]] = []
    handled_record_ids: set[str] = set()

    for rule in policy_mod.parse(policy_text):
        if rule.busid is None:
            # A --hardware-id rule covers a whole model. This tool's own
            # policy.add_args never emits one (only --busid), so any such
            # rule found live was created outside this tool -- foreign by
            # definition, whatever it matches.
            entries.append(
                {
                    "category": FOREIGN,
                    "guid": rule.guid,
                    "busid": None,
                    "vid_pid": rule.vid_pid,
                    "message": (
                        f"policy {rule.guid} allows every device matching {rule.vid_pid} "
                        "(a --hardware-id rule) and was not created by this tool. Remove it with "
                        f"`usbipd policy remove --guid {rule.guid}` directly, or narrow it once "
                        "enroll supports adopting a hardware-id rule."
                    ),
                }
            )
            continue

        occupant = live_by_busid.get(rule.busid)
        rec = _record_for_guid(records, rule.guid)

        if rec is None:
            entries.append(
                {
                    "category": FOREIGN,
                    "guid": rule.guid,
                    "busid": rule.busid,
                    "occupant_id": occupant.id if occupant else None,
                    "occupant_description": (occupant.description or None) if occupant else None,
                    "message": (
                        f"busid {rule.busid} is Allowed/Shared by policy {rule.guid}, which no "
                        "state.json record claims -- bound or shared outside this tool. Run "
                        f"`usbipd-mapper enroll {rule.busid}` to adopt it once enroll is built, or "
                        f"`usbipd policy remove --guid {rule.guid}` to drop it now."
                    ),
                }
            )
            continue

        handled_record_ids.add(rec.id)
        enrolled_desc = rec.descriptions[-1] if rec.descriptions else None

        if occupant is None:
            # The device the policy was created for may still be live, just
            # at a different busid than the policy is pinned to (a reboot
            # renumbers busids, not bindings -- docs/MEASURED.md "Bus
            # addressing"). `release` resolves its selector against live
            # devices, so pointing the remedy at the *vacant* busid would
            # hand back a command that fails with "no device matches";
            # naming where the device actually is now is the working fix.
            enrolled_now = live_by_id.get(rec.id)
            if enrolled_now is not None:
                remedy = (
                    f"Run `usbipd-mapper release {enrolled_now.busid}` once release is built -- the "
                    "device the policy was created for moved there, and release follows the device, "
                    "not the socket."
                )
            else:
                remedy = (
                    "The device it was created for is not plugged in, so there is nothing to release "
                    f"against yet; plug it back in and run `usbipd-mapper release {rec.id}` once "
                    "release is built."
                )
            entries.append(
                {
                    "category": DRIFTED_VACANT,
                    "guid": rule.guid,
                    "busid": rule.busid,
                    "enrolled_id": rec.id,
                    "enrolled_description": enrolled_desc,
                    "enrolled_busid": enrolled_now.busid if enrolled_now else None,
                    "lease": _lease_for(leases, rec.id),
                    "message": (
                        f"policy {rule.guid} was created for {_describe(rec.id, enrolled_desc)}, and "
                        f"busid {rule.busid} is now empty -- the enrollment guards the socket, so "
                        f"whatever is plugged in there next inherits it. {remedy}"
                    ),
                }
            )
        elif occupant.id == rec.id:
            entries.append(
                {
                    "category": CONSISTENT,
                    "guid": rule.guid,
                    "busid": rule.busid,
                    "id": rec.id,
                    "description": enrolled_desc,
                    "lease": _lease_for(leases, rec.id),
                }
            )
        else:
            entries.append(
                {
                    "category": DRIFTED_MISMATCH,
                    "guid": rule.guid,
                    "busid": rule.busid,
                    "enrolled_id": rec.id,
                    "enrolled_description": enrolled_desc,
                    "occupant_id": occupant.id,
                    "occupant_description": occupant.description or None,
                    "lease": _lease_for(leases, occupant.id),
                    "message": (
                        f"policy {rule.guid} was created for {_describe(rec.id, enrolled_desc)}, but "
                        f"busid {rule.busid} now holds "
                        f"{_describe(occupant.id, occupant.description or None)} -- a reboot can "
                        "renumber the bus underneath a busid-keyed policy (docs/MEASURED.md 'Bus "
                        f"addressing'). Run `usbipd-mapper release {rule.busid}` to drop the stale "
                        f"policy, or `usbipd-mapper enroll {rule.busid}` to enroll what is there now, "
                        "once those commands are built."
                    ),
                }
            )

    for rec_id, rec in sorted(records.items()):
        if rec_id in handled_record_ids:
            continue
        live_dev = live_by_id.get(rec_id)
        if live_dev is not None and live_dev.state != STATE_NOT_SHARED:
            # Live and exposed, but the rule loop above didn't attribute it
            # to this record -- e.g. a stale policy_guid that no longer
            # appears in the current policy list while some other rule now
            # covers the same busid. Rare; folded into consistent rather
            # than inventing a sixth category for it.
            entries.append(
                {
                    "category": CONSISTENT,
                    "guid": None,
                    "busid": live_dev.busid,
                    "id": rec_id,
                    "description": rec.descriptions[-1] if rec.descriptions else None,
                    "lease": _lease_for(leases, rec_id),
                }
            )
            continue
        description = rec.descriptions[-1] if rec.descriptions else None
        entries.append(
            {
                "category": ORPHANED_RECORD,
                "id": rec_id,
                "description": description,
                "last_seen": rec.last_seen,
                "lease": _lease_for(leases, rec_id),
                "message": (
                    f"state.json remembers {_describe(rec_id, description)}, but it is not currently "
                    "plugged in and no policy covers it. No action needed -- it will age out of "
                    "history on its own, or remove it by hand from state.json."
                ),
            }
        )

    return entries


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    data: dict[str, Any] = {
        "context": info.context.value,
        "config_dir": str(info.config_dir),
        "config_dir_exists": info.config_dir.exists(),
        "python": platform.python_version(),
        "platform": platform.platform(),
    }

    try:
        snapshot = _common.gather(info)
    except errors.UsbipdMapperError as exc:
        # doctor is the command you run *because* something is wrong, so a
        # failure here is recorded, never allowed to take the rest of the
        # report down with it.
        data["inventory"] = {"ok": False, "error": exc.message, "entries": []}
        data["config"] = {"ok": True, "rejected": []}
        return result.ok("doctor", data)

    entries = classify(snapshot.devices, snapshot.state.records, snapshot.policy_text, snapshot.state.leases)
    data["inventory"] = {"ok": True, "error": None, "entries": entries}
    if snapshot.config_error is not None:
        data["config"] = {"ok": False, "rejected": snapshot.config_error.detail.get("violations", [])}
    else:
        data["config"] = {"ok": True, "rejected": []}

    return result.ok("doctor", data)


def render(data: dict[str, Any]) -> str:
    lines = [
        f"context:    {data['context']}",
        f"config dir: {data['config_dir']} ({'exists' if data['config_dir_exists'] else 'missing'})",
        f"python:     {data['python']}",
        f"platform:   {data['platform']}",
        "",
    ]

    config = data["config"]
    if config["ok"]:
        lines.append("[OK  ] config.toml has no unsupported values")
    else:
        for violation in config["rejected"]:
            lines.append(f"[FAIL] config.toml [[{violation['table']}]] {violation['key']}: {violation['message']}")
    lines.append("")

    inventory = data["inventory"]
    if not inventory["ok"]:
        lines.append(f"[FAIL] inventory check  ({inventory['error']})")
    elif not inventory["entries"]:
        lines.append("[OK  ] nothing enrolled, bound, or recorded on this host")
    else:
        for entry in inventory["entries"]:
            category = entry["category"]
            if category == CONSISTENT:
                where = entry.get("busid") or entry["id"]
                lines.append(f"[OK  ] {where}  consistent: {_describe(entry['id'], entry.get('description'))}")
            else:
                lines.append(f"[WARN] {category}: {entry['message']}")

    return "\n".join(lines)

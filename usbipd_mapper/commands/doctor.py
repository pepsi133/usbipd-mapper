"""``usbipd-mapper doctor`` (PHASE.md 0.8) — inventory and drift, read-only.

The substance of phase 0: cross-reference four sources — live devices,
``usbipd policy list``, the inherited ``state.json`` records, and any leases
in it — and classify every one of them as exactly one of :data:`CONSISTENT`,
:data:`DRIFTED_MISMATCH`, :data:`DRIFTED_VACANT`, :data:`FOREIGN`,
:data:`UNMANAGED_EXPOSED`, or :data:`ORPHANED_RECORD`.

The scan's real axis is exposure, not belief (phase 0.1 tasks 1-2): a live
device that is not ``NotShared`` is reachable by a guest regardless of
whether this tool currently has a policy or a record for it, so every live,
non-``NotShared`` device ends up attributed to exactly one entry above —
never silently folded into ``consistent`` for lack of a better bucket, and
never dropped because neither the policy loop nor the record loop happened
to walk over it.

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
from . import guest_doctor

CONSISTENT = "consistent"
DRIFTED_MISMATCH = "drifted/mismatch"
DRIFTED_VACANT = "drifted/vacant"
FOREIGN = "foreign"
UNMANAGED_EXPOSED = "unmanaged/exposed"
ORPHANED_RECORD = "orphaned_record"
PRESENT_UNENROLLED = "present/unenrolled"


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


def _unmanaged_exposed_entry(
    dev_id: str, busid: str, state: str, description: str | None, leases: list[Any]
) -> dict[str, Any]:
    """Task 1: live, exposed, and this tool has a record of it -- but no
    policy rule governs the socket right now. Ordinary cause: this tool
    enrolled it, then someone ran `usbipd policy remove --guid ...` outside
    the tool (or the policy that governed it moved to a different busid
    entirely, leaving this one behind -- see the device-scan pass in
    :func:`classify`). The bind persists; nothing governs it any more.
    `consistent` per PHASE.md 0.8 requires a policy, so this is never that
    -- and it is not `foreign` either, since a record *does* claim it (see
    docs/IMPLEMENTATION-NOTES.md for the call)."""
    return {
        "category": UNMANAGED_EXPOSED,
        "guid": None,
        "busid": busid,
        "id": dev_id,
        "description": description,
        "lease": _lease_for(leases, dev_id),
        "message": (
            f"{_describe(dev_id, description)} is {state} at busid {busid} -- reachable by any guest "
            "that can talk to this host's usbipd -- but no policy currently governs that socket. This "
            "tool has a record of enrolling it, so the policy was most likely removed with `usbipd "
            f"policy remove` outside this tool, or moved to cover a different socket. Run "
            f"`usbipd-mapper enroll {busid}` to re-govern it, or "
            f"`usbipd unbind --busid {busid}` to withdraw it yourself."
        ),
    }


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
    didn't attribute to it (rare; folded into consistent), live with no
    policy governing it at all (``unmanaged/exposed`` -- task 1), or
    genuinely orphaned: no live device, no policy. A final pass over every
    live device catches what neither loop above ever had a reason to look
    at: bound or shared entirely outside this tool, with no policy and no
    record (``foreign`` -- task 2).
    """
    live_by_busid = {dev.busid: dev for dev in devices if dev.busid}
    live_by_id = {dev.id: dev for dev in devices if dev.busid}
    entries: list[dict[str, Any]] = []
    handled_record_ids: set[str] = set()
    # Every busid already attributed to an entry above, and every vid_pid
    # covered by a --hardware-id rule (which attributes by model, not
    # socket) -- the record-loop and live-device passes below use this to
    # tell "already accounted for" from "nothing governs this" without
    # re-deriving it.
    reported_busids: set[str] = set()
    hw_covered_vid_pids: set[str] = set()

    for rule in policy_mod.parse(policy_text):
        if rule.busid is None:
            # A --hardware-id rule covers a whole model. This tool's own
            # policy.add_args never emits one (only --busid), so any such
            # rule found live was created outside this tool -- foreign by
            # definition, whatever it matches.
            hw_covered_vid_pids.add(rule.vid_pid)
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

        reported_busids.add(rule.busid)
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
                        f"`usbipd-mapper enroll {rule.busid}` to adopt it, or "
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
                    f"Run `usbipd-mapper release {enrolled_now.busid}` -- the device the policy was "
                    "created for moved there, and release follows the device, not the socket."
                )
            else:
                remedy = (
                    "The device it was created for is not plugged in, so there is nothing to release "
                    f"against; plug it back in and run `usbipd-mapper release {rec.id}`."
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
                    # closure D5: `bind --force` behind this enrollment.
                    "forced": occupant.forced,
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
                        f"policy, or `usbipd-mapper enroll {rule.busid}` to enroll what is there now."
                    ),
                }
            )

    for rec_id, rec in sorted(records.items()):
        if rec_id in handled_record_ids:
            continue
        live_dev = live_by_id.get(rec_id)
        if live_dev is not None and live_dev.state == STATE_NOT_SHARED:
            # Task 1: present, unenrolled -- the ordinary case for a device
            # this tool has seen before but nobody (or nothing) has enrolled
            # right now. `ORPHANED_RECORD` below asserts "not currently
            # plugged in"; saying that about a device `list` shows as
            # `connected: true` in the same breath is exactly the bug this
            # category exists to close. Not a finding -- no policy is
            # missing anything, since none was ever created -- so it is
            # excluded from the default view (`handle()`) rather than
            # printed as a `[WARN]` alongside real drift.
            description = rec.descriptions[-1] if rec.descriptions else None
            entries.append(
                {
                    "category": PRESENT_UNENROLLED,
                    "id": rec_id,
                    "busid": live_dev.busid,
                    "description": description,
                    "lease": _lease_for(leases, rec_id),
                    "message": (
                        f"{_describe(rec_id, description)} is plugged in at busid {live_dev.busid} "
                        "and not currently enrolled -- ordinary history for a device this tool has "
                        f"seen before. Run `usbipd-mapper enroll {live_dev.busid}` if you want it "
                        "reachable by a guest; no action is needed otherwise."
                    ),
                }
            )
            continue
        if live_dev is not None and live_dev.state != STATE_NOT_SHARED:
            description = rec.descriptions[-1] if rec.descriptions else None
            if live_dev.busid in reported_busids:
                # Live and exposed, but the rule loop above didn't attribute
                # it to *this* record -- e.g. a stale policy_guid that no
                # longer appears in the current policy list while some other
                # rule now covers the same busid. The socket is still
                # governed by *a* policy, just not the one this record
                # remembers; rare, and folded into consistent rather than
                # inventing a sixth category for it.
                entries.append(
                    {
                        "category": CONSISTENT,
                        "guid": None,
                        "busid": live_dev.busid,
                        "id": rec_id,
                        "description": description,
                        "lease": _lease_for(leases, rec_id),
                        "forced": live_dev.forced,
                    }
                )
            else:
                entries.append(_unmanaged_exposed_entry(rec_id, live_dev.busid, live_dev.state, description, leases))
            reported_busids.add(live_dev.busid)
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

    # Task 2 (plus the tail of task 1): a device can be live and exposed with
    # its busid unattributed by anything above -- `usbipd bind --busid X` is
    # a normal elevated operation, run once by an admin, an older tool, or a
    # previous session, and it survives reboots with no trace either loop
    # above walks over. This also catches a record-loop record whose GUID
    # was consumed by an unrelated rule (e.g. a vacant policy still pinned
    # to the busid the device *used* to occupy) while the device itself
    # sits live at a *different*, currently-ungoverned busid -- the record
    # loop above only ever sees it as "handled" and never re-examines where
    # it actually lives now, so this pass -- keyed on the live device's own
    # id, not on handled_record_ids -- is the only one that catches that.
    # Checked against `records` directly rather than `handled_record_ids`
    # for exactly that reason.
    for dev in devices:
        if not dev.busid or dev.state == STATE_NOT_SHARED:
            continue
        if dev.busid in reported_busids or dev.vid_pid in hw_covered_vid_pids:
            continue
        reported_busids.add(dev.busid)
        rec = records.get(dev.id)
        if rec is not None:
            description = rec.descriptions[-1] if rec.descriptions else None
            entries.append(_unmanaged_exposed_entry(dev.id, dev.busid, dev.state, description, leases))
            continue
        entries.append(
            {
                "category": FOREIGN,
                "guid": None,
                "busid": dev.busid,
                "occupant_id": dev.id,
                "occupant_description": dev.description or None,
                "message": (
                    f"{_describe(dev.id, dev.description or None)} is {dev.state} at busid "
                    f"{dev.busid} with no policy rule and no state.json record -- bound or shared "
                    "entirely outside this tool. Run "
                    f"`usbipd-mapper enroll {dev.busid}` to adopt it, or "
                    f"`usbipd unbind --busid {dev.busid}` to withdraw it yourself."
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

    if info.context is context.Context.GUEST:
        # No usbipd.exe, no `usbipd state`, no policy list -- the host-side
        # inventory below has nothing to read on a guest. `guest_doctor`
        # checks vhci_hcd/usbip/sudoers/reachability instead (PHASE.md task
        # 3), additive to the context-agnostic fields above.
        checks = guest_doctor.run(info)
        data["guest"] = {"checks": checks, "ok": all(c["ok"] for c in checks)}
        return result.ok("doctor", data)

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
    show_history = bool(getattr(args, "history", False))
    if show_history:
        visible, hidden = entries, 0
    else:
        # Task 1: `doctor` prints findings by default, not inventory --
        # present-but-unenrolled devices are ordinary history, not drift,
        # and burying them in the default view is what let 17 of 21 lines
        # falsely claim a connected device was absent. `--history` opts
        # back in.
        visible = [e for e in entries if e["category"] != PRESENT_UNENROLLED]
        hidden = len(entries) - len(visible)
    data["inventory"] = {"ok": True, "error": None, "entries": visible, "history_hidden": hidden}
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

    if "guest" in data:
        for check in data["guest"]["checks"]:
            status = "OK  " if check["ok"] else "FAIL"
            detail = f"  ({check['detail']})" if check["detail"] else ""
            lines.append(f"[{status}] {check['name']}{detail}")
            if not check["ok"] and check["remedy"]:
                lines.append(f"         -> {check['remedy']}")
        return "\n".join(lines)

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
                forced = ", forced bind" if entry.get("forced") else ""
                lines.append(f"[OK  ] {where}  consistent: {_describe(entry['id'], entry.get('description'))}{forced}")
            elif category == PRESENT_UNENROLLED:
                lines.append(f"[--  ] {entry['busid']}  present, unenrolled: {_describe(entry['id'], entry.get('description'))}")
            else:
                lines.append(f"[WARN] {category}: {entry['message']}")

    if inventory.get("history_hidden"):
        lines.append("")
        lines.append(
            f"({inventory['history_hidden']} present-but-unenrolled device(s) hidden -- see `doctor --history`)"
        )

    return "\n".join(lines)

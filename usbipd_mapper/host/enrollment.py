"""Which *device* an AutoBind policy was actually created for (non-negotiable 2).

``usbipd policy add`` offers ``--busid`` and ``--hardware-id`` and nothing
else (usbipd-win 5.3.0). One follows the
socket, the other follows the model; **neither follows the device**. So the
policy layer cannot express what this tool means by a device, and this tool's
own attach path is the only place identity can be enforced — not one option
among several, the only mechanism that exists.

It has to be enforced somewhere, because a busid is an address and addresses
get reused. Measured (docs/MEASURED.md "Bus addressing"): a routine reboot renumbered most of the
bus, policy ``aaaaaaaa-…`` stayed pinned to ``10-1``, and ``10-1`` came back
holding a Poly headset instead of the nRF the policy was created for. The
headset was reported ``Allowed``, and an ``Allowed`` device skips ``attach``'s
enrollment branch — and therefore the UAC prompt that stands in front of
exposing a device to remote USB/IP clients. A power cycle alone was
enough to make a device nobody chose attachable in one unelevated command.

``state.json`` already holds the missing half: ``enroll`` records
``policy_guid`` on the history record of the device it created the rule for,
and that record is keyed by canonical id. Read the GUID currently
covering a busid, look up which canonical id claims it, and compare against
who is in the socket now. That comparison is all of :func:`check`; running it
across every recorded GUID instead of one device is :func:`drifted`.

**The check is exactly as precise as the canonical id is.** Two CP2102s both
reporting the Silicon Labs factory-default serial ``0001`` share one canonical
id (docs/MEASURED.md "Identity"), so swapping one for the other in an enrolled
socket reads as a :data:`MATCH` here. That is a known limit of the identity
scheme, not of this check — ``identity.find_collisions`` is what surfaces it.
Everything a serial *does* discriminate, this discriminates.

Nothing here elevates or mutates: ``policy list`` is unelevated
(docs/MEASURED.md "Privilege boundary") and the records come off disk.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..common.device import Device
from ..common.store import HistoryRecord
from . import policy as policy_mod

# What :func:`check` concluded about the policy covering a device's busid.
NO_POLICY = "no_policy"  # nothing covers this socket -- there is no enrollment to inherit
MATCH = "match"  # the policy was created for exactly this device
MISMATCH = "mismatch"  # ... for a different device in the same socket: S2-1, live
UNRECORDED = "unrecorded"  # a rule exists, at any scope, but nothing says who it was for
HARDWARE_ID = "hardware_id"  # a recorded --hardware-id rule: covers this device's whole model

# The statuses `attach` must not act on without the user saying so.
REFUSING_STATUSES = (MISMATCH, UNRECORDED)


@dataclass(frozen=True)
class Occupancy:
    """Whether the occupant of an enrolled socket is who the enrollment was for."""

    status: str
    busid: str | None
    guid: str | None = None
    # The canonical id the policy was created for, and the last description
    # seen for it -- `None` unless a `state.json` record claims `guid`.
    enrolled_id: str | None = None
    enrolled_description: str | None = None

    @property
    def must_refuse(self) -> bool:
        return self.status in REFUSING_STATUSES


@dataclass(frozen=True)
class Drift:
    """One policy this tool created that no longer covers the device it was
    created for. ``occupant_id is None`` means the socket is merely empty —
    not a live mis-attribution, but the precondition for one, since whatever
    is plugged in there next inherits the enrollment (S1-4)."""

    guid: str
    busid: str
    enrolled_id: str
    enrolled_description: str | None
    occupant_id: str | None = None
    occupant_vid_pid: str | None = None
    occupant_description: str | None = None
    # Where the device the policy was created for is *now*, if it is still
    # plugged in anywhere. Needed for the remedy: `release` resolves a
    # selector against live devices, so telling someone to release a busid
    # that no longer exists hands them a command that fails.
    enrolled_busid: str | None = None

    @property
    def vacant(self) -> bool:
        return self.occupant_id is None


def _short(guid: str | None) -> str:
    """The first GUID group — what `usbipd policy list` output is scanned for
    by eye, and enough to identify a rule among the handful a host has."""
    return (guid or "").split("-")[0] or "?"


def _describe(dev_id: str, description: str | None) -> str:
    return f"{dev_id} ({description})" if description else dev_id


def _record_for_guid(records: dict[str, HistoryRecord], guid: str) -> HistoryRecord | None:
    """The history record claiming ``guid``. GUIDs are unique per rule (PLAN
    §2.3), so at most one record can, and a linear scan over a history capped
    at ``store.MAX_HISTORY`` needs no index."""
    lowered = guid.lower()
    for rec in records.values():
        if rec.policy_guid and rec.policy_guid.lower() == lowered:
            return rec
    return None


def check(dev: Device, records: dict[str, HistoryRecord], policy_text: str) -> Occupancy:
    """Is the policy covering ``dev`` one this tool knows the subject of?

    Two independent questions, asked in this order (finding 8.6-2):

    1. **Is the rule recorded at all?** Whether any ``state.json`` record
       claims its GUID. Asked first, and for every scope. An earlier version
       let a ``--hardware-id`` rule through on scope alone, reasoning that
       such a rule follows the model however the bus renumbers — true of a
       rule an operator deliberately created, but ``policy.add_args`` only
       ever emits ``--busid``, so **this tool never creates one**. Every
       hardware-id rule the check can meet is therefore externally created:
       exactly as unrecorded as the busid rules that get refused, and wider in
       effect, since ``--hardware-id 0403:6001`` makes *every* FTDI of that
       model ``Allowed``. Treating it more permissively was the asymmetry
       backwards.
    2. **What is the rule scoped to?** Only now does busid-vs-model matter,
       and it decides what a *different* claimant means. For a busid rule,
       another device claiming the GUID means the address was reused — measured,
       docs/MEASURED.md "Bus addressing" — refuse. For a hardware-id rule it
       means a sibling unit of the same model, which is precisely what the
       rule says it covers — so that proceeds, with a warning naming the
       model-wide reach and the unit the rule was recorded against.

    Either way ``enroll`` remains the remedy: its adopt branch records the
    GUID against the device in front of it without elevating, so an
    externally-created rule of either scope can be taken over deliberately in
    one unelevated command.
    """
    guid, used_hardware_id = policy_mod.find_guid_matched(policy_text, dev.busid, dev.vid_pid)
    if guid is None:
        return Occupancy(NO_POLICY, dev.busid)

    rec = _record_for_guid(records, guid)
    if rec is None:
        return Occupancy(UNRECORDED, dev.busid, guid)
    enrolled_description = rec.descriptions[-1] if rec.descriptions else None
    if used_hardware_id:
        return Occupancy(HARDWARE_ID, dev.busid, guid, rec.id, enrolled_description)
    status = MATCH if rec.id == dev.id else MISMATCH
    return Occupancy(status, dev.busid, guid, rec.id, enrolled_description)


def refusal_message(dev: Device, occ: Occupancy) -> str:
    """Why ``attach`` is stopping, naming **both** devices and the way out.

    Both, because "refused" without the other device's id gives no way to tell
    a stale enrollment from a typo — and the remedy differs: `release` the
    policy that moved, or `enroll` this device deliberately.
    """
    where = occ.busid or dev.id
    if occ.status == MISMATCH:
        return (
            f"{where} is enrolled, but not for this device: policy {_short(occ.guid)} was created for "
            f"{_describe(occ.enrolled_id or '?', occ.enrolled_description)}, and {where} now holds "
            f"{_describe(dev.id, dev.description or None)}. An AutoBind policy is keyed on the socket, "
            f"and a reboot can renumber the bus underneath it (PLAN D13, phase-8.5 S2-1) — so attaching "
            f"would hand a guest a device nobody enrolled. Run `usbipd-mapper release {where}` to drop "
            f"the stale policy, or `usbipd-mapper enroll {where}` to enroll what is there now."
        )
    return (
        f"{where} is already Allowed by policy {_short(occ.guid)}, but this tool has no record of which "
        f"device that policy was created for — so it cannot tell {_describe(dev.id, dev.description or None)} "
        f"apart from an enrollment a reboot moved onto this socket (PLAN D13, phase-8.5 S2-1). Run "
        f"`usbipd-mapper enroll {where}` to adopt the policy for this device (no UAC prompt — it is "
        f"already Allowed)."
    )


def warning_message(dev: Device, occ: Occupancy) -> str | None:
    """The non-blocking half: a recorded hardware-id rule is legitimate but
    wider than one device, and an operator should know an attach rode in on
    one — including when it was recorded against a *different* unit of the
    same model, which is within the rule's scope but not obvious."""
    if occ.status != HARDWARE_ID:
        return None
    sibling = (
        ""
        if occ.enrolled_id in (None, dev.id)
        else f" and was recorded against {_describe(occ.enrolled_id, occ.enrolled_description)}, not this unit,"
    )
    return (
        f"{occ.busid or dev.id} is Allowed by hardware-id policy {_short(occ.guid)}, which covers every "
        f"{dev.vid_pid} on this host{sibling} rather than this device in particular"
    )


def adopt(records: dict[str, HistoryRecord], guid: str, dev: Device) -> str | None:
    """Make ``dev``'s record the **single** claimant of ``guid``, returning a
    warning when that displaced a different one (finding 8.6-1).

    ``enroll``'s adopt branch used to write ``rec.policy_guid = guid``
    unconditionally, which broke this module twice over. Replay S2-1: ``10-1``
    holds a headset and carries the nRF's policy, ``attach 10-1`` is refused,
    and the refusal points at ``enroll 10-1``. The old branch then wrote that
    GUID onto the headset's record and the next :func:`check` returned
    :data:`MATCH` — the detection laundered into an approval, silently. And
    the nRF's record kept the GUID too, so two records claimed one rule while
    :func:`_record_for_guid` assumes at most one can (PLAN §2.3 — GUIDs are
    unique per rule) and would have picked between them by dict order.

    So the old claimant is cleared here, and the caller is handed a sentence
    naming both devices. The adoption still goes through: the user typed
    ``enroll`` at a specific socket, which is the deliberate act the refusal
    asked for. What it must not be is quiet.

    Returns ``None`` when nothing was displaced — a first enrollment, or a
    re-run against the same device.
    """
    rec = records.get(dev.id)
    if rec is None:  # pragma: no cover -- refresh() has just written this record
        return None
    previous = _record_for_guid(records, guid)
    rec.policy_guid = guid
    if previous is None or previous.id == dev.id:
        return None
    previous.policy_guid = None
    return (
        f"policy {_short(guid)} was recorded for "
        f"{_describe(previous.id, previous.descriptions[-1] if previous.descriptions else None)} and is "
        f"now recorded for {_describe(dev.id, dev.description or None)} — an AutoBind rule is keyed on "
        f"the socket, not the device (PLAN D13), so this adopts an enrollment that was created for "
        f"something else. Run `usbipd-mapper release {dev.busid or dev.id}` instead if you meant to drop it."
    )


def drifted(
    records: dict[str, HistoryRecord],
    devices: list[Device],
    policy_text: str,
) -> list[Drift]:
    """Every policy this tool created that no longer covers the device it was
    created for (phase-8.6 Task 2).

    The inverse of :func:`check`: that one asks "may I attach the thing in
    front of me", this one asks "are any of my enrollments now pointing
    somewhere else" — which is the question a user whose enrollment migrated
    to their headset over a reboot needs answered without having to attach
    anything first.

    Hardware-id rules are skipped: they follow the model, so they cannot
    drift onto another device. A recorded GUID that no longer appears in
    ``policy list`` is skipped too — the rule was removed outside this tool,
    which is stale bookkeeping rather than a mis-aimed enrollment.
    """
    live = {dev.busid: dev for dev in devices if dev.connected and dev.busid}
    by_id = {dev.id: dev for dev in devices if dev.connected and dev.busid}
    drifts: list[Drift] = []
    for rec in sorted(records.values(), key=lambda r: r.id):
        rule = policy_mod.rule_for_guid(policy_text, rec.policy_guid)
        if rule is None or rule.busid is None:
            continue
        occupant = live.get(rule.busid)
        if occupant is not None and occupant.id == rec.id:
            continue
        drifts.append(
            Drift(
                guid=rule.guid,
                busid=rule.busid,
                enrolled_id=rec.id,
                enrolled_description=rec.descriptions[-1] if rec.descriptions else None,
                occupant_id=occupant.id if occupant else None,
                occupant_vid_pid=occupant.vid_pid if occupant else None,
                occupant_description=(occupant.description or None) if occupant else None,
                enrolled_busid=by_id[rec.id].busid if rec.id in by_id else None,
            )
        )
    return drifts


def drift_line(drift: Drift) -> str:
    """One human line per drifted policy, diagnosis and remedy together — a
    user told only that their enrollment moved still has to work out that
    ``release`` takes the busid, not the device."""
    head = (
        f"policy {_short(drift.guid)} was created for "
        f"{_describe(drift.enrolled_id, drift.enrolled_description)}"
    )
    if drift.vacant:
        # Deliberately not `release {drift.busid}`: that socket is empty by
        # definition here, and `release` resolves its selector against live
        # devices, so it would fail with "no device matches". Name where the
        # enrolled device actually is instead (caught live, phase-8.6).
        if drift.enrolled_busid:
            remedy = (
                f"Run `usbipd-mapper release {drift.enrolled_busid}` — the device the rule was created "
                f"for moved there, and `release` follows the device, not the socket."
            )
        else:
            remedy = (
                f"The device it was created for is not plugged in, so there is nothing to release "
                f"against; plug it back in and run `usbipd-mapper release {drift.enrolled_id}`."
            )
        return (
            f"{head}, and busid {drift.busid} is now empty — the enrollment guards the socket, so "
            f"whatever is plugged in there next inherits it. {remedy}"
        )
    return (
        f"{head}, now covers {_describe(drift.occupant_id or '?', drift.occupant_description)} at "
        f"busid {drift.busid}. Run `usbipd-mapper release {drift.busid}` to drop the stale policy, then "
        f"`usbipd-mapper enroll <selector>` for the device you meant."
    )


def drift_dict(drift: Drift) -> dict[str, object]:
    """The ``--json`` shape for one drift, for ``status``/``doctor``."""
    return {
        "guid": drift.guid,
        "busid": drift.busid,
        "enrolled_id": drift.enrolled_id,
        "enrolled_description": drift.enrolled_description,
        "occupant_id": drift.occupant_id,
        "occupant_vid_pid": drift.occupant_vid_pid,
        "occupant_description": drift.occupant_description,
        "enrolled_busid": drift.enrolled_busid,
        "vacant": drift.vacant,
        "message": drift_line(drift),
    }

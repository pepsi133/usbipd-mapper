"""``usbipd-mapper enroll`` (PHASE.md "the elevation runner" phase, task 4).

Enrollment is *not* ``bind`` — it's
``policy add --effect Allow --operation AutoBind --busid <B>``. The device
becomes ``Allowed``, is visible to remote clients, and auto-binds on the
guest's first attach — strictly less invasive than binding up front, since
the device stays usable by Windows until a guest actually takes it. One UAC
prompt; everything else here stays unelevated.

No ``--vm``/``--ttl``/``--until-reboot`` here — the rule engine and leases
are out of scope for this phase (PHASE.md "Explicitly NOT in this phase").
This command only ever creates or adopts the AutoBind policy and records
which device it was created for.

``--force`` (closure D5) adds one thing: an elevated ``usbipd bind --busid
<B> --force`` right after the policy add, in the same batch and so behind
the same UAC prompt. A forced bind takes the device from its Windows
driver; without it a device whose driver refuses to let go stays
``Shared`` but never reaches the guest. Off by default, because it is the
more invasive operation and most devices do not need it.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context, errors
from ..common import protect
from ..common import result
from ..common import selector
from ..common import store as store_mod
from ..common.device import STATE_ALLOWED, STATE_ATTACHED, STATE_SHARED
from ..host import elevate, enrollment, policy, usbipd
from . import _common

# A device already at any of these is already enrolled — re-running `policy
# add` would be a harmless no-op in usbipd itself, but this tool prefers to
# say so and skip the UAC prompt entirely.
_ENROLLED_STATES = (STATE_ALLOWED, STATE_SHARED, STATE_ATTACHED)


def _verify_forced(exe, info: context.RuntimeInfo, dev_id: str, busid: str, rcs: dict[str, int]):
    """Re-read the host after a forced bind and refuse to report success
    unless ``usbipd list`` shows ``Shared (forced)`` -- the elevated
    batch's exit code only says UAC was accepted (host/elevate.py)."""
    refreshed = _common.refresh(info)
    dev = next((d for d in refreshed.devices if d.id == dev_id), None)
    if dev is None or not dev.forced:
        rc = rcs.get(f"bind_{busid}")
        detail: dict[str, Any] = {"busid": busid, "state": dev.state if dev else None, "forced": False}
        message = f"forced bind reported success but {busid} does not show Shared (forced)"
        if rc:
            detail["rc"] = rc
            access = " (access denied)" if rc == 3 else ""
            message = f"forced bind returned {rc}{access} — {busid} does not show Shared (forced)"
        raise errors.UsbipdCallError(message, detail=detail)
    return refreshed, dev


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    force = bool(getattr(args, "force", False))
    refreshed = _common.refresh(info)
    dev = selector.resolve(args.selector, refreshed.devices, refreshed.config_doc)

    # Protected check first, before any elevation is attempted (non-
    # negotiable 3 / PHASE.md task 2: "Refuse before any elevation is
    # attempted. The user must never be shown a UAC prompt for an operation
    # that was always going to be refused.").
    is_protected, reason = protect.is_protected(dev.vid_pid, refreshed.protected)
    if is_protected:
        raise errors.ProtectedDeviceError(
            f"{args.selector} ({dev.vid_pid}) is protected: {reason}",
            detail={"id": dev.id, "vid_pid": dev.vid_pid, "reason": reason},
        )

    warnings: list[str] = []
    if dev.state in _ENROLLED_STATES:
        # Already Allowed/Shared/Attached -- adopt the existing rule rather
        # than re-running `policy add`. No UAC prompt: `policy list` is
        # unelevated (docs/MEASURED.md "Privilege boundary"), and this is
        # the documented remedy non-negotiable 2's refusal messages point
        # at, so it must actually work.
        warnings.append(f"{dev.busid or dev.id} is already {dev.state} — enroll is a no-op")
        exe = usbipd.find_usbipd_exe()
        policy_text = usbipd.policy_list_text(exe)
        guid = policy.find_guid(policy_text, dev.busid, dev.vid_pid)
        if guid is not None:
            # enrollment.adopt, not a bare assignment: this branch is where
            # the (future) attach identity refusal sends people, so it is
            # the one place a mismatch can be laundered into a match if done
            # carelessly. It clears whichever record claimed the rule
            # before and returns a warning naming both devices when it did.
            displaced = enrollment.adopt(refreshed.records, guid, dev)
            if displaced:
                warnings.append(displaced)
            store_mod.save(info.config_dir / store_mod.STATE_FILENAME, refreshed.state)
        else:
            # Bound by hand with `usbipd bind`, not `policy add` — worth
            # surfacing since it means no AutoBind rule backs this share.
            warnings.append(f"{dev.busid or dev.id} is shared without a policy rule")
        if force and not dev.forced:
            # closure D5: the attach hint sends people here about a device
            # that is already Shared, so the flag has to work on the
            # already-enrolled branch too -- the bind alone, one UAC.
            if not dev.busid:
                raise errors.SelectorNotFoundError(
                    f"{args.selector} is not currently connected — a forced bind needs a live BusId",
                    detail={"id": dev.id},
                )
            warnings.pop()  # the "no-op" line above no longer applies
            rcs = elevate.run_elevated(
                info, exe, [elevate.ElevatedCommand(f"bind_{dev.busid}", policy.bind_force_args(dev.busid))]
            )
            refreshed, dev = _verify_forced(exe, info, dev.id, dev.busid, rcs)
    else:
        if not dev.busid:
            raise errors.SelectorNotFoundError(
                f"{args.selector} is not currently connected — enroll needs a live BusId",
                detail={"id": dev.id},
            )

        exe = usbipd.find_usbipd_exe()
        busid = dev.busid
        # Always --busid, never --hardware-id (policy.add_args already
        # enforces this) -- a hardware-id rule would allow every device of
        # that model, including one plugged in later.
        commands = [elevate.ElevatedCommand(f"policy_add_{busid}", policy.add_args(busid))]
        if force:
            # closure D5: the forced bind rides the same batch, so `enroll
            # --force` is still exactly one UAC prompt.
            commands.append(elevate.ElevatedCommand(f"bind_{busid}", policy.bind_force_args(busid)))
        rcs = elevate.run_elevated(info, exe, commands)

        # Unelevated re-verify — `Start-Process`'s exit code only says UAC
        # was accepted, not that `policy add` actually landed (the `_rc=`
        # trap, host/elevate.py).
        refreshed = _common.refresh(info)
        dev = next((d for d in refreshed.devices if d.id == dev.id), dev)
        if dev.state not in _ENROLLED_STATES:
            rc = rcs.get(f"policy_add_{busid}")
            detail: dict[str, Any] = {"busid": busid, "state": dev.state}
            message = f"policy add reported success but {busid} did not become Allowed"
            if rc:
                detail["rc"] = rc
                access = " (access denied)" if rc == 3 else ""
                message = f"policy add returned {rc}{access} — {busid} did not become Allowed"
            raise errors.UsbipdCallError(message, detail=detail)

        # Allowed and NotShared are byte-identical in `usbipd state`
        # (docs/MEASURED.md "Device states") — `policy list` is the only
        # discriminator, and the only place the rule's GUID exists at all.
        policy_text = usbipd.policy_list_text(exe)
        guid = policy.find_guid(policy_text, dev.busid, dev.vid_pid)
        if guid is None:
            raise errors.UsbipdCallError(
                "policy add reported success but the rule is not visible in `policy list`",
                detail={"busid": dev.busid},
            )
        # Same helper as the adopt branch above. A rule this call just
        # created carries a fresh GUID nothing can already claim, so
        # `displaced` is normally None -- but `find_guid` falls back to a
        # hardware-id rule for the same VID:PID, and that one may well be
        # claimed already.
        displaced = enrollment.adopt(refreshed.records, guid, dev)
        if displaced:
            warnings.append(displaced)
        store_mod.save(info.config_dir / store_mod.STATE_FILENAME, refreshed.state)
        if force:
            # The policy add landed and its GUID is recorded above; now
            # hold the forced bind to the same standard.
            verified, dev = _verify_forced(exe, info, dev.id, busid, rcs)
            refreshed.state.records.update(verified.records)

    rec = refreshed.records.get(dev.id)
    data = {
        "id": dev.id,
        "busid": dev.busid,
        "state": dev.state,
        "forced": dev.forced,
        "policy_guid": rec.policy_guid if rec else None,
    }
    return result.ok("enroll", data, warnings)


def render(data: dict[str, Any]) -> str:
    line = f"{data['busid'] or data['id']}  {data['state']}"
    if data.get("forced"):
        line += " (forced)"
    if data["policy_guid"]:
        line += f"  policy {data['policy_guid']}"
    return line

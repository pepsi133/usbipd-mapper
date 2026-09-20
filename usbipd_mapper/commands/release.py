"""``usbipd-mapper release`` (PHASE.md task 5) — single selector only.

Asymmetric with ``enroll``: ``detach`` alone leaves a device ``Shared``,
because the auto-bind persists (docs/MEASURED.md "Device states"). A full
release is ``detach`` (unelevated) -> ``unbind`` -> ``policy remove --guid``
— the last two elevated, batched into a single ``.cmd`` so one ``release``
call is one UAC prompt.

**There is no ``--all`` in this build and there must never be one**
(non-negotiable 7 / PHASE.md task 5). The predecessor's bulk form proceeded
silently when every target was already tool-managed and emptied the policy
list — deleting it is cheaper than guarding it. Do not add it back under
another name.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context, errors
from ..common import leases as leases_mod
from ..common import result
from ..common import selector
from ..common import store as store_mod
from ..common.device import STATE_ATTACHED, STATE_NOT_SHARED
from ..host import elevate, policy, usbipd
from . import _common


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    refreshed = _common.refresh(info)
    dev = selector.resolve(args.selector, refreshed.devices, refreshed.config_doc)

    warnings: list[str] = []
    if dev.state == STATE_NOT_SHARED:
        warnings.append(f"{dev.busid or dev.id} is already NotShared — nothing to release")
        return result.ok("release", {"released": []}, warnings)

    if not dev.busid:
        raise errors.SelectorNotFoundError(
            f"{dev.id} is not currently connected — release needs a live BusId",
            detail={"id": dev.id},
        )

    exe = usbipd.find_usbipd_exe()
    policy_text = usbipd.policy_list_text(exe)

    if dev.state == STATE_ATTACHED:
        usbipd.detach(exe, dev.busid)  # unelevated (docs/MEASURED.md "Privilege boundary")

    rec = refreshed.records.get(dev.id)
    guid = rec.policy_guid if rec else None
    if guid is None:
        # Prefer a busid-matched rule; a vid_pid-only match is a fallback
        # onto a possibly model-wide --hardware-id rule, so warn before
        # removing it.
        guid, used_fallback = policy.find_guid_matched(policy_text, dev.busid, dev.vid_pid)
        if used_fallback:
            warnings.append(
                f"{dev.busid}: no busid-specific rule found — removing a hardware-id-wide policy "
                f"rule for {dev.vid_pid}, which may cover other devices"
            )

    commands = [elevate.ElevatedCommand(f"unbind_{dev.busid}", ["unbind", "--busid", dev.busid])]
    if guid:
        commands.append(elevate.ElevatedCommand(f"policy_remove_{dev.busid}", policy.remove_args(guid)))
    # No GUID found at all means this device was never enrolled by this tool
    # (or the mapping was lost) — unbind alone still returns it to
    # NotShared; there's simply no rule left to remove.

    rcs = elevate.run_elevated(info, exe, commands)

    # Unelevated re-verify — re-derive state fresh rather than trusting the
    # elevated log alone (the `_rc=` trap, host/elevate.py). Per PHASE.md
    # "Re-read live state before concluding": a device can be transiently
    # absent from `usbipd state` right after a mutation, so this reads
    # through the same `_common.refresh` a fresh command invocation would.
    verified = _common.refresh(info)
    fresh = next((d for d in verified.devices if d.id == dev.id), None)
    state_after = fresh.state if fresh else STATE_NOT_SHARED

    vrec = verified.records.get(dev.id)
    if vrec is not None:
        vrec.policy_guid = None

    if state_after != STATE_NOT_SHARED:
        # Save what verification has confirmed so far before raising, and
        # fold the elevated command's own rc into the message instead of
        # only saying what didn't happen.
        store_mod.save(info.config_dir / store_mod.STATE_FILENAME, verified.state)
        rc = rcs.get(f"unbind_{dev.busid}")
        detail: dict[str, Any] = {"busid": dev.busid, "state": state_after}
        message = f"release of {dev.busid} did not reach NotShared (state is {state_after})"
        if rc:
            detail["rc"] = rc
            access = " (access denied)" if rc == 3 else ""
            message = f"unbind returned {rc}{access} — {dev.busid} did not reach NotShared"
        raise errors.UsbipdCallError(message, detail=detail)

    # closure D3: the attachment this device's lease described is over, so
    # the lease leaves with it -- otherwise `status` reports it as
    # "not attached" forever. Filtered on the same StateDoc the save below
    # writes, so this stays one read-modify-write through common/store.py.
    remaining = leases_mod.remove([leases_mod.Lease.from_dict(e) for e in verified.state.leases], dev.id)
    verified.state.leases = [lease.to_dict() for lease in remaining]
    store_mod.save(info.config_dir / store_mod.STATE_FILENAME, verified.state)
    return result.ok("release", {"released": [{"id": dev.id, "busid": dev.busid}]}, warnings)


def render(data: dict[str, Any]) -> str:
    if not data["released"]:
        return "nothing released"
    entry = data["released"][0]
    return f"released {entry['busid'] or entry['id']}"

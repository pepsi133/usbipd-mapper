"""Host-context ``usbipd-mapper detach <selector>|--all`` (PHASE.md task 4).

Unelevated: ``usbipd detach`` needs no Administrator (docs/MEASURED.md
"Privilege boundary"), so this command never raises a UAC prompt. A device
returns to **``Shared``**, not ``NotShared`` -- the AutoBind policy persists
(docs/MEASURED.md "Device states") -- so this never reports "released"; that
word is ``release``, elevated, a separate command.

``--all`` stays (non-negotiable 7): it is the safe bulk operation, since it
only ever un-attaches devices that are already ``Attached`` and leaves every
enrollment intact. There is no bulk ``release`` and there must never be one.

A device is absent from ``usbipd state`` entirely for under a second right
after a detach, then reappears ``Shared`` (docs/MEASURED.md "Timing").
Concluding "not attached" from one read is safe -- that's what a caller
asking to detach just confirmed -- but concluding "gone" is not, so
verification here re-reads on a short debounce rather than trusting a single
post-detach snapshot. Keep this debounce; it is not decorative.
"""

from __future__ import annotations

import argparse
import time
from typing import Any

from .. import context, errors
from ..common import result, selector
from ..common.device import STATE_ATTACHED, STATE_SHARED, Device
from ..host import usbipd
from . import _common

_VERIFY_TIMEOUT = 3.0
_VERIFY_INTERVAL = 0.3


def _poll_until_shared(exe, dev_id: str) -> Device | None:
    """Re-read ``usbipd state`` until ``dev_id`` shows ``Shared``, or the
    poll budget runs out -- the debounce for the sub-second post-detach
    blind spot (docs/MEASURED.md "Timing": "a single observation is not
    evidence")."""
    deadline = time.monotonic() + _VERIFY_TIMEOUT
    found: Device | None = None
    while True:
        raw = usbipd.state(exe)
        policy_text = usbipd.policy_list_text(exe)
        list_text = usbipd.list_text(exe)
        devices = [Device.from_raw(r, policy_text, list_text) for r in raw]
        found = next((d for d in devices if d.id == dev_id), None)
        if found is not None and found.state == STATE_SHARED:
            return found
        if time.monotonic() >= deadline:
            return found
        time.sleep(_VERIFY_INTERVAL)


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    if args.all and args.selector:
        raise errors.UsageError("cannot give a selector and --all together")
    if not args.all and not args.selector:
        raise errors.UsageError("missing selector (or pass --all)")

    refreshed = _common.refresh(info)

    if args.all:
        targets = [d for d in refreshed.devices if d.state == STATE_ATTACHED]
    else:
        dev = selector.resolve(args.selector, refreshed.devices, refreshed.config_doc)
        if dev.state != STATE_ATTACHED:
            return result.ok(
                "detach",
                {"detached": []},
                [f"{dev.busid or dev.id} is not Attached — nothing to detach"],
            )
        targets = [dev]

    exe = usbipd.find_usbipd_exe()
    detached: list[dict[str, Any]] = []
    warnings: list[str] = []

    for dev in targets:
        try:
            usbipd.detach(exe, dev.busid)
        except errors.UsbipdMapperError as exc:
            # --all is the safe bulk operation on purpose -- one device
            # failing to detach must not lose the ones that already did.
            warnings.append(f"{dev.busid}: detach failed — {exc.message}")
            continue

        settled = _poll_until_shared(exe, dev.id)
        state_after = settled.state if settled else "absent"
        if state_after != STATE_SHARED:
            warnings.append(
                f"{dev.busid}: detach ran but the device had not settled to Shared within "
                f"{_VERIFY_TIMEOUT}s (last seen: {state_after})"
            )
        detached.append({"id": dev.id, "busid": dev.busid, "state": state_after})

    # Persist the settled state into history.
    _common.refresh(info)

    return result.ok("detach", {"detached": detached}, warnings)


def render(data: dict[str, Any]) -> str:
    if not data["detached"]:
        return "nothing detached"
    return "\n".join(f"detached {e['busid'] or e['id']} (still {e['state']}, enrollment intact)" for e in data["detached"])

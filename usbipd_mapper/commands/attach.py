"""Host-context ``usbipd-mapper attach <selector> [--vm <VM>]`` (PHASE.md
task 2) — the reason this tool exists.

``usbipd attach`` itself is WSL-only (docs/MEASURED.md "The constraint the
whole design rests on"); a Hyper-V guest can only ever be reached by SSHing
in and having it run ``usbip attach`` on itself. So this command is a control
plane: resolve the device and the target VM, refuse a protected device or an
identity mismatch before anything is attempted, make sure the device is at
least ``Allowed`` on the host, then reach the guest over SSH.

No guest-side ``usbipd-mapper`` client exists yet — that is phase 4 — so the
guest command run here is always the raw ``usbip attach``, never a JSON
envelope from our own tool. Port↔busid tracking on the guest (``usbip port``
is unreliable per docs/MEASURED.md "Guest side" and is never parsed as
truth here) is exactly the persistent bookkeeping phase 4's guest client
owns; this command's own verification relies solely on the host's own,
authoritative ``usbipd state`` — never on what the guest-side command
printed.
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

from .. import context, errors
from ..common import config as config_mod
from ..common import leases as leases_mod
from ..common import protect, result, selector
from ..common import store as store_mod
from ..common.device import STATE_ATTACHED, STATE_NOT_SHARED, STATE_SHARED, Device
from ..host import bootid, enrollment, ssh, usbipd
from ..host import vm as vm_mod
from . import _common
from . import enroll as enroll_cmd

# Poll budget for verifying from the host's own state after the SSH attach --
# a guest-side `usbip attach` can exit 0 without the device actually landing.
# closure D4: 30 s at 1 s. A real attach can take several seconds to show on
# the host, and the old 5 s budget reported a slow success as a failure.
_VERIFY_TIMEOUT = 30.0
_VERIFY_INTERVAL = 1.0


def _resolve_vm(args: argparse.Namespace, dev: Device, doc) -> tuple[vm_mod.VmConfig, dict | None]:
    """``(vm, rule_entry)``: ``--vm`` if given, else the first ``[[rule]]``
    matching ``dev`` in config order (non-negotiable 5). There is no
    separate rule *engine* in this build -- ``common/config.py``'s
    ``find_rule_entry`` already does the config-order, first-match walk over
    ``[[rule]]``.

    ``rule_entry`` is looked up regardless of whether ``--vm`` overrode the
    target, since PHASE.md task 4's ``mode``/``ttl`` config defaults
    (:func:`_resolve_lease`) are a property of which rule matched the
    *device*, independent of which VM the attach ended up going to.
    """
    entry = config_mod.find_rule_entry(doc, dev)
    if args.vm:
        return vm_mod.find_vm(doc, args.vm), entry
    vm_name = entry.get("vm") if entry is not None else None
    if not vm_name:
        raise errors.UsageError(
            f"no --vm given and no [[rule]] in config.toml matches {dev.id} -- pass --vm explicitly, "
            'or add a [[rule]] with match = {...} and vm = "..." for this device',
            detail={"id": dev.id},
        )
    return vm_mod.find_vm(doc, vm_name), entry


def _resolve_lease(args: argparse.Namespace, entry: dict | None) -> tuple[str, str | None]:
    """``(mode, ttl)`` for the lease this attach should record (PHASE.md
    task 4).

    ``--ttl`` on the command line wins outright; failing that, the matching
    ``[[rule]]``'s own ``mode``/``ttl`` (re-opened in the config validator
    for exactly this) is the default; failing that, ``permanent`` (attached
    with no expiry -- the only thing that could ever end it is a deliberate
    ``release`` or ``detach``, never a clock ``sweep`` checks).
    """
    if args.ttl:
        return leases_mod.MODE_TTL, args.ttl
    if entry is not None and entry.get("mode") == leases_mod.MODE_TTL:
        return leases_mod.MODE_TTL, entry.get("ttl")
    return leases_mod.MODE_PERMANENT, None


def _check_enrollment_identity(dev: Device, refreshed: "_common.Refreshed", warnings: list[str]) -> None:
    """Refuse to attach a device the policy covering its socket was not
    created for (non-negotiable 2, PHASE.md task 3 -- the reason this phase
    exists).

    Sits in front of the enrollment branch below, not inside it: the hazard
    is precisely the device that never reaches that branch, because an
    ``Allowed`` occupant of an enrolled socket skips it and with it the UAC
    prompt. **There is no override** -- not ``--yes``, not an env var, not a
    flag of any kind. The way out of a refusal is ``enroll``, a separate
    deliberate command.
    """
    if dev.state == STATE_NOT_SHARED:
        # Nothing covers this socket yet, or enrollment is about to create
        # the policy itself below -- either way there is no prior enrollment
        # whose subject could disagree with this device.
        return
    occ = enrollment.check(dev, refreshed.records, refreshed.policy_text)
    if occ.must_refuse:
        raise errors.EnrollmentIdentityError(
            enrollment.refusal_message(dev, occ),
            detail={
                "id": dev.id,
                "busid": dev.busid,
                "state": dev.state,
                "status": occ.status,
                "policy_guid": occ.guid,
                "enrolled_id": occ.enrolled_id,
            },
        )
    warning = enrollment.warning_message(dev, occ)
    if warning:
        warnings.append(warning)


def _poll_host_attached(
    exe, dev_id: str, expected_client_ip: str, label: str, quiet: bool
) -> tuple[Device | None, int]:
    """Re-read ``usbipd state`` until ``dev_id`` shows ``Attached`` from
    ``expected_client_ip``, or the poll budget runs out. The host's own view
    is authoritative -- a guest-side ``usbip attach`` can exit 0 without the
    device actually landing.

    Returns ``(device, waited_seconds)``. In human mode (``quiet`` false)
    every poll that has not yet seen ``Attached`` prints one progress line to
    stderr, so a 30 s wait does not look like a hang (closure D4). Under
    ``--json`` nothing extra is printed; the wait rides the envelope.
    """
    started = time.monotonic()
    deadline = started + _VERIFY_TIMEOUT
    found: Device | None = None
    while True:
        raw = usbipd.state(exe)
        policy_text = usbipd.policy_list_text(exe)
        list_text = usbipd.list_text(exe)
        devices = [Device.from_raw(r, policy_text, list_text) for r in raw]
        found = next((d for d in devices if d.id == dev_id), None)
        now = time.monotonic()
        waited = int(round(now - started))
        if found is not None and found.state == STATE_ATTACHED and found.client_ip == expected_client_ip:
            return found, waited
        if now >= deadline:
            return found, waited
        if not quiet:
            print(f"waiting for {label} to reach Attached, {waited} s", file=sys.stderr)
        time.sleep(_VERIFY_INTERVAL)


# closure D5: the one failure shape a wider poll cannot fix. A device that is
# Shared but not forced is still owned by a Windows driver, and the guest's
# `usbip attach` either fails outright or never lands on the host.
FORCE_HINT = "the device is Shared but not forced. A Windows driver still owns it. Re-enroll with --force."


def _force_hint(dev: Device | None) -> str:
    if dev is not None and dev.state == STATE_SHARED and not dev.forced:
        return f" -- {FORCE_HINT}"
    return ""


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    if args.ttl:
        # Validated before anything else is attempted -- a malformed --ttl
        # must not enroll or attach a device only to fail on the lease write
        # at the very end. The parsed value itself is discarded; the string
        # is re-parsed once more down in `compute_expiry`, which is cheap
        # and keeps duration parsing in exactly one place.
        leases_mod.parse_duration(args.ttl)

    refreshed = _common.refresh(info)
    dev = selector.resolve(args.selector, refreshed.devices, refreshed.config_doc)

    # Protected check before anything else is attempted -- no elevation, no
    # SSH, no network probe, not even VM resolution (non-negotiable 3:
    # "Refuse before any elevation is attempted"). PHASE.md task 2 lists VM
    # resolution as step 1 and the denylist as step 2, but a protected
    # device with no matching [[rule]] and no --vm would then surface a
    # usage error instead of the protected refusal -- checked first here so
    # the security-relevant exit code always wins.
    is_protected, reason = protect.is_protected(dev.vid_pid, refreshed.protected)
    if is_protected:
        raise errors.ProtectedDeviceError(
            f"{args.selector} ({dev.vid_pid}) is protected: {reason}",
            detail={"id": dev.id, "vid_pid": dev.vid_pid, "reason": reason},
        )

    vm, rule_entry = _resolve_vm(args, dev, refreshed.config_doc)

    warnings: list[str] = []

    # Identity before reachability, and long before SSH: a device whose
    # enrollment was made for something else must be refused on the strength
    # of what is already on disk, without a single outbound packet.
    _check_enrollment_identity(dev, refreshed, warnings)

    # Reachability probe before enrolling below: enrolling is a persistent
    # host-side policy rule that advertises the device to every remote
    # USB/IP client, and paying a UAC for a VM that turns out to be
    # unreachable is a wider exposure change than the failed command
    # implies, with no rollback that doesn't need a second UAC.
    if not vm_mod.is_reachable(vm):
        raise errors.SshError(
            f"{vm.name} is not reachable at {vm.host}:{vm_mod.SSH_PORT} — nothing was "
            f"changed on the host ({args.selector} was not enrolled)",
            detail={"vm": vm.name, "ssh": vm.ssh, "host": vm.host, "port": vm_mod.SSH_PORT},
        )

    if dev.state == STATE_NOT_SHARED:
        # Ensure Allowed. Reuse enroll's own handler rather than duplicating
        # the UAC/policy-add path -- there is exactly one enrollment code
        # path in the whole tool.
        enroll_cmd.handle(argparse.Namespace(selector=args.selector, force=False), info)
        refreshed = _common.refresh(info)
        dev = next(d for d in refreshed.devices if d.id == dev.id)
    # Allowed | Shared | Attached: already past NotShared, no prompt needed.

    if not dev.busid:
        raise errors.SelectorNotFoundError(
            f"{args.selector} is not currently connected — attach needs a live BusId",
            detail={"id": dev.id},
        )

    exe = usbipd.find_usbipd_exe()

    # No guest-side usbipd-mapper client yet (phase 4) -- always the raw
    # usbip attach, never a JSON envelope to parse.
    rc, out, err = ssh.run_in_guest(info, vm, ["sudo", "usbip", "attach", "-r", vm.host_ip, "-b", dev.busid])
    if ssh.is_ssh_level_failure(rc):
        raise ssh.ssh_failure_error(info.context, vm, err)
    if rc != 0:
        raise errors.UsbipdMapperError(
            f"attach in {vm.name} failed: {err.strip() or out.strip()}{_force_hint(dev)}",
            detail={"vm": vm.name, "rc": rc, "stdout": out, "stderr": err, "forced": dev.forced},
        )

    # Verify from the host's own, authoritative view -- never usbip port.
    label = config_mod.find_device_name(refreshed.config_doc, dev) or dev.busid
    verified, waited = _poll_host_attached(exe, dev.id, vm.host, label, quiet=bool(getattr(args, "json", False)))
    if verified is None or verified.state != STATE_ATTACHED or verified.client_ip != vm.host:
        last_state = verified.state if verified else "absent from usbipd state"
        raise errors.UsbipdMapperError(
            f"{dev.busid} does not show Attached from {vm.host} on the host after {waited} s "
            f"(last observed state: {last_state}) — the guest's `usbip attach` may have failed silently"
            f"{_force_hint(verified if verified is not None else dev)}",
            detail={
                "id": dev.id,
                "busid": dev.busid,
                "vm": vm.name,
                "state": verified.state if verified else None,
                "client_ip": verified.client_ip if verified else None,
                "forced": verified.forced if verified else dev.forced,
                "waited_seconds": waited,
            },
        )

    # Persist the settled state (history) now that it's confirmed.
    _common.refresh(info)

    # PHASE.md task 4: every successful attach records a lease, so `status`
    # (task 6) has something to show for it -- `permanent` (no expiry) by
    # default, `ttl` when `--ttl` or the matching [[rule]]'s own mode/ttl
    # says so. Recorded after the host-side verification above, never
    # before: a lease with no confirmed attachment behind it would be a
    # record of something that may not have actually happened.
    mode, ttl = _resolve_lease(args, rule_entry)
    lease = leases_mod.Lease(
        id=dev.id,
        busid=dev.busid,
        vm=vm.name,
        mode=mode,
        attached_at=_common.now_iso(),
        expires_at=leases_mod.compute_expiry(mode, ttl),
        boot_id=bootid.current_boot_id(),
    )
    state_path = info.config_dir / store_mod.STATE_FILENAME
    leases_mod.save(state_path, leases_mod.replace(leases_mod.load(state_path), lease))

    data = {
        "id": dev.id,
        "busid": dev.busid,
        "vm": vm.name,
        "client_ip": verified.client_ip,
        "attach_wait_seconds": waited,
        "lease": {"mode": lease.mode, "expires_at": lease.expires_at},
    }
    return result.ok("attach", data, warnings)


def render(data: dict[str, Any]) -> str:
    lease = data["lease"]
    expiry = f"expires {lease['expires_at']}" if lease["expires_at"] else "no expiry"
    return f"{data['busid']}  attached to {data['vm']} ({data['client_ip']})  [{expiry}]"

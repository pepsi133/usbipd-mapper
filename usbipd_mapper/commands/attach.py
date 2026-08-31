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
import time
from typing import Any

from .. import context, errors
from ..common import config as config_mod
from ..common import protect, result, selector
from ..common.device import STATE_ATTACHED, STATE_NOT_SHARED, Device
from ..host import enrollment, ssh, usbipd
from ..host import vm as vm_mod
from . import _common
from . import enroll as enroll_cmd

# Poll budget for verifying from the host's own state after the SSH attach --
# a guest-side `usbip attach` can exit 0 without the device actually landing.
_VERIFY_TIMEOUT = 5.0
_VERIFY_INTERVAL = 0.3


def _resolve_vm(args: argparse.Namespace, dev: Device, doc) -> vm_mod.VmConfig:
    """``--vm`` if given, else the first ``[[rule]]`` matching ``dev`` in
    config order (non-negotiable 5). There is no separate rule *engine* in
    this build -- ``common/config.py``'s ``find_rule_entry`` already does
    the config-order, first-match walk over ``[[rule]]``, and a ``[[rule]]``
    entry in this schema carries nothing (no ``mode``/``ttl``) beyond
    ``match``/``vm`` for :func:`config_mod.validate` to have accepted it."""
    if args.vm:
        return vm_mod.find_vm(doc, args.vm)
    entry = config_mod.find_rule_entry(doc, dev)
    vm_name = entry.get("vm") if entry is not None else None
    if not vm_name:
        raise errors.UsageError(
            f"no --vm given and no [[rule]] in config.toml matches {dev.id} -- pass --vm explicitly, "
            'or add a [[rule]] with match = {...} and vm = "..." for this device',
            detail={"id": dev.id},
        )
    return vm_mod.find_vm(doc, vm_name)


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


def _poll_host_attached(exe, dev_id: str, expected_client_ip: str) -> Device | None:
    """Re-read ``usbipd state`` until ``dev_id`` shows ``Attached`` from
    ``expected_client_ip``, or the poll budget runs out. The host's own view
    is authoritative -- a guest-side ``usbip attach`` can exit 0 without the
    device actually landing."""
    deadline = time.monotonic() + _VERIFY_TIMEOUT
    found: Device | None = None
    while True:
        raw = usbipd.state(exe)
        policy_text = usbipd.policy_list_text(exe)
        devices = [Device.from_raw(r, policy_text) for r in raw]
        found = next((d for d in devices if d.id == dev_id), None)
        if found is not None and found.state == STATE_ATTACHED and found.client_ip == expected_client_ip:
            return found
        if time.monotonic() >= deadline:
            return found
        time.sleep(_VERIFY_INTERVAL)


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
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

    vm = _resolve_vm(args, dev, refreshed.config_doc)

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
        enroll_cmd.handle(argparse.Namespace(selector=args.selector), info)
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
            f"attach in {vm.name} failed: {err.strip() or out.strip()}",
            detail={"vm": vm.name, "rc": rc, "stdout": out, "stderr": err},
        )

    # Verify from the host's own, authoritative view -- never usbip port.
    verified = _poll_host_attached(exe, dev.id, vm.host)
    if verified is None or verified.state != STATE_ATTACHED or verified.client_ip != vm.host:
        raise errors.UsbipdMapperError(
            f"{dev.busid} does not show Attached from {vm.host} on the host after "
            f"{_VERIFY_TIMEOUT}s — the guest's `usbip attach` may have failed silently",
            detail={
                "id": dev.id,
                "busid": dev.busid,
                "vm": vm.name,
                "state": verified.state if verified else None,
                "client_ip": verified.client_ip if verified else None,
            },
        )

    # Persist the settled state (history) now that it's confirmed.
    _common.refresh(info)

    data = {
        "id": dev.id,
        "busid": dev.busid,
        "vm": vm.name,
        "client_ip": verified.client_ip,
    }
    return result.ok("attach", data, warnings)


def render(data: dict[str, Any]) -> str:
    return f"{data['busid']}  attached to {data['vm']} ({data['client_ip']})"

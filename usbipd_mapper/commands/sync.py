"""``usbipd-mapper sync [--vm VM]`` (PHASE.md task 4).

Host is the source of truth for names; this writes the guest's read-only
``cache.json`` (``guest.cache``) over the same SSH hop ``attach`` uses.

**What the guest needs, decided here:** its own identity (the configured
``[[device]]`` names plus the ``vid_pid``/``serial`` match that names them —
never a busid; the guest resolves a device's *live* busid itself, fresh,
from ``usbip list -r`` at attach time, so nothing durable needs to travel)
and the host address it dials back on (``host_ip``). Nothing else. In
particular this must never push an SSH private key (the guest has no reason
to SSH anywhere — the direction is fixed, host to guest, docs/MEASURED.md
"The constraint the whole design rests on") and never anything from
LOCAL.md — both are enforced by construction here: :func:`build_cache_payload`
only ever reads from ``refreshed.config_doc`` (``config.toml``, tracked,
never a lab-identifier file) and ``vm.host_ip``.

Called on demand here, and callers that trigger it as a side effect (a
future ``attach``/``name`` integration) should catch
:class:`errors.UsbipdMapperError` and fold it into a warning rather than
letting an unreachable guest fail an otherwise-successful command — not done
in this phase, since PHASE.md scopes `sync` as its own command only.

Acts, so it uses ``load_strict`` (via ``_common.refresh``) and refuses on a
rejected config, per BUILD.md's fixed strict/lenient boundary.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from .. import context, errors
from ..common import result
from ..host import ssh, vm as vm_mod
from . import _common

CACHE_REMOTE_DIR = "~/.config/usbipd-mapper"
CACHE_REMOTE_PATH = f"{CACHE_REMOTE_DIR}/cache.json"


def cache_devices(refreshed: "_common.Refreshed") -> list[dict[str, Any]]:
    devices = []
    for entry in refreshed.config_doc.get("device", []):
        name = entry.get("name")
        match = dict(entry.get("match", {}))
        vid_pid = match.get("vid_pid")
        if not name or not vid_pid:
            continue
        devices.append({"name": name, "vid_pid": vid_pid, "serial": match.get("serial")})
    return devices


def build_cache_payload(refreshed: "_common.Refreshed", host_ip: str) -> dict[str, Any]:
    return {
        "generated": _common.now_iso(),
        "host_ip": host_ip,
        "devices": cache_devices(refreshed),
    }


def push_to_vm(info: context.RuntimeInfo, refreshed: "_common.Refreshed", vm: vm_mod.VmConfig) -> dict[str, Any]:
    """Push a freshly-built ``cache.json`` to ``vm``. Two round trips rather
    than one shell one-liner: the remote command is quoted token-by-token
    (``host.ssh`` module docstring), which would mangle a shell operator like
    ``&&``/``>`` if this tried to do ``mkdir ... && cat > ...`` in a single
    call — so ``mkdir -p`` and the write (via ``tee``, which takes its target
    as a plain argument rather than a redirection) are two plain commands.
    """
    payload = build_cache_payload(refreshed, vm.host_ip)

    rc, out, err = ssh.run_in_guest(info, vm, ["mkdir", "-p", CACHE_REMOTE_DIR])
    if ssh.is_ssh_level_failure(rc):
        raise ssh.ssh_failure_error(info.context, vm, err)
    if rc != 0:
        raise errors.SshError(
            f"sync to {vm.name} failed creating {CACHE_REMOTE_DIR}: {err.strip() or out.strip()}",
            detail={"vm": vm.name, "rc": rc, "stderr": err.strip()},
        )

    rc, out, err = ssh.run_in_guest(info, vm, ["tee", CACHE_REMOTE_PATH], input_text=json.dumps(payload, indent=2))
    if ssh.is_ssh_level_failure(rc):
        raise ssh.ssh_failure_error(info.context, vm, err)
    if rc != 0:
        raise errors.SshError(
            f"sync to {vm.name} failed writing {CACHE_REMOTE_PATH}: {err.strip() or out.strip()}",
            detail={"vm": vm.name, "rc": rc, "stderr": err.strip()},
        )
    return payload


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    if info.context is context.Context.GUEST:
        # The guest never writes its own cache.json -- there's nothing for
        # `sync` to do here, ever, not just "not yet" (guest.cache module
        # docstring: it only ever reads the file).
        raise errors.UsageError("'sync' is host-only — the guest's cache.json is read-only")

    refreshed = _common.refresh(info)

    explicit = bool(args.vm)
    if explicit:
        vms = [vm_mod.find_vm(refreshed.config_doc, args.vm)]
    else:
        vms = vm_mod.all_vms(refreshed.config_doc)
        if not vms:
            raise errors.UsageError("no [[vm]] entries configured — nothing to sync")

    synced: list[dict[str, Any]] = []
    warnings: list[str] = []
    for target in vms:
        try:
            payload = push_to_vm(info, refreshed, target)
        except errors.UsbipdMapperError as exc:
            # An explicit `sync --vm X` names one target -- a failure there
            # is the whole command failing, same as an explicit `attach`.
            # Syncing *every* configured VM is closer to a sweep: one
            # unreachable guest becomes a warning so the rest still get
            # pushed.
            if explicit:
                raise
            warnings.append(f"{target.name}: sync failed — {exc.message}")
            continue
        synced.append({"vm": target.name, "devices": len(payload["devices"])})

    return result.ok("sync", {"synced": synced}, warnings)


def render(data: dict[str, Any]) -> str:
    if not data["synced"]:
        return "nothing synced"
    return "\n".join(f"synced {e['vm']} ({e['devices']} device name(s))" for e in data["synced"])

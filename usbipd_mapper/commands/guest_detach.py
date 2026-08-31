"""Guest-context ``usbipd-mapper detach <selector>|--all`` (PHASE.md task 3).

Resolution goes through ``attached.json`` (``guest.attached``), not a fresh
``usbip list -r`` — the whole point of tracking port↔busid ourselves is that
``usbip port`` can't answer "which port is this busid on", so a selector is
only useful here once it's turned into an ``id`` we might have a tracked
port for. ``--all`` needs no selector resolution at all: every (reconciled)
tracked entry is a target.
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context, errors
from ..common import result
from ..common import selector
from ..guest import attached, cache, sysfs, usbip


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    if args.all and args.selector:
        raise errors.UsageError("cannot give a selector and --all together")
    if not args.all and not args.selector:
        raise errors.UsageError("missing selector (or pass --all)")

    attached_path = info.config_dir / attached.ATTACHED_FILENAME
    entries, stale, adopted = attached.reconcile(
        attached.load(attached_path), sysfs.device_present, attached.live_imports
    )

    warnings: list[str] = []
    if stale:
        warnings.append(
            f"cleared {len(stale)} stale attached.json entr{'y' if len(stale) == 1 else 'ies'} the "
            "kernel no longer has a matching device for: "
            + ", ".join(f"{e.busid} (port {e.port})" for e in stale)
        )
    if adopted:
        warnings.append(
            f"adopted {len(adopted)} import{'s' if len(adopted) != 1 else ''} this tool didn't "
            "attach itself, now detachable by id: " + ", ".join(f"{e.id} (port {e.port})" for e in adopted)
        )

    if args.all:
        targets = list(entries.values())
    else:
        host_ip = cache.resolve_host_ip(info)
        exe = usbip.find_usbip_binary()
        raw_devices = usbip.list_remote(exe, host_ip)
        devices = usbip.devices_from_remote(raw_devices)
        doc = cache.to_config_doc(cache.load(info.config_dir / cache.CACHE_FILENAME))
        dev = selector.resolve(args.selector, devices, doc)

        entry = entries.get(dev.id)
        if entry is None:
            raise errors.NotAttachedError(
                f"{args.selector} ({dev.busid}) is not tracked as attached by this tool — "
                "nothing in attached.json to detach",
                detail={"id": dev.id, "busid": dev.busid},
            )
        targets = [entry]

    detached: list[dict[str, Any]] = []
    for entry in targets:
        try:
            usbip.detach(entry.port)
        except errors.UsbipdMapperError as exc:
            # One failure in `--all` must not lose track of the others still
            # attached — leave this entry's record in place and keep going.
            warnings.append(f"{entry.busid} (port {entry.port}): detach failed — {exc.message}")
            continue
        del entries[entry.id]
        detached.append({"id": entry.id, "busid": entry.busid, "port": entry.port})

    attached.save(attached_path, entries)
    return result.ok("detach", {"detached": detached}, warnings)


def render(data: dict[str, Any]) -> str:
    if not data["detached"]:
        return "nothing detached"
    return "\n".join(f"detached {e['busid']} (port {e['port']})" for e in data["detached"])

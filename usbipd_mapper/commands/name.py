"""``usbipd-mapper name`` (PHASE.md task 5).

Assigns a friendly name to a device by writing a ``[[device]]`` entry to
``config.toml``, or removes one with ``--clear``. The only thing this phase
writes, and only when the user runs this command.

``name`` acts on config, so it uses ``load_strict`` and refuses to run
against a rejected config (non-negotiable 6, exit 9) -- unlike ``list``/
``match``/``history``, which tolerate one. It refuses to write a match it
cannot make durable (``common/rules.py``, non-negotiable 1), with a distinct
exit code (10) naming the options, before ever touching the file. Written
through tomlkit so comments and formatting on the rest of the file survive
untouched (phase 0.5b proved the round-trip; this must not regress it).
"""

from __future__ import annotations

import argparse
from typing import Any

from .. import context, errors
from ..common import config as config_mod
from ..common import result
from ..common import rules as rules_mod
from ..common import selector
from . import _common


def handle(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    if args.clear and args.name:
        raise errors.UsageError("cannot give a name and --clear together")
    if not args.clear and not args.name:
        raise errors.UsageError("missing name (or pass --clear to remove one)")

    devices, _policy_text = _common.live_devices(info)
    config_path = info.config_dir / config_mod.CONFIG_FILENAME
    doc = config_mod.load_strict(config_path)
    dev = selector.resolve(args.selector, devices, doc)

    if args.clear:
        cleared = config_mod.clear_device_name(doc, dev)
        config_mod.save(config_path, doc)
        return result.ok("name", {"id": dev.id, "busid": dev.busid, "name": None, "cleared": cleared})

    selector.validate_new_name(args.name, doc)
    # Refuse before touching the file: task 5's whole point is that a device
    # with no durable match must never end up with a partial or misleading
    # write (non-negotiable 1). durable_match_for is the only place allowed
    # to decide what gets persisted.
    match = rules_mod.durable_match_for(dev, devices)
    config_mod.set_device_name(doc, dev, match, args.name)
    config_mod.save(config_path, doc)
    return result.ok("name", {"id": dev.id, "busid": dev.busid, "name": args.name, "match": match})


def render(data: dict[str, Any]) -> str:
    if "cleared" in data:
        if data["cleared"]:
            return f"cleared name for {data['id']}"
        return f"{data['id']} had no configured name"
    return f"named {data['id']} as {data['name']!r} (match: {data['match']})"

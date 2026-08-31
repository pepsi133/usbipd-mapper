"""Read-only name cache pushed by the host (PHASE.md task 4, ``sync``), plus
``host_ip`` resolution.

Ported with surgery from the predecessor: its cache also carried a
``ports``/``[[port]]`` list (physical-socket naming). This build dropped
``[[port]]`` entirely (BUILD.md scope table — "physical-socket naming ...
dropped from this build's scope"; ``common/config.py`` rejects a ``[[port]]``
table outright), so there is nothing for that half of the cache to carry —
only ``devices`` survives the port.

The host is the source of truth for names; this module only ever *reads*
``cache.json``, never writes it — writing it is ``commands/sync.py``. Before
the first sync there is no cache file at all, and the guest must still be
usable: BUSID and ``vid:pid``[/serial] selectors work with no cache, and
``host_ip`` falls back to a hand-set value in the guest's own
``config.toml``.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import context, errors

CACHE_FILENAME = "cache.json"
# Deliberately the same filename `common.config` uses on the host, but a
# different, much smaller shape: just a scalar `host_ip` fallback. The guest
# never gets `[[device]]` entries of its own to hand-edit — those come only
# from the host's read-only cache, so there is nothing here for
# `find_device_name` to disagree with.
CONFIG_FILENAME = "config.toml"


@dataclass
class Cache:
    generated: str | None
    host_ip: str | None
    devices: list[dict[str, Any]] = field(default_factory=list)


def load(path: Path) -> Cache | None:
    """Missing file → ``None`` (no sync yet), not an error."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text())
    return Cache(
        generated=raw.get("generated"),
        host_ip=raw.get("host_ip"),
        devices=raw.get("devices", []),
    )


def to_config_doc(cache: Cache | None) -> dict[str, Any]:
    """Reshape a :class:`Cache` into the ``{"device": [...]}`` mapping
    ``common.config.find_device_name`` expects, so selector resolution
    (``common.selector.resolve``) can be reused unmodified on the guest.
    Plain dicts, not ``tomlkit`` objects — nothing here is ever written back
    out, and ``dict.get`` is all ``find_device_name`` uses.

    ``cache is None`` (no sync yet) yields an empty doc: name lookups all
    miss, and selector resolution falls through to BUSID/``vid:pid``, exactly
    as it must pre-sync.
    """
    if cache is None:
        return {}
    devices = []
    for d in cache.devices:
        match: dict[str, str] = {"vid_pid": d["vid_pid"]}
        if d.get("serial"):
            match["serial"] = d["serial"]
        devices.append({"name": d["name"], "match": match})
    return {"device": devices}


def resolve_host_ip(info: context.RuntimeInfo) -> str:
    """The host's TCP-3240 address.

    Precedence: ``cache.json`` (host-pushed, ``sync``) > a hand-set
    ``host_ip = "..."`` scalar in this guest's own ``config.toml`` — the
    stopgap that makes the guest usable before its first sync.
    """
    cache_path = info.config_dir / CACHE_FILENAME
    cache = load(cache_path)
    if cache is not None and cache.host_ip:
        return cache.host_ip

    config_path = info.config_dir / CONFIG_FILENAME
    if config_path.exists():
        # tomllib (stdlib), not tomlkit: the guest is read-only here anyway,
        # so tomlkit's round-trip formatting has nothing to buy — and a
        # guest deploy has no reason to carry a non-stdlib dependency for a
        # file it never writes.
        with config_path.open("rb") as f:
            doc = tomllib.load(f)
        host_ip = doc.get("host_ip")
        if host_ip:
            return str(host_ip)

    raise errors.UsageError(
        "no host_ip known — none pushed yet via cache.json (`sync` on the host), "
        f"and none set by hand: add `host_ip = \"...\"` to {config_path}",
        detail={"cache_path": str(cache_path), "config_path": str(config_path)},
    )

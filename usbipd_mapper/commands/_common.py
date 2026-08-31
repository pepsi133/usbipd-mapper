"""Shared read-only plumbing for ``list`` and ``doctor`` (phase 0).

Both commands need the same three sources — live devices, the raw
``usbipd policy list`` text, and the inherited ``state.json`` — so gathering
them lives in one place. Neither command writes any of it back: phase 0 is
read-only host adoption, so ``config.toml`` and ``state.json`` are loaded
here and never saved (BUILD.md "Phase 0": "Nothing in this phase writes to
the host").
"""

from __future__ import annotations

from dataclasses import dataclass

import tomlkit

from .. import context, errors
from ..common import config as config_mod
from ..common import identity
from ..common import store as store_mod
from ..common.device import Device
from ..host import usbipd


@dataclass
class Snapshot:
    devices: list[Device]
    policy_text: str
    state: store_mod.StateDoc
    # `None` when the config was rejected — see `config_error` for why.
    config_doc: tomlkit.TOMLDocument | None
    config_error: errors.ConfigError | None


def gather(info: context.RuntimeInfo) -> Snapshot:
    """Read live device state and the on-disk records, read-only.

    Raises straight through on a live-host failure (no ``usbipd.exe``, an
    unexpected ``usbipd`` exit) — ``list`` has nothing useful to show
    without live devices. ``doctor`` wraps this call itself so it can still
    report context and config-dir information when the host side is
    unreachable.

    A bad ``config.toml`` does *not* raise here, unlike the live-host case:
    the host this build inherited its config from predates the strict rules
    non-negotiable 6 introduces, and ``doctor`` must report rejected config
    entries rather than dying on them (PHASE.md 0.8) — ``list`` degrades the
    same way, simply showing no configured name until the config is fixed.
    """
    exe = usbipd.find_usbipd_exe()
    raw_devices = usbipd.state(exe)
    policy_text = usbipd.policy_list_text(exe)
    devices = [Device.from_raw(raw, policy_text) for raw in raw_devices]

    state_path = info.config_dir / store_mod.STATE_FILENAME
    state = store_mod.load(state_path)

    config_path = info.config_dir / config_mod.CONFIG_FILENAME
    raw_doc = config_mod.load(config_path)
    try:
        config_mod.assert_valid(raw_doc, config_path)
        config_doc: tomlkit.TOMLDocument | None = raw_doc
        config_error: errors.ConfigError | None = None
    except errors.ConfigError as exc:
        config_doc, config_error = None, exc

    return Snapshot(devices, policy_text, state, config_doc, config_error)


def device_name(snapshot: Snapshot, dev: Device) -> str | None:
    if snapshot.config_doc is None:
        return None
    return config_mod.find_device_name(snapshot.config_doc, dev)


def collision_warnings(devices: list[Device]) -> list[str]:
    """One warning per non-discriminating serial — two live devices sharing
    a ``serial_key`` (e.g. a factory-default CP2102 serial)."""
    warnings = []
    for key, devs in identity.find_collisions(devices).items():
        busids = ", ".join(d.busid for d in devs if d.busid)
        warnings.append(
            f"serial {key!r} is not unique — matches busids {busids}; "
            "a config entry matching on this serial alone cannot tell them apart"
        )
    return warnings

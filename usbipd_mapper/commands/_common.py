"""Shared plumbing for every command that reads device state.

``list``/``doctor``/``match``/``history`` use :func:`gather` — read-only,
loading ``config.toml`` leniently and never touching ``state.json`` (phase 0:
"Nothing in this phase writes to the host"). ``enroll``/``release`` (phase 2)
use :func:`refresh` instead: it merges the live read into ``state.json`` and
saves it, and loads config with :func:`config_mod.load_strict` rather than
tolerating a rejected one, per BUILD.md's fixed strict/lenient boundary
("Which commands are strict is a fixed boundary, not a per-command choice" —
every command that acts uses ``load_strict``). ``enrollment.adopt`` also
depends on this merge having already happened: it looks up the device's own
``state.json`` record by id, which only exists once :func:`refresh` has
written it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import tomlkit

from .. import context, errors
from ..common import config as config_mod
from ..common import identity
from ..common import protect as protect_mod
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


def live_devices(info: context.RuntimeInfo) -> tuple[list[Device], str]:
    """The current ``usbipd state`` snapshot, read-only. Split out of
    :func:`gather` so a command that acts on config (``name``, which must
    use ``load_strict`` rather than ``gather``'s lenient load — non-
    negotiable 6) can still get the same live device read without
    duplicating the ``usbipd`` calls."""
    exe = usbipd.find_usbipd_exe()
    raw_devices = usbipd.state(exe)
    policy_text = usbipd.policy_list_text(exe)
    list_text = usbipd.list_text(exe)
    devices = [Device.from_raw(raw, policy_text, list_text) for raw in raw_devices]
    return devices, policy_text


def protected(doc: tomlkit.TOMLDocument | None) -> dict[str, protect_mod.ProtectedEntry]:
    """The merged protected-device set for ``doc`` (non-negotiable 3) -- the
    built-in denylist alone when ``doc`` is ``None`` (a rejected config
    degrades the same way ``list``/``doctor`` already do: name lookups are
    lost, but the denylist -- being built-in -- is never silently weakened by
    a bad config)."""
    return protect_mod.merge(config_mod.protected_entries(doc) if doc is not None else [])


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
    devices, policy_text = live_devices(info)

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


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class Refreshed:
    devices: list[Device]
    # The whole of state.json, not just its records -- a mutating command
    # must save it back through :func:`~..common.store.save`, which takes a
    # StateDoc (leases/pending/extra included) so nothing this build doesn't
    # model gets dropped on a round trip (non-negotiable 6).
    state: store_mod.StateDoc
    config_doc: tomlkit.TOMLDocument
    config_path: Path
    protected: dict[str, protect_mod.ProtectedEntry]
    # The raw ``usbipd policy list`` text this refresh derived the four-state
    # value from. Kept rather than dropped, since ``host/enrollment.py`` and
    # ``host/policy.py`` need the GUID covering a busid, not just whether one
    # exists, and re-reading it would be a second subprocess call describing
    # the same instant.
    policy_text: str = ""

    @property
    def records(self) -> dict[str, store_mod.HistoryRecord]:
        return self.state.records


def refresh(info: context.RuntimeInfo) -> Refreshed:
    """Read live device state, merge it into history, save, and load config
    strictly.

    Unlike :func:`gather`, this is for a command that is about to *act*
    (``enroll``/``release``): it writes the merged ``state.json`` back so a
    freshly-seen device has a record :func:`~..host.enrollment.adopt` can
    write ``policy_guid`` onto, and it refuses to run at all against a
    rejected config (``config_mod.load_strict``, non-negotiable 6) rather
    than degrading the way the read-only commands do.
    """
    exe = usbipd.find_usbipd_exe()
    raw_devices = usbipd.state(exe)
    policy_text = usbipd.policy_list_text(exe)
    list_text = usbipd.list_text(exe)
    devices = [Device.from_raw(raw, policy_text, list_text) for raw in raw_devices]

    store_path = info.config_dir / store_mod.STATE_FILENAME
    state = store_mod.load(store_path)
    state.records = store_mod.update(state.records, devices, now_iso())
    store_mod.save(store_path, state)

    config_path = info.config_dir / config_mod.CONFIG_FILENAME
    config_doc = config_mod.load_strict(config_path)
    protected = protect_mod.merge(config_mod.protected_entries(config_doc))

    return Refreshed(devices, state, config_doc, config_path, protected, policy_text)

"""``config.toml`` read and strict validation (non-negotiable 6).

Hand-editable, comments preserved — read and written with ``tomlkit`` so a
load is always a safe prelude to a possible future write.

Two rules, because ``config.toml`` and ``state.json`` have different
authors. ``state.json`` (common/store.py) is a machine record, preserved
leniently. ``config.toml`` is human intent: :func:`validate` rejects
anything this build does not support, at load, rather than silently
tolerating it. In particular a ``[[rule]]``'s ``mode`` may only be
``"permanent"`` or ``"ttl"`` (``common/leases.py``, PHASE.md task 4) — the
archive's ``until_reboot``/``once`` modes existed only to tell a daemon
whether to re-attach a lease on its own, and this build has no daemon, so
they are rejected rather than accepted and left inert; and a rule or a
device match keyed on ``location`` or ``busid`` is rejected because an
address is never persisted as identity (non-negotiable 1) — a match may
only use a real serial, or a bare ``vid_pid``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import tomlkit

from .. import errors
from . import leases as leases_mod
from .device import Device
from .identity import is_serial

CONFIG_FILENAME = "config.toml"

# The only match shapes non-negotiable 1 allows: a real serial, or the bare
# model. `location` and `busid` are both addresses, and an address is never
# persisted as identity.
_ALLOWED_MATCH_KEYS = frozenset({"vid_pid", "serial"})
_REJECTED_MATCH_KEYS = frozenset({"location", "busid"})

# Strict means a whitelist, not a denylist of the two keys anyone thought of
# (non-negotiable 6). A key outside these sets is rejected, not ignored --
# an ignored `serail` typo silently widens a serial-scoped match to the bare
# model, which is exactly what non-negotiable 1 forbids.
_ALLOWED_TOP_LEVEL_TABLES = frozenset({"device", "rule", "port", "vm", "protect"})
_ALLOWED_DEVICE_KEYS = frozenset({"name", "match"})
_ALLOWED_RULE_KEYS = frozenset({"name", "match", "vm", "mode", "ttl"})
# host/vm.py's VmConfig (ported with the ssh/attach phase). ssh_key_windows
# and ssh_key_wsl are optional per-context overrides -- one config file is
# shared by the Windows and WSL entry points, but the two need *different*
# key files, so `ssh_key` is the fallback for both (see predecessor
# host/vm.py).
_ALLOWED_VM_KEYS = frozenset({"name", "ssh", "ssh_key", "ssh_key_windows", "ssh_key_wsl", "host_ip"})
# common/protect.py's built-in denylist, extensible from config (non-
# negotiable 3). Same shape as `_ALLOWED_VM_KEYS` -- a whitelist, not a
# denylist of the keys anyone thought of, same as everywhere else in this
# module.
_ALLOWED_PROTECT_KEYS = frozenset({"vid_pid", "reason", "protected"})


def load(path: Path) -> tomlkit.TOMLDocument:
    """Parse ``config.toml``. Missing file -> empty document (first run),
    not an error. Does **not** validate — see :func:`validate`/
    :func:`assert_valid` for that, kept separate so a caller that must
    survive a bad config (``doctor``) can still see what's in the file."""
    if not path.exists():
        return tomlkit.document()
    return tomlkit.parse(path.read_text())


class Rejection:
    """One value :func:`validate` refused, with enough to act on it."""

    __slots__ = ("table", "key", "message")

    def __init__(self, table: str, key: str, message: str) -> None:
        self.table = table
        self.key = key
        self.message = message

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Rejection(table={self.table!r}, key={self.key!r})"


def _check_match_table(table_name: str, entry_name: str | None, match: dict[str, Any]) -> list[Rejection]:
    """Whitelist, not denylist: any key outside ``_ALLOWED_MATCH_KEYS`` is
    rejected, whether it's a known address key (``location``/``busid``,
    which get the non-negotiable-1 explanation) or an outright typo (which
    gets told it isn't recognised at all)."""
    rejections = []
    where = f"[[{table_name}]]" + (f" {entry_name!r}" if entry_name else "")
    if "vid_pid" not in match:
        # closure D2: `_match_matches` compares vid_pid before anything
        # else, so a match table without it can never fire. Accepting it
        # silently would leave the operator with an entry that looks live
        # and matches nothing.
        rejections.append(
            Rejection(
                table_name,
                "vid_pid",
                f"{where} has a match with no vid_pid -- a match without vid_pid matches nothing, "
                "because every match starts by comparing the device's vid:pid. Add "
                'vid_pid = "vvvv:pppp" to the match table (keep serial = "..." to scope it to one unit).',
            )
        )
    for key in match:
        if key in _ALLOWED_MATCH_KEYS:
            continue
        if key in _REJECTED_MATCH_KEYS:
            rejections.append(
                Rejection(
                    table_name,
                    key,
                    f"{where} matches on {key!r}, which is an address, not identity — an address is "
                    f"never persisted as a match (see non-negotiable 1 in BUILD.md). Match on a real "
                    f"serial instead, or drop the key to match the bare {match.get('vid_pid', 'vid_pid')} "
                    "model.",
                )
            )
        else:
            rejections.append(
                Rejection(
                    table_name,
                    key,
                    f"{where} matches on {key!r}, which is not a supported match key -- only "
                    f"{sorted(_ALLOWED_MATCH_KEYS)} are. A typo here would otherwise silently widen the "
                    "match: an unrecognised `serial`-like key is simply absent, and an absent `serial` "
                    "key matches the bare vid_pid model instead of the one device you meant (non-"
                    "negotiable 1). Fix the key name, or drop it to match the bare model on purpose.",
                )
            )
    return rejections


def _check_entry_keys(
    table_name: str, entry_name: str | None, entry: dict[str, Any], allowed: frozenset[str]
) -> list[Rejection]:
    """Whitelist for a ``[[device]]``/``[[rule]]`` entry's own top-level
    keys, same reasoning as :func:`_check_match_table` one level up: a
    typoed field name must be rejected, not silently inert."""
    rejections = []
    where = f"[[{table_name}]]" + (f" {entry_name!r}" if entry_name else "")
    for key in entry:
        if key in allowed:
            continue
        rejections.append(
            Rejection(
                table_name,
                key,
                f"{where} has an unrecognised key {key!r} -- only {sorted(allowed)} are supported in "
                f"[[{table_name}]]. Fix the key name, or remove it.",
            )
        )
    return rejections


def validate(doc: tomlkit.TOMLDocument) -> list[Rejection]:
    """Every unsupported value in ``doc``, found rather than stopping at the
    first one — so a caller that must keep going (``doctor``) can report all
    of them in one pass."""
    rejections: list[Rejection] = []

    for key in doc.keys():
        if key in _ALLOWED_TOP_LEVEL_TABLES:
            continue
        rejections.append(
            Rejection(
                key,
                key,
                f"[[{key}]] is not a recognised top-level table -- only "
                f"{sorted(_ALLOWED_TOP_LEVEL_TABLES)} are. A typo here (e.g. [[divice]] for [[device]]) "
                "would otherwise be silently inert. Fix the table name, or remove it.",
            )
        )

    if "port" in doc:
        rejections.append(
            Rejection(
                "port",
                "port",
                "[[port]] is not supported in this build — physical-socket naming was dropped from v1 "
                "(see README.md). Remove every [[port]] table.",
            )
        )

    for entry in doc.get("vm", []):
        name = entry.get("name")
        rejections.extend(_check_entry_keys("vm", name, entry, _ALLOWED_VM_KEYS))

    for entry in doc.get("protect", []):
        name = entry.get("vid_pid")
        rejections.extend(_check_entry_keys("protect", name, entry, _ALLOWED_PROTECT_KEYS))

    for entry in doc.get("device", []):
        name = entry.get("name")
        rejections.extend(_check_entry_keys("device", name, entry, _ALLOWED_DEVICE_KEYS))
        rejections.extend(_check_match_table("device", name, dict(entry.get("match", {}))))

    vm_names = {e.get("name") for e in doc.get("vm", []) if e.get("name")}
    for entry in doc.get("rule", []):
        name = entry.get("name")
        rejections.extend(_check_entry_keys("rule", name, entry, _ALLOWED_RULE_KEYS))
        rejections.extend(_check_match_table("rule", name, dict(entry.get("match", {}))))
        where = f"[[rule]] {name!r}" if name else "[[rule]]"
        vm_name = entry.get("vm")
        if vm_name is not None and vm_name not in vm_names:
            # closure D9: `attach` resolves the rule's vm through
            # host/vm.py's find_vm, which used to be the first place a
            # mistyped name surfaced -- at attach time, after the device
            # was already resolved. Human intent, so it fails at load.
            known = f"the configured [[vm]] names are {sorted(vm_names)}" if vm_names else "no [[vm]] is configured"
            rejections.append(
                Rejection(
                    "rule",
                    "vm",
                    f"{where} sets vm = {vm_name!r}, but no [[vm]] entry has that name -- {known}. "
                    "Fix the rule's vm, or add a [[vm]] with that name.",
                )
            )
        mode = entry.get("mode")
        if mode is not None and mode not in leases_mod.MODES:
            # Whitelist, not "not one of the two I thought of" -- the
            # archive had two more modes (`until_reboot`/`once`) whose only
            # reason to exist was telling a daemon whether to re-attach a
            # lease on its own; there is no daemon in this build (PHASE.md
            # "Explicitly NOT in this phase") and no plan to add one that
            # would act on them, so they are rejected the same as a typo,
            # not silently accepted and left inert (non-negotiable 6: "do
            # not accept a config value nothing implements yet").
            rejections.append(
                Rejection(
                    "rule",
                    "mode",
                    f"{where} sets mode = {mode!r}, which is not a supported mode -- only "
                    f"{sorted(leases_mod.MODES)} are. A rule with no mode line defaults to a permanent "
                    "lease (attached with no expiry) unless --ttl is given on the command line. Fix the "
                    "mode value, or remove the mode line.",
                )
            )
        elif mode == leases_mod.MODE_TTL and not leases_mod.is_duration(entry.get("ttl")):
            # `ttl` is mandatory once `mode = "ttl"` is chosen -- `attach`
            # has nothing to fall back to (leases.compute_expiry raises on
            # exactly this), so catching it at config load names the file
            # and the fix instead of surfacing as an `attach`-time crash.
            rejections.append(
                Rejection(
                    "rule",
                    "ttl",
                    f"{where} sets mode = \"ttl\" but ttl = {entry.get('ttl')!r} is missing or not a "
                    f"duration -- {leases_mod.DURATION_HINT}.",
                )
            )
        elif mode != leases_mod.MODE_TTL and "ttl" in entry:
            # A `ttl` line only means something paired with `mode = "ttl"` --
            # accepting it alone would silently do nothing, which non-
            # negotiable 6 forbids just as much as accepting an unsupported
            # mode would.
            rejections.append(
                Rejection(
                    "rule",
                    "ttl",
                    f"{where} sets ttl = {entry.get('ttl')!r} but not mode = \"ttl\" -- a ttl line only "
                    'takes effect paired with mode = "ttl". Add the mode line, or remove ttl.',
                )
            )

    return rejections


def assert_valid(doc: tomlkit.TOMLDocument, path: Path) -> None:
    """Raise :class:`errors.ConfigError` naming the first rejection found,
    the file, and the remedy — with every rejection in ``detail`` so a
    ``--json`` caller sees the whole picture, not just the first hit."""
    rejections = validate(doc)
    if not rejections:
        return
    first = rejections[0]
    raise errors.ConfigError(
        f"{path}: {first.message}",
        detail={
            "file": str(path),
            "violations": [{"table": r.table, "key": r.key, "message": r.message} for r in rejections],
        },
    )


def load_strict(path: Path) -> tomlkit.TOMLDocument:
    """:func:`load` then :func:`assert_valid` in one call, for a caller that
    has no reason to tolerate a bad config."""
    doc = load(path)
    assert_valid(doc, path)
    return doc


def _match_matches(match: dict[str, Any], dev: Device) -> bool:
    """Does ``match`` (already known to use only allowed keys) describe
    ``dev``? A ``serial`` key must equal the device's real serial; with no
    ``serial`` key, ``vid_pid`` alone matches every device of that model —
    the documented, honest limitation for a device with no discriminating
    serial (non-negotiable 1)."""
    if match.get("vid_pid") != dev.vid_pid:
        return False
    if "serial" in match:
        return is_serial(dev.serial) and match["serial"] == dev.serial
    return True


def find_device_entry(doc: tomlkit.TOMLDocument, dev: Device) -> Any | None:
    """The first ``[[device]]`` entry matching ``dev``, in file order, or
    ``None`` (non-negotiable 5: config order, first match wins).

    An entry whose ``match`` uses a rejected key (``location``/``busid``) is
    skipped rather than raising — this lookup must keep working for every
    compliant entry even when ``list`` is reading a config phase 0.5 has not
    rewritten yet, per PHASE.md 0.8.
    """
    for entry in doc.get("device", []):
        match = dict(entry.get("match", {}))
        if _REJECTED_MATCH_KEYS & match.keys():
            continue
        if _match_matches(match, dev):
            return entry
    return None


def find_device_name(doc: tomlkit.TOMLDocument, dev: Device) -> str | None:
    """The ``[[device]]`` name for ``dev``, or ``None``. See
    :func:`find_device_entry`."""
    entry = find_device_entry(doc, dev)
    return entry.get("name") if entry is not None else None


def find_rule_entry(doc: tomlkit.TOMLDocument, dev: Device) -> Any | None:
    """The first ``[[rule]]`` entry matching ``dev``, in file order, or
    ``None`` -- same matching and same rejected-key skip as
    :func:`find_device_entry`, since a rule's ``match`` table uses the exact
    same schema."""
    for entry in doc.get("rule", []):
        match = dict(entry.get("match", {}))
        if _REJECTED_MATCH_KEYS & match.keys():
            continue
        if _match_matches(match, dev):
            return entry
    return None


def is_model_wide(entry: Any) -> bool:
    """Does ``entry`` (a ``[[device]]``/``[[rule]]`` entry) match on the bare
    ``vid_pid`` alone -- covering every device of that model, not just one
    (non-negotiable 1)? A ``match`` with a ``serial`` key is scoped to one
    unit; without one, it isn't."""
    return "serial" not in dict(entry.get("match", {}))


def all_names(doc: tomlkit.TOMLDocument) -> set[str]:
    """Every ``[[device]]`` name already in use -- the set a new name must
    not collide with."""
    return {e.get("name") for e in doc.get("device", []) if e.get("name")}


def protected_entries(doc: tomlkit.TOMLDocument) -> list[dict[str, Any]]:
    return [dict(e) for e in doc.get("protect", [])]


def _aot(doc: tomlkit.TOMLDocument, key: str) -> Any:
    if key not in doc:
        doc[key] = tomlkit.aot()
    return doc[key]


def set_device_name(doc: tomlkit.TOMLDocument, dev: Device, match: dict[str, str], name: str) -> None:
    """Add or overwrite the ``[[device]]`` entry naming ``dev``.

    ``match`` is the durable match to persist -- built by
    ``common.rules.durable_match_for``, which is the only place allowed to
    decide it (non-negotiable 1: a caller here never invents a busid/location
    fallback of its own).
    """
    entry = find_device_entry(doc, dev)
    if entry is not None:
        entry["name"] = name
        return
    table = tomlkit.table()
    table["name"] = name
    match_table = tomlkit.inline_table()
    for key, value in match.items():
        match_table[key] = value
    table["match"] = match_table
    aot = _aot(doc, "device")
    if len(aot):
        # A blank line between entries -- appending flush against the
        # previous `[[device]]` table is valid TOML but reads as one run-on
        # block once there are more than one or two (PHASE.md P1-2).
        aot[-1].add(tomlkit.nl())
    aot.append(table)


def clear_device_name(doc: tomlkit.TOMLDocument, dev: Device) -> bool:
    """Remove ``dev``'s ``[[device]]`` entry, if any. Returns whether one existed."""
    devices = doc.get("device")
    if not devices:
        return False
    for i, entry in enumerate(devices):
        if _match_matches(dict(entry.get("match", {})), dev):
            del devices[i]
            return True
    return False


def save(path: Path, doc: tomlkit.TOMLDocument) -> None:
    """Atomic write via temp-file + ``os.replace`` (mirrors ``common.store``
    -- Windows and WSL share this directory, see ``context.py``). Written
    with ``tomlkit.dumps`` so comments and formatting survive untouched
    (non-negotiable-adjacent: ``name`` is the only command in this phase that
    writes ``config.toml``, and a human hand-edited it)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp_path.write_text(tomlkit.dumps(doc))
    os.replace(tmp_path, path)

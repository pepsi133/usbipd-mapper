"""``config.toml`` read and strict validation (non-negotiable 6).

Hand-editable, comments preserved — read and written with ``tomlkit`` so a
load is always a safe prelude to a possible future write.

Two rules, because ``config.toml`` and ``state.json`` have different
authors. ``state.json`` (common/store.py) is a machine record, preserved
leniently. ``config.toml`` is human intent: :func:`validate` rejects
anything this build does not support, at load, rather than silently
tolerating it. In particular ``mode = "permanent"`` is daemon-only and this
build has no daemon, so tolerating it would leave an operator believing a
mapping is live when nothing will ever act on it; and a rule or a device
match keyed on ``location`` or ``busid`` is rejected because an address is
never persisted as identity (non-negotiable 1) — a match may only use a real
serial, or a bare ``vid_pid``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import tomlkit

from .. import errors
from .device import Device
from .identity import is_serial

CONFIG_FILENAME = "config.toml"

# The only match shapes non-negotiable 1 allows: a real serial, or the bare
# model. `location` and `busid` are both addresses, and an address is never
# persisted as identity.
_ALLOWED_MATCH_KEYS = frozenset({"vid_pid", "serial"})
_REJECTED_MATCH_KEYS = frozenset({"location", "busid"})

# Daemon-only; there is no daemon in this build (see non-negotiable 6).
_REJECTED_MODE = "permanent"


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
    rejections = []
    for key in _REJECTED_MATCH_KEYS & match.keys():
        where = f"[[{table_name}]]" + (f" {entry_name!r}" if entry_name else "")
        rejections.append(
            Rejection(
                table_name,
                key,
                f"{where} matches on {key!r}, which is an address, not identity — an address is never "
                f"persisted as a match (see non-negotiable 1 in BUILD.md). Match on a real serial instead, "
                f"or drop the key to match the bare {match.get('vid_pid', 'vid_pid')} model.",
            )
        )
    return rejections


def validate(doc: tomlkit.TOMLDocument) -> list[Rejection]:
    """Every unsupported value in ``doc``, found rather than stopping at the
    first one — so a caller that must keep going (``doctor``) can report all
    of them in one pass."""
    rejections: list[Rejection] = []

    if doc.get("port"):
        rejections.append(
            Rejection(
                "port",
                "port",
                "[[port]] is not supported in this build — physical-socket naming was dropped from v1 "
                "(see README.md). Remove every [[port]] table.",
            )
        )

    for entry in doc.get("device", []):
        rejections.extend(_check_match_table("device", entry.get("name"), dict(entry.get("match", {}))))

    for entry in doc.get("rule", []):
        name = entry.get("name")
        rejections.extend(_check_match_table("rule", name, dict(entry.get("match", {}))))
        if entry.get("mode") == _REJECTED_MODE:
            where = f"[[rule]] {name!r}" if name else "[[rule]]"
            rejections.append(
                Rejection(
                    "rule",
                    "mode",
                    f'{where} has mode = "permanent", which is daemon-only — there is no daemon in this '
                    f"build, so a permanent mapping would never be acted on. Use mode = \"ttl\" with a "
                    f'--ttl, or remove the mode line and re-enroll on demand.',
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


def find_device_name(doc: tomlkit.TOMLDocument, dev: Device) -> str | None:
    """The ``[[device]]`` name for ``dev``, or ``None``.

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
            return entry.get("name")
    return None

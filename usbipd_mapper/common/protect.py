"""Built-in protected-device denylist + config merge (non-negotiable 3).

Keyed on ``vid_pid``, not busid, so protection survives a re-plug into a
different socket -- an address is never how a protected device is
identified either. Nothing here enforces anything itself; this module only
answers "is it protected, and why" for a device a caller already has. It is
not consulted for a refusal yet -- there is no bind/attach path in this
phase -- but is available for ``match`` to report starting this phase, and
every future mutation entry point checks it (non-negotiable 3: "Check it at
every mutation entry point, not only enroll").

**No CLI flag may bypass this.** Extending or disabling an entry is a config
edit only (``protected = false`` in a ``[[protect]]`` table overriding a
built-in entry by ``vid_pid``) -- see ``common/config.py``'s ``protect``
schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Verified against the real host (LOCAL.md, gitignored -- these vid_pid
# values are model ids, not lab identifiers, and are fine to carry here by
# design: BUILD.md "Repo hygiene").
BUILTIN: list[dict[str, Any]] = [
    {
        "vid_pid": "046d:c539",
        "reason": "the host's mouse receiver -- bind it away and there is no pointer left to undo it with",
        "protected": True,
    },
    {
        "vid_pid": "29ea:0102",
        "reason": "the host's keyboard -- bind it away and there is no way left to type, or to answer the UAC prompt that would undo it",
        "protected": True,
    },
    {
        "vid_pid": "051d:0002",
        "reason": "USB UPS -- the host loses UPS monitoring and shutdown signalling while bound",
        "protected": True,
    },
    {
        "vid_pid": "0b95:1790",
        "reason": "backs the vSwitch carrying the lab data plane",
        "protected": True,
    },
    {
        "vid_pid": "0bda:8153",
        "reason": "host primary network uplink",
        "protected": True,
    },
]


@dataclass(frozen=True)
class ProtectedEntry:
    vid_pid: str
    reason: str
    protected: bool
    source: str  # "builtin" or "config"


def merge(config_entries: list[dict[str, Any]]) -> dict[str, ProtectedEntry]:
    """Merge :data:`BUILTIN` with a config's ``[[protect]]`` entries.

    A config entry naming a ``vid_pid`` already in :data:`BUILTIN` overrides
    it in place -- this is how ``protected = false`` disables a built-in
    entry; any other ``vid_pid`` is added.
    """
    merged: dict[str, ProtectedEntry] = {
        e["vid_pid"]: ProtectedEntry(vid_pid=e["vid_pid"], reason=e["reason"], protected=e["protected"], source="builtin")
        for e in BUILTIN
    }
    for e in config_entries:
        vid_pid = e.get("vid_pid")
        if not vid_pid:
            continue
        merged[vid_pid] = ProtectedEntry(
            vid_pid=vid_pid,
            reason=e.get("reason", ""),
            protected=bool(e.get("protected", True)),
            source="config",
        )
    return merged


def is_protected(vid_pid: str, merged: dict[str, ProtectedEntry]) -> tuple[bool, str | None]:
    """``(protected, reason)`` for a ``vid:pid`` against an already-merged set."""
    entry = merged.get(vid_pid)
    if entry is None or not entry.protected:
        return False, None
    return True, entry.reason

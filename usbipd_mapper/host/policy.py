"""``usbipd policy`` argv building + GUID lookup.

Both ``policy add`` and ``policy remove`` need Administrator (docs/MEASURED.md
"Privilege boundary"), so this module never runs anything itself — it only
builds the ``usbipd`` argv for a future elevation helper (phase 2) and parses
the unelevated ``policy list`` text (``host.usbipd.policy_list_text``) to
find a rule's GUID. Nothing here executes a subprocess.

Policy rules are identified by GUID only. Losing the mapping from a GUID to
the device it was created for is exactly the failure non-negotiable 2 exists
to catch — see ``commands/doctor.py``, which is what reads this module in
phase 0.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# Shapes, not columns. `usbipd policy list` prints a fixed-width table whose
# empty cells are blanks, so `line.split()` yields a rule's populated values
# in order and nothing else — a busid-scoped rule gives
# `[guid, "Allow", "AutoBind", "3-3"]` and a hardware-id one gives
# `[guid, "Allow", "AutoBind", "10c4:ea60"]`. Telling those apart by position
# is impossible; by shape it is trivial, and it is the same stance
# `common.device.policy_allows` already takes (the column layout isn't
# documented upstream — see `host.usbipd.policy_list_text`).
_BUSID_RE = re.compile(r"^\d+-\d+$")
_VID_PID_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$")


def add_args(busid: str) -> list[str]:
    """``policy add --effect Allow --operation AutoBind --busid <B>``.

    Always ``--busid``, never ``--hardware-id`` — a VID:PID-wide rule would
    allow *every* device of that model, including one plugged in later.
    Nothing in this build's CLI surface asks for that, so it isn't exposed.
    """
    return ["policy", "add", "--effect", "Allow", "--operation", "AutoBind", "--busid", busid]


def remove_args(guid: str) -> list[str]:
    """``policy remove --guid <G>``."""
    return ["policy", "remove", "--guid", guid]


def bind_force_args(busid: str) -> list[str]:
    """``bind --busid <B> --force`` (closure D5, ``enroll --force``). A
    forced bind takes the device from its Windows driver, which is what a
    guest attach against a plain ``Shared`` device can fail on. Elevated,
    and only ever run when the operator asked for it."""
    return ["bind", "--busid", busid, "--force"]


def find_guid(policy_text: str, busid: str | None, vid_pid: str) -> str | None:
    """The GUID of the rule matching ``busid`` or ``vid_pid`` in ``usbipd
    policy list`` output, or ``None`` if no rule matches. See
    :func:`find_guid_matched` for the busid/vid_pid distinction.
    """
    guid, _ = find_guid_matched(policy_text, busid, vid_pid)
    return guid


@dataclass(frozen=True)
class PolicyRule:
    """One row of ``usbipd policy list``, as far as this tool cares.

    ``busid`` and ``vid_pid`` are what the rule is *scoped to*, and exactly
    one of them is set on any rule ``usbipd`` accepted: ``policy add`` takes
    ``--busid`` or ``--hardware-id`` and nothing else (usbipd-win 5.3.0).
    Which of the two a GUID carries decides who a reboot can move it onto: a
    ``busid`` rule follows the socket and a hardware-id rule follows the
    model, so only the first can end up covering a different physical device
    after a reboot (see docs/MEASURED.md "Bus addressing").
    """

    guid: str
    busid: str | None = None
    vid_pid: str | None = None
    tokens: tuple[str, ...] = ()


def parse(policy_text: str) -> list[PolicyRule]:
    """Every rule in ``usbipd policy list`` output, in the order printed.

    A line is a rule iff its first whitespace-separated token is GUID-shaped,
    which skips the header and the trailing blanks without needing to know
    the column layout.
    """
    rules: list[PolicyRule] = []
    for line in policy_text.splitlines():
        parts = line.split()
        if not parts or not _GUID_RE.match(parts[0]):
            continue
        rest = tuple(parts[1:])
        rules.append(
            PolicyRule(
                guid=parts[0],
                busid=next((t for t in rest if _BUSID_RE.match(t)), None),
                vid_pid=next((t for t in rest if _VID_PID_RE.match(t)), None),
                tokens=rest,
            )
        )
    return rules


def rule_for_guid(policy_text: str, guid: str | None) -> PolicyRule | None:
    """The rule carrying ``guid``, or ``None`` if no rule does any more —
    which is what a ``policy_guid`` still recorded in ``state.json`` for a
    rule someone removed outside this tool looks like."""
    if not guid:
        return None
    return next((rule for rule in parse(policy_text) if rule.guid.lower() == guid.lower()), None)


def find_guid_matched(policy_text: str, busid: str | None, vid_pid: str) -> tuple[str | None, bool]:
    """Like :func:`find_guid`, but also says whether the match came from the
    ``vid_pid`` fallback rather than an exact ``busid`` rule.

    This tool only ever creates ``--busid`` rules, but a user-created
    ``--hardware-id`` rule for the same VID:PID matches on ``vid_pid`` too —
    and that rule covers every device of that model, not just this one.
    Two passes: a ``busid`` match always wins; ``vid_pid`` is only the
    fallback when no ``busid`` rule exists, so a caller that cares (namely
    ``release``, in a later phase) can warn before removing a rule wider
    than the one device it means to touch.

    Matched against :func:`parse`'s rules rather than fixed column offsets:
    ``usbipd`` has no ``--json`` for policies and the exact layout isn't
    documented upstream (same reasoning as ``common.device.policy_allows``).

    Returns ``(guid, used_vid_pid_fallback)`` — ``(None, False)`` if nothing
    matches.
    """
    busid_guid: str | None = None
    vid_pid_guid: str | None = None
    for rule in parse(policy_text):
        if busid and busid_guid is None and busid in rule.tokens:
            busid_guid = rule.guid
        elif vid_pid and vid_pid_guid is None and vid_pid in rule.tokens:
            vid_pid_guid = rule.guid
    if busid_guid is not None:
        return busid_guid, False
    if vid_pid_guid is not None:
        return vid_pid_guid, True
    return None, False

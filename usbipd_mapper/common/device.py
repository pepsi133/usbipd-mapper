"""``Device`` dataclass and four-state derivation.

``usbipd state`` does not give the four-state value directly — derive it and
cross-check against ``usbipd policy list``. Per docs/MEASURED.md, ``Allowed``
is byte-identical to ``NotShared`` in ``usbipd state`` JSON; only
``usbipd policy list`` tells them apart.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import identity

_INSTANCE_ID_RE = re.compile(r"VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})\\(.*)$")

STATE_ATTACHED = "Attached"
STATE_SHARED = "Shared"
STATE_ALLOWED = "Allowed"
STATE_NOT_SHARED = "NotShared"


def parse_instance_id(instance_id: str) -> tuple[str, str, str | None]:
    """Pull ``(vid, pid, serial)`` (lowercase vid/pid) out of a Windows
    InstanceId like ``USB\\VID_10C4&PID_EA60\\0001``.

    Not every InstanceId matches (root hubs etc.) — those get empty
    vid/pid and a ``None`` serial rather than raising; a device we can't
    fully parse should still show up in the listing.
    """
    match = _INSTANCE_ID_RE.search(instance_id)
    if not match:
        return "", "", None
    vid, pid, serial = match.groups()
    return vid.lower(), pid.lower(), serial


def display_serial(serial: str | None) -> str:
    """Shorten a long serial/port-path for the table, e.g. ``…04ED``. A port
    path (contains ``&``) is exactly the kind of long value this exists
    for."""
    if not serial:
        return "-"
    if len(serial) > 6:
        return "…" + serial[-4:]
    return serial


def policy_allows(policy_text: str, busid: str | None, vid_pid: str) -> bool:
    """Does ``usbipd policy list`` output contain a rule for this device?

    Matched as a whole word/token against the raw policy text rather than a
    parsed table, since ``usbipd`` has no ``--json`` for policies and the
    exact column layout is not documented (see ``host.usbipd.policy_list_text``).
    A device matches if its BusId or ``vid:pid`` appears as a standalone
    token anywhere in the output.
    """
    for term in (busid, vid_pid):
        if not term:
            continue
        pattern = r"(?<![\w:-])" + re.escape(term) + r"(?![\w:-])"
        if re.search(pattern, policy_text, re.IGNORECASE):
            return True
    return False


@dataclass(frozen=True)
class Device:
    id: str  # canonical id: identity.canonical_id(...)
    instance_id: str
    busid: str | None
    vid: str
    pid: str
    serial: str | None  # may be a real serial OR a Windows port path — see is_serial
    description: str
    client_ip: str | None
    persisted_guid: str | None
    state: str
    is_serial: bool = False  # True iff `serial` is a real serial, not a port path

    @property
    def connected(self) -> bool:
        """Physically present right now — a persisted-but-absent device
        (``BusId: null``) is not."""
        return self.busid is not None

    @property
    def vid_pid(self) -> str:
        return f"{self.vid}:{self.pid}"

    @classmethod
    def from_raw(cls, raw: dict, policy_text: str) -> "Device":
        instance_id = raw.get("InstanceId", "")
        vid, pid, serial = parse_instance_id(instance_id)
        busid = raw.get("BusId")
        client_ip = raw.get("ClientIPAddress")
        persisted_guid = raw.get("PersistedGuid")

        if client_ip:
            state = STATE_ATTACHED
        elif persisted_guid:
            state = STATE_SHARED
        elif policy_allows(policy_text, busid, f"{vid}:{pid}" if vid else ""):
            state = STATE_ALLOWED
        else:
            state = STATE_NOT_SHARED

        return cls(
            id=identity.canonical_id(vid, pid, serial, busid),
            instance_id=instance_id,
            busid=busid,
            vid=vid,
            pid=pid,
            serial=serial,
            description=raw.get("Description") or "",
            client_ip=client_ip,
            persisted_guid=persisted_guid,
            state=state,
            is_serial=identity.is_serial(serial),
        )

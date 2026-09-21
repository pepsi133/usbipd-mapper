"""Subprocess wrapper around the guest's ``usbip`` binary (PHASE.md task 3).

Two privilege tiers, matched to docs/MEASURED.md "Guest side":

- ``usbip list -r <host_ip>`` needs no privilege at all — run bare.
- ``usbip attach`` / ``detach`` / ``port`` need root, granted via a narrow
  ``sudoers.d`` rule the guest is provisioned with out of band (not part of
  this repo — see SECURITY.md "Guest-side privilege"). That rule is pinned to the literal path
  ``/usr/sbin/usbip``, so the privileged calls here use that exact path
  rather than whatever ``list -r`` resolved — a different binary path (e.g.
  one found via ``PATH``) would not match the sudoers rule and ``sudo -n``
  would fall back to declining rather than working.

``usbip port``'s own busid/remote-host reporting is unreliable
(docs/MEASURED.md "Guest side": "it under-reports and over-reports"). Only
the ``Port NN:`` line numbers are trusted here — used to notice which port a
fresh ``attach`` landed on by diffing the in-use set before/after, never to
recover which busid a port holds. That mapping is ours to keep, in
``guest.attached``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .. import errors
from ..common import identity
from ..common.device import Device, STATE_ALLOWED

# The path the sudoers.d grant is pinned to. Privileged calls always use this
# literal path, never a PATH-resolved one — see module docstring.
PRIVILEGED_USBIP_PATH = Path("/usr/sbin/usbip")

_SUDO_PASSWORD_NEEDED = "a password is required"

# The ``(vid:pid)`` suffix is optional (D14): ``usbip list -r`` formats the
# header into a fixed-size buffer, so a long vendor/product string is cut
# off before the suffix. The InstanceId line that follows carries the same
# vid/pid and fills the gap.
_HEADER_RE = re.compile(r"^\s*(\S+):\s(.+?)(?:\s\(([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\))?\s*$")
_INSTANCE_ID_RE = re.compile(r"^USB\\VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})\\(.*)$")
_PORT_RE = re.compile(r"^Port (\d+):")
_LOCAL_BUSID_RE = re.compile(r"^\s*(\d+-\d+)\s*->")


def find_usbip_binary() -> Path:
    """Locate ``usbip`` for the *unprivileged* ``list -r`` call.

    docs/MEASURED.md: ``usbip-utils`` 2.0 at ``/usr/sbin/usbip``. Prefer the
    pinned path so this agrees with the privileged calls; fall back to
    ``PATH`` lookup for a guest whose layout differs.
    """
    if PRIVILEGED_USBIP_PATH.exists():
        return PRIVILEGED_USBIP_PATH
    found = shutil.which("usbip")
    if found:
        return Path(found)
    raise errors.UsbipNotFoundError(
        "usbip not found at /usr/sbin/usbip or on PATH — is usbip-utils installed?",
        detail={"expected_path": str(PRIVILEGED_USBIP_PATH)},
    )


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True)


def _run_unprivileged(exe: Path, args: list[str]) -> str:
    proc = _run([str(exe), *args])
    if proc.returncode != 0:
        raise errors.UsbipCallError(
            f"usbip {' '.join(args)} failed: {proc.stderr.strip() or proc.returncode}",
            detail={"command": args, "returncode": proc.returncode, "stderr": proc.stderr.strip()},
        )
    return proc.stdout


def _run_privileged(args: list[str]) -> str:
    """``sudo -n /usr/sbin/usbip <args>``. Never prompts (``-n``) — a missing
    or misconfigured sudoers grant must fail loud, not hang waiting for a
    password that will never arrive on an unattended call."""
    proc = _run(["sudo", "-n", str(PRIVILEGED_USBIP_PATH), *args])
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        if _SUDO_PASSWORD_NEEDED in stderr:
            raise errors.AccessDeniedError(
                "sudo declined to run usbip without a password — the "
                f"{PRIVILEGED_USBIP_PATH} NOPASSWD grant is missing or doesn't match "
                '(see SECURITY.md "Guest-side privilege", or `doctor` for a diagnosis)',
                detail={"command": args, "stderr": stderr},
            )
        raise errors.UsbipCallError(
            f"usbip {' '.join(args)} failed: {stderr or proc.returncode}",
            detail={"command": args, "returncode": proc.returncode, "stderr": stderr},
        )
    return proc.stdout


def list_remote(exe: Path, host_ip: str) -> list[dict[str, Any]]:
    """Parse ``usbip list -r <host_ip>`` into per-device dicts.

    Shape (docs/MEASURED.md "Guest side"):

        Exportable USB devices
        ======================
         - 192.0.2.10
                3-3: Silicon Labs : CP210x UART Bridge (10c4:ea60)
                   : USB\\VID_10C4&PID_EA60\\0001
                   : (Defined at Interface level) (00/00/00)
                   :  0 - Vendor Specific Class / ...

    Only the header line (busid, description, vid:pid) and the InstanceId
    line (serial) are parsed; the interface descriptor lines are ignored —
    interface layout is read from sysfs after attach instead (guest.sysfs).

    A header whose product string was truncated has no ``(vid:pid)`` suffix
    (D14). The vid/pid then come from the InstanceId line. A device with
    neither source is skipped, as before.
    """
    raw = _run_unprivileged(exe, ["list", "-r", host_ip])

    devices: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def finish(entry: dict[str, Any] | None) -> None:
        # No vid/pid from either the header suffix or an InstanceId line:
        # nothing to identify the device by, so drop it.
        if entry is not None and entry["vid"] is not None:
            devices.append(entry)

    for line in raw.splitlines():
        header = _HEADER_RE.match(line)
        if header:
            finish(current)
            busid, description, vid, pid = header.groups()
            current = {
                "busid": busid,
                "description": description,
                "vid": vid.lower() if vid else None,
                "pid": pid.lower() if pid else None,
                "serial": None,
            }
            continue
        if current is not None and current["serial"] is None:
            stripped = line.strip()
            if stripped.startswith(":"):
                stripped = stripped[1:].strip()
            instance = _INSTANCE_ID_RE.match(stripped)
            if instance:
                vid, pid, tail = instance.groups()
                if current["vid"] is None:
                    current["vid"] = vid.lower()
                    current["pid"] = pid.lower()
                current["serial"] = tail or None
    finish(current)
    return devices


def devices_from_remote(raw_devices: list[dict[str, Any]]) -> list[Device]:
    """Build ``Device`` records from :func:`list_remote`'s output.

    The guest cannot see the host's real four-state value — only that the
    host currently exports the device, which by definition means at least
    ``Allowed``. ``STATE_ALLOWED`` is used as that floor rather than
    inventing a guest-only state string; it is not a claim the device isn't
    actually ``Shared``/``Attached`` on the host right now.
    """
    out = []
    for raw in raw_devices:
        vid, pid, serial, busid = raw["vid"], raw["pid"], raw["serial"], raw["busid"]
        instance_id = f"USB\\VID_{vid.upper()}&PID_{pid.upper()}\\{serial or ''}"
        out.append(
            Device(
                id=identity.canonical_id(vid, pid, serial, busid),
                instance_id=instance_id,
                busid=busid,
                vid=vid,
                pid=pid,
                serial=serial,
                description=raw["description"],
                client_ip=None,
                persisted_guid=None,
                state=STATE_ALLOWED,
                is_serial=identity.is_serial(serial),
            )
        )
    return out


def ports_in_use() -> set[str]:
    """The set of currently-occupied local vhci port numbers, e.g. ``{"00"}``.

    Only the ``Port NN:`` line numbers are parsed — see module docstring for
    why nothing else from ``usbip port`` is trusted.
    """
    raw = _run_privileged(["port"])
    return {m.group(1) for line in raw.splitlines() if (m := _PORT_RE.match(line))}


def imported_local_busids() -> dict[str, str]:
    """``{port: local_busid}`` for every currently-imported vhci device,
    e.g. ``{"00": "1-1"}``.

    PHASE.md task 2 (``guest.attached``'s adopt path): only the ``Port NN:``
    header (already trusted — :func:`ports_in_use`) and the local-busid line
    beneath it (``"1-1 -> unknown host, remote port and remote busid"``) are
    read. The vendor/product line above that is never parsed here — that is
    exactly the device-identity text docs/MEASURED.md calls unreliable. The
    local busid is used only as a pointer into sysfs
    (``guest.sysfs.device_at``), which re-derives vid/pid/serial
    independently.
    """
    raw = _run_privileged(["port"])
    result: dict[str, str] = {}
    current_port: str | None = None
    for line in raw.splitlines():
        header = _PORT_RE.match(line)
        if header:
            current_port = header.group(1)
            continue
        if current_port is None:
            continue
        local = _LOCAL_BUSID_RE.match(line)
        if local:
            result[current_port] = local.group(1)
            current_port = None  # one local-busid line per port block
    return result


def attach(host_ip: str, busid: str, port_poll_timeout: float = 3.0) -> str:
    """``sudo usbip attach -r <host_ip> -b <busid>``, returning the local
    port number it landed on.

    ``usbip attach`` prints nothing on success and never reports its own
    port, so the port is recovered by diffing :func:`ports_in_use` before and
    after — the one documented way to learn it without trusting ``usbip
    port``'s busid reporting.

    ``usbip attach`` returning does not mean the port record is visible in
    ``usbip port`` yet — a real race, same shape as the sysfs bind race
    ``guest.sysfs`` polls for. Poll here too rather than snapshotting once.
    """
    before = ports_in_use()
    _run_privileged(["attach", "-r", host_ip, "-b", busid])

    deadline = time.monotonic() + port_poll_timeout
    new_ports: set[str] = set()
    after: set[str] = before
    while True:
        after = ports_in_use()
        new_ports = after - before
        if new_ports or time.monotonic() >= deadline:
            break
        time.sleep(0.2)

    if len(new_ports) == 1:
        return next(iter(new_ports))
    if not new_ports:
        raise errors.UsbipCallError(
            "usbip attach returned success but no new port appeared in `usbip port` "
            f"within {port_poll_timeout}s",
            detail={"busid": busid, "host_ip": host_ip, "ports_before": sorted(before), "ports_after": sorted(after)},
        )
    # More than one new port: a race with a concurrent attach elsewhere.
    # Ambiguous by construction — surface it rather than guessing.
    raise errors.UsbipCallError(
        "more than one new port appeared after attach — concurrent attach elsewhere?",
        detail={"busid": busid, "host_ip": host_ip, "new_ports": sorted(new_ports)},
    )


def detach(port: str) -> None:
    """``sudo usbip detach -p <port>``."""
    _run_privileged(["detach", "-p", port])

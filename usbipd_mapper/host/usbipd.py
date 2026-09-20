"""Subprocess wrapper around ``usbipd.exe``.

Windows/WSL only. From WSL, ``usbipd.exe`` is called directly: it is on
``PATH`` via WSL interop, and routing through ``powershell.exe`` is slower
and mangles quoting.

Phase 0 ported only the unelevated read-only surface (``state``, ``list``,
``policy list``) per docs/MEASURED.md's privilege boundary. ``bind``,
``unbind``, ``policy add`` and ``policy remove`` all need Administrator and
go through ``host/elevate.py`` instead — nothing here calls them. ``detach``
is the one write op that needs no elevation (docs/MEASURED.md "Privilege
boundary": "``detach`` being unelevated is why lease expiry never raises a
UAC prompt"), so it lives here rather than behind the elevation runner.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .. import errors

# Last-resort fallback if it's on no PATH at all (measured live).
_DEFAULT_INSTALL_PATH = Path(r"C:\Program Files\usbipd-win\usbipd.exe")

_ACCESS_DENIED_MESSAGE = "Access denied; this operation requires administrator privileges."


def find_usbipd_exe(configured_path: str | None = None) -> Path:
    """Locate ``usbipd.exe``.

    Order: ``configured_path`` (a future ``[host].usbipd`` config key —
    ``None`` until that exists) -> ``usbipd``/``usbipd.exe`` on ``PATH`` ->
    the default install path.
    """
    if configured_path:
        path = Path(configured_path)
        if path.exists():
            return path
        raise errors.UsbipdNotFoundError(
            f"configured usbipd path does not exist: {configured_path}",
            detail={"configured_path": configured_path},
        )

    found = shutil.which("usbipd.exe") or shutil.which("usbipd")
    if found:
        return Path(found)

    if _DEFAULT_INSTALL_PATH.exists():
        return _DEFAULT_INSTALL_PATH

    raise errors.UsbipdNotFoundError(
        "usbipd.exe not found on PATH or at the default install path",
        detail={"default_install_path": str(_DEFAULT_INSTALL_PATH)},
    )


def _run(exe: Path, args: list[str]) -> str:
    """Run ``exe args...``, returning stdout. Raises on access-denied or any
    other non-zero exit."""
    proc = subprocess.run(
        [str(exe), *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        if _ACCESS_DENIED_MESSAGE in stderr:
            raise errors.AccessDeniedError(
                _ACCESS_DENIED_MESSAGE,
                detail={"command": args},
            )
        raise errors.UsbipdCallError(
            f"usbipd {' '.join(args)} failed: {stderr or proc.returncode}",
            detail={"command": args, "returncode": proc.returncode, "stderr": stderr},
        )
    return proc.stdout


def state(exe: Path) -> list[dict[str, Any]]:
    """Run ``usbipd state`` and return the parsed per-device dicts.

    Needs no elevation (docs/MEASURED.md "Privilege boundary"). Tolerates
    both a bare JSON array and a ``{"Devices": [...]}`` wrapper, since the
    exact top-level shape isn't documented upstream.
    """
    raw = _run(exe, ["state"])
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise errors.UsbipdCallError(
            f"usbipd state did not return valid JSON: {exc}",
            detail={"stdout": raw[:2000]},
        ) from exc

    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict) and isinstance(parsed.get("Devices"), list):
        return parsed["Devices"]
    raise errors.UsbipdCallError(
        "usbipd state returned an unrecognized JSON shape",
        detail={"stdout": raw[:2000]},
    )


def list_text(exe: Path) -> str:
    """Raw text of ``usbipd list``.

    The four-state value is derived from :func:`state`, not this. What this
    text alone carries is the forced flag (closure D5): a device bound with
    ``bind --force`` reads ``Shared (forced)`` in the STATE column, and
    ``usbipd state`` has no field for it. ``common.device.forced_busids``
    parses it. Needs no elevation (docs/MEASURED.md "Privilege boundary").
    """
    return _run(exe, ["list"])


def detach(exe: Path, busid: str) -> None:
    """``usbipd detach --busid <B>``. Unelevated (docs/MEASURED.md "Privilege
    boundary") — releasing an attachment never needs the UAC prompt that
    ``unbind``/``policy remove`` do. Leaves the device ``Shared``, not
    ``NotShared``: the AutoBind policy persists, so a full ``release`` still
    has to ``unbind`` and ``policy remove`` afterward."""
    _run(exe, ["detach", "--busid", busid])


def policy_list_text(exe: Path) -> str:
    """Raw text of ``usbipd policy list``.

    ``usbipd`` has no ``--json`` for policies, and the exact column layout
    isn't documented upstream — device-state derivation matches against this
    text directly (see ``common.device.policy_allows``) rather than parsing
    it into a table, so a header-naming difference can't silently break
    matching. Needs no elevation (docs/MEASURED.md "Privilege boundary").
    """
    return _run(exe, ["policy", "list"])

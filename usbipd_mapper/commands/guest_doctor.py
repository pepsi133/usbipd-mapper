"""Guest-context ``doctor`` checks (PHASE.md task 3: "``guest doctor`` should
check both [vhci_hcd and usbip], and say which is missing").

Folded into ``commands/doctor.py``'s ``data`` under a ``"guest"`` key when
``info.context`` is ``Context.GUEST`` — the base ``doctor`` fields (context,
config dir, python, platform) stay context-agnostic and unchanged.
"""

from __future__ import annotations

import socket
import subprocess
from typing import Any

from .. import context
from ..guest import cache, usbip


def _check(name: str, ok: bool, detail: str | None = None, remedy: str | None = None) -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail, "remedy": None if ok else remedy}


def run(info: context.RuntimeInfo) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    lsmod = subprocess.run(["lsmod"], capture_output=True, text=True)
    vhci_loaded = any(line.startswith("vhci_hcd") for line in lsmod.stdout.splitlines())
    checks.append(
        _check(
            "vhci_hcd loaded",
            vhci_loaded,
            remedy="modprobe vhci-hcd — and confirm it's configured to load at boot "
            "(lsmod looking fine right now proves nothing about after the next reboot)",
        )
    )

    usbip_found = True
    usbip_detail = None
    try:
        usbip.find_usbip_binary()
    except Exception as exc:  # noqa: BLE001 - surfaced as a check result, not raised
        usbip_found, usbip_detail = False, str(exc)
    checks.append(
        _check(
            "usbip binary found",
            usbip_found,
            detail=usbip_detail,
            remedy="install usbip-utils, or put usbip on PATH",
        )
    )

    # `sudo -n -l` as ourselves proves the grant is actually usable — reading
    # /etc/sudoers.d directly needs root anyway (mode 0440).
    sudo_l = subprocess.run(["sudo", "-n", "-l"], capture_output=True, text=True)
    sudoers_ok = f"{usbip.PRIVILEGED_USBIP_PATH} attach" in sudo_l.stdout
    checks.append(
        _check(
            "sudoers grant for usbip",
            sudoers_ok,
            detail=sudo_l.stdout.strip() or sudo_l.stderr.strip(),
            remedy=f"no NOPASSWD grant for {usbip.PRIVILEGED_USBIP_PATH} — see SECURITY.md "
            '"Guest-side privilege" for how this guest is provisioned',
        )
    )

    try:
        host_ip = cache.resolve_host_ip(info)
    except Exception as exc:  # noqa: BLE001 - surfaced as a check result, not raised
        checks.append(
            _check(
                "host_ip configured",
                False,
                detail=str(exc),
                remedy='set `host_ip = "..."` in ~/.config/usbipd-mapper/config.toml, '
                "or wait for the host's `sync` to push cache.json",
            )
        )
        return checks
    checks.append(_check("host_ip configured", True, detail=host_ip))

    reachable, reach_detail = False, None
    try:
        with socket.create_connection((host_ip, 3240), timeout=2):
            reachable = True
    except OSError as exc:
        reach_detail = str(exc)
    checks.append(
        _check(
            f"TCP 3240 to {host_ip} reachable",
            reachable,
            detail=reach_detail,
            remedy=f"cannot reach {host_ip}:3240 — check this VM's network path to the host, "
            "and that the usbipd service is Running on the host",
        )
    )

    list_ok, list_detail = False, None
    try:
        exe = usbip.find_usbip_binary()
        usbip.list_remote(exe, host_ip)
        list_ok = True
    except Exception as exc:  # noqa: BLE001 - surfaced as a check result, not raised
        list_detail = str(exc)
    checks.append(
        _check(
            "usbip list -r succeeds",
            list_ok,
            detail=list_detail,
            remedy="confirm usbipd-win's policy allows this VM (host `enroll`) and the "
            "host's usbipd service is Running",
        )
    )

    return checks

"""``[[vm]]`` config resolution.

Read-only lookups against the ``tomlkit`` document ``common.config`` already
loads — this module never writes ``config.toml`` itself. Reachability is a
plain TCP probe to the SSH port, cheap enough to use as an "is this guest
even up" pre-flight before paying for a full ``ssh`` round trip; it is not a
substitute for the real attach-time SSH call, which is what actually proves
the key/auth path works.
"""

from __future__ import annotations

import socket
from dataclasses import dataclass

import tomlkit

from .. import context, errors

SSH_PORT = 22


@dataclass(frozen=True)
class VmConfig:
    name: str
    ssh: str  # "user@host", e.g. "user@192.0.2.10"
    ssh_key: str
    host_ip: str  # the HOST's own address, which the guest dials back over 3240
    # Optional per-context overrides. One config file is shared by the
    # Windows and WSL entry points (docs/MEASURED.md "Runtime contexts"), but
    # the two need *different* key files -- a Windows path is not usable by
    # WSL's ssh and vice versa. Either may be omitted; `ssh_key` is the
    # fallback for both.
    ssh_key_windows: str | None = None
    ssh_key_wsl: str | None = None

    def key_for(self, ctx: context.Context) -> tuple[str, str]:
        """``(key path, name of the field that chose it)`` for ``ctx``.

        The context-specific override if set, else the plain ``ssh_key``.
        The field name comes back so a missing key can say *which* setting
        picked the path it failed on.
        """
        if ctx is context.Context.WINDOWS:
            if self.ssh_key_windows:
                return self.ssh_key_windows, "ssh_key_windows"
        elif self.ssh_key_wsl:
            # WSL, and GUEST for completeness -- the guest never reaches into
            # another guest, but a Linux ssh is a Linux ssh either way.
            return self.ssh_key_wsl, "ssh_key_wsl"
        return self.ssh_key, "ssh_key"

    @property
    def user(self) -> str | None:
        if "@" in self.ssh:
            return self.ssh.split("@", 1)[0]
        return None

    @property
    def host(self) -> str:
        """The guest's address — what shows up as the host's own
        ``ClientIPAddress`` once this VM attaches something."""
        if "@" in self.ssh:
            return self.ssh.split("@", 1)[1]
        return self.ssh


def all_vms(doc: tomlkit.TOMLDocument) -> list[VmConfig]:
    return [
        VmConfig(
            name=e["name"],
            ssh=e["ssh"],
            ssh_key=e["ssh_key"],
            host_ip=e["host_ip"],
            ssh_key_windows=e.get("ssh_key_windows"),
            ssh_key_wsl=e.get("ssh_key_wsl"),
        )
        for e in doc.get("vm", [])
    ]


def find_vm(doc: tomlkit.TOMLDocument, name: str) -> VmConfig:
    """The ``[[vm]]`` entry named ``name``.

    Raises :class:`errors.UsageError` (exit 2) if there is none — a bad
    ``--vm`` value is a usage mistake, not a runtime failure of anything.
    """
    for vm in all_vms(doc):
        if vm.name == name:
            return vm
    known = [vm.name for vm in all_vms(doc)]
    raise errors.UsageError(
        f"no [[vm]] named {name!r} in config.toml"
        + (f" — known: {', '.join(known)}" if known else " — none configured"),
        detail={"vm": name, "known": known},
    )


def find_vm_by_guest_ip(doc: tomlkit.TOMLDocument, guest_ip: str | None) -> VmConfig | None:
    """The ``[[vm]]`` whose SSH target host matches ``guest_ip`` — used to
    recover which guest a host-side ``detach`` should fall back through,
    keyed off ``usbipd state``'s ``ClientIPAddress``."""
    if not guest_ip:
        return None
    for vm in all_vms(doc):
        if vm.host == guest_ip:
            return vm
    return None


def is_reachable(vm: VmConfig, timeout: float = 3.0) -> bool:
    """Cheap TCP probe to ``vm``'s SSH port — see module docstring."""
    try:
        with socket.create_connection((vm.host, SSH_PORT), timeout=timeout):
            return True
    except OSError:
        return False

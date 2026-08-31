"""The host's boot id (docs/MEASURED.md "Host boot identity").

A host reboot severs every USB/IP link at once. A lease scoped to a boot (a
``--ttl`` lease, PHASE.md task 4) is stale by definition once the host has
rebooted, and the only thing that can tell us so after the fact is a value
that changes exactly then. ``Get-CimInstance Win32_OperatingSystem`` gives
one and, unlike ``Get-VM``, needs **no elevation** — so `sweep`, which must
never prompt, can read it unelevated.

The value is treated as an **opaque stable string**, never parsed as a time:
all any caller does is compare it for equality with what a lease recorded.
Normalising it to a round-trip UTC timestamp on the PowerShell side is what
keeps that comparison stable across locales and across the Windows/WSL split
(one ``state.json``, written from either side).

Every failure path returns ``None`` rather than raising: no PowerShell (a
Linux CI box), a hung WMI service, an unexpected output shape. A ``None``
boot id makes ``sweep`` leave boot-scoped leases alone instead of guessing,
which is the safe direction — see ``common/leases.py``.
"""

from __future__ import annotations

import subprocess
import time

# `.ToUniversalTime().ToString("o")` is ISO-8601 round-trip format: locale-
# independent, and identical whether PowerShell was launched from Windows or
# from WSL interop.
_PS_COMMAND = '(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString("o")'
_TIMEOUT = 15.0

# How long a *failed* read stays cached before it is tried again. A success
# is cached forever — a process cannot outlive its own boot — but a failure
# is a statement about the environment at one instant, not about the boot.
# This build's commands are all short-lived (no daemon polls this in a
# loop), so within one process this mostly guards against reading it twice
# in one invocation; kept at the archive's measured value rather than
# invented fresh, since nothing about the retry math itself is daemon-only.
FAILURE_RETRY_SECONDS = 300.0

_cached: str | None = None
_cached_set = False
_failed_at: float | None = None


def read_boot_id() -> str | None:
    """Uncached read. ``None`` if it could not be determined at all."""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_COMMAND],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def current_boot_id(refresh: bool = False) -> str | None:
    """Process-lifetime cached :func:`read_boot_id`.

    Caching is correct by construction here: a process cannot outlive the
    boot it is running in, so the value cannot change under a running
    process. Each read is a PowerShell process launch (~200ms), so a command
    that needs the boot id more than once (e.g. `sweep` checking it once per
    lease) should not pay that cost per lease.

    A failed read is cached too — retrying it on every lease is worse than
    being wrong once — but only for :data:`FAILURE_RETRY_SECONDS`, not for
    the process lifetime.

    ``refresh=True`` forces a re-read for the tests that need to.
    """
    global _cached, _cached_set, _failed_at
    if refresh or not _cached_set or _failure_is_stale():
        _cached = read_boot_id()
        _cached_set = True
        _failed_at = None if _cached is not None else time.monotonic()
    return _cached


def _failure_is_stale() -> bool:
    """True when the cached value is a failure old enough to retry."""
    if _cached is not None or _failed_at is None:
        return False
    return (time.monotonic() - _failed_at) >= FAILURE_RETRY_SECONDS


def reset_cache() -> None:
    """Test hook — drop the memoised value."""
    global _cached, _cached_set, _failed_at
    _cached, _cached_set, _failed_at = None, False, None

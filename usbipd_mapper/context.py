"""Detect which of the three runtime contexts we're in, and resolve paths.

The same code runs in three places — Windows native, WSL, and a Linux
guest — and they differ in what they can reach (see docs/MEASURED.md
"Runtime contexts"). Detection happens once, here, not sniffed ad hoc at
every call site.
"""

from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

CONFIG_DIR_ENV_VAR = "USBIPD_MAPPER_CONFIG_DIR"

# Overridable in tests so detect_context() doesn't depend on the real host.
_WSL_INTEROP_PATH = Path("/proc/sys/fs/binfmt_misc/WSLInterop")


class Context(str, Enum):
    WINDOWS = "windows"
    WSL = "wsl"
    GUEST = "guest"


def _running_under_wsl() -> bool:
    return bool(os.environ.get("WSL_DISTRO_NAME")) or _WSL_INTEROP_PATH.exists()


def detect_context() -> Context:
    """Classify the current host."""
    system = platform.system()
    if system == "Windows":
        return Context.WINDOWS
    if system == "Linux":
        return Context.WSL if _running_under_wsl() else Context.GUEST
    raise UnsupportedPlatformError(f"unsupported platform: {system!r}")


class UnsupportedPlatformError(RuntimeError):
    """Raised on any platform.system() other than Windows/Linux."""


def _wsl_windows_appdata_dir() -> Path:
    """Resolve %APPDATA% from inside WSL, translated to a WSL path.

    Never hardcode a username: ask cmd.exe for the real value, then let
    wslpath translate it.
    """
    cmd_result = subprocess.run(
        ["cmd.exe", "/c", "echo %APPDATA%"],
        capture_output=True,
        text=True,
        check=True,
    )
    windows_path = cmd_result.stdout.strip()
    wslpath_result = subprocess.run(
        ["wslpath", "-u", windows_path],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(wslpath_result.stdout.strip())


def resolve_config_dir(context: Context, override: str | None = None) -> Path:
    """Resolve the config+state directory for ``context``.

    Precedence: ``--config-dir`` (``override``) > ``$USBIPD_MAPPER_CONFIG_DIR``
    > the per-context default. Windows and WSL resolve to the same directory
    (see docs/MEASURED.md "Runtime contexts") so a write from either side must
    use an atomic replace — see common/store.py and common/config.py.
    """
    if override:
        return Path(override).expanduser()

    env_override = os.environ.get(CONFIG_DIR_ENV_VAR)
    if env_override:
        return Path(env_override).expanduser()

    if context is Context.WINDOWS:
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise RuntimeError("%APPDATA% is not set")
        return Path(appdata) / "usbipd-mapper"
    if context is Context.WSL:
        return _wsl_windows_appdata_dir() / "usbipd-mapper"
    if context is Context.GUEST:
        return Path.home() / ".config" / "usbipd-mapper"
    raise AssertionError(f"unhandled context: {context!r}")  # pragma: no cover


@dataclass(frozen=True)
class RuntimeInfo:
    context: Context
    config_dir: Path


def resolve(config_dir_override: str | None = None) -> RuntimeInfo:
    """Detect the context and resolve its config dir in one call."""
    context = detect_context()
    config_dir = resolve_config_dir(context, config_dir_override)
    return RuntimeInfo(context=context, config_dir=config_dir)

import platform
import subprocess

import pytest

from usbipd_mapper import context


def test_detect_context_windows(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    assert context.detect_context() is context.Context.WINDOWS


def test_detect_context_guest(monkeypatch, tmp_path):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(context, "_WSL_INTEROP_PATH", tmp_path / "does-not-exist")
    assert context.detect_context() is context.Context.GUEST


def test_detect_context_wsl_via_env(monkeypatch, tmp_path):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(context, "_WSL_INTEROP_PATH", tmp_path / "does-not-exist")
    assert context.detect_context() is context.Context.WSL


def test_detect_context_wsl_via_binfmt(monkeypatch, tmp_path):
    marker = tmp_path / "WSLInterop"
    marker.write_text("")
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(context, "_WSL_INTEROP_PATH", marker)
    assert context.detect_context() is context.Context.WSL


def test_detect_context_unsupported(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    with pytest.raises(context.UnsupportedPlatformError):
        context.detect_context()


def test_resolve_config_dir_cli_override_wins(monkeypatch):
    monkeypatch.setenv(context.CONFIG_DIR_ENV_VAR, "/env/wins/not")
    result = context.resolve_config_dir(context.Context.GUEST, override="/cli/wins")
    assert result == pytest.importorskip("pathlib").Path("/cli/wins")


def test_resolve_config_dir_env_override(monkeypatch):
    monkeypatch.setenv(context.CONFIG_DIR_ENV_VAR, "/env/wins")
    result = context.resolve_config_dir(context.Context.GUEST)
    # as_posix(), not str(): these are paths for a POSIX context, and on a
    # Windows interpreter str(Path("/env/wins")) is "\\env\\wins".
    assert result.as_posix() == "/env/wins"


def test_resolve_config_dir_guest_default(monkeypatch):
    monkeypatch.delenv(context.CONFIG_DIR_ENV_VAR, raising=False)
    result = context.resolve_config_dir(context.Context.GUEST)
    assert result.as_posix().endswith(".config/usbipd-mapper")


def test_resolve_config_dir_windows_default(monkeypatch):
    monkeypatch.delenv(context.CONFIG_DIR_ENV_VAR, raising=False)
    monkeypatch.setenv("APPDATA", r"C:\Users\someone\AppData\Roaming")
    result = context.resolve_config_dir(context.Context.WINDOWS)
    # Not as_posix(): under a Linux interpreter the whole Windows path is one
    # PosixPath component, backslashes and all, so normalise the separators.
    assert str(result).replace("\\", "/").endswith("AppData/Roaming/usbipd-mapper")


def test_resolve_config_dir_wsl_never_hardcodes_user(monkeypatch):
    """Must ask cmd.exe + wslpath, never assume a username (context.py rule)."""
    monkeypatch.delenv(context.CONFIG_DIR_ENV_VAR, raising=False)

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "cmd.exe":
            return subprocess.CompletedProcess(cmd, 0, stdout="C:\\Users\\someoneelse\\AppData\\Roaming\r\n")
        if cmd[0] == "wslpath":
            return subprocess.CompletedProcess(cmd, 0, stdout="/mnt/c/Users/someoneelse/AppData/Roaming\n")
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = context.resolve_config_dir(context.Context.WSL)
    assert result.as_posix() == "/mnt/c/Users/someoneelse/AppData/Roaming/usbipd-mapper"
    assert calls[0][0] == "cmd.exe"
    assert calls[1][0] == "wslpath"

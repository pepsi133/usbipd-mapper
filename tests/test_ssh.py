"""``host.ssh`` unit tests.

Actually shelling out to ``ssh`` is impossible in CI, so ``subprocess.run`` is
faked here — the contract under test is argv construction (key path,
BatchMode, quoting) and the SSH-level-failure/timeout mapping.

Tests that call ``ssh.run_in_guest`` directly are marked
``@pytest.mark.allow_hardware`` (tests/conftest.py, PHASE.md phase 6.1 task
1) to opt out of the suite-wide guard that replaces ``run_in_guest`` with a
raising stand-in by default -- that is the function this file tests. Safe
because each also fakes ``subprocess.run`` itself, so no real ``ssh``
process is ever spawned even with the seam unpatched.
"""

import subprocess

import pytest

from usbipd_mapper import context, errors
from usbipd_mapper.host import ssh, vm as vm_mod


def make_key(tmp_path, name="id_lab"):
    """A real file on disk — ``ssh.resolve_key`` verifies the key exists
    before shelling out, so a fictional path would now fail the check rather
    than reach the faked ``subprocess.run``."""
    key = tmp_path / name
    key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n")
    return key


@pytest.fixture
def VM(tmp_path):
    return vm_mod.VmConfig(
        name="lab-vm-01",
        ssh="user@192.0.2.11",
        ssh_key=str(make_key(tmp_path)),
        host_ip="192.0.2.10",
    )


def wsl_info(tmp_path):
    return context.RuntimeInfo(context=context.Context.WSL, config_dir=tmp_path / "cfg")


@pytest.fixture(autouse=True)
def fake_which(monkeypatch):
    monkeypatch.setattr(ssh.shutil, "which", lambda name: f"/usr/bin/{name}")


@pytest.mark.allow_hardware
def test_run_in_guest_builds_expected_argv(VM, tmp_path, monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text, timeout, input=None):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)

    rc, out, err = ssh.run_in_guest(wsl_info(tmp_path), VM, ["usbipd-mapper", "--json", "attach", "3-3"])

    assert rc == 0
    assert out == "ok\n"
    argv = captured["argv"]
    assert argv[0] == "/usr/bin/ssh"
    assert "-i" in argv and VM.ssh_key in argv
    assert "BatchMode=yes" in argv
    assert "ConnectTimeout=6" in argv
    assert "StrictHostKeyChecking=accept-new" in argv
    assert argv[-2] == VM.ssh
    assert argv[-1] == "usbipd-mapper --json attach 3-3"


@pytest.mark.allow_hardware
def test_run_in_guest_quotes_glob_shaped_tokens(VM, tmp_path, monkeypatch):
    """An unquoted glob fails under the guest's login shell rather than
    passing through untouched -- the reason every remote token is quoted."""
    captured = {}

    def fake_run(argv, capture_output, text, timeout, input=None):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)
    ssh.run_in_guest(wsl_info(tmp_path), VM, ["ls", "/dev/ttyUSB*"])

    remote_cmd = captured["argv"][-1]
    assert remote_cmd == "ls '/dev/ttyUSB*'"


@pytest.mark.allow_hardware
def test_run_in_guest_leaves_tilde_paths_unquoted_for_expansion(VM, tmp_path, monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text, timeout, input=None):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)
    ssh.run_in_guest(wsl_info(tmp_path), VM, ["mkdir", "-p", "~/.config/usbipd-mapper"])

    remote_cmd = captured["argv"][-1]
    assert remote_cmd == "mkdir -p ~/.config/usbipd-mapper"


@pytest.mark.allow_hardware
def test_run_in_guest_passes_input_text(VM, tmp_path, monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text, timeout, input=None):
        captured["input"] = input
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)
    ssh.run_in_guest(wsl_info(tmp_path), VM, ["tee", "~/x.json"], input_text='{"a":1}')

    assert captured["input"] == '{"a":1}'


def test_is_ssh_level_failure():
    assert ssh.is_ssh_level_failure(255) is True
    assert ssh.is_ssh_level_failure(1) is False
    assert ssh.is_ssh_level_failure(0) is False


def test_ssh_failure_error_names_key_and_vm(VM):
    exc = ssh.ssh_failure_error(context.Context.WSL, VM, "Permission denied (publickey).")
    assert exc.exit_code == 1
    assert exc.code == "ssh_failed"
    assert VM.name in exc.message
    assert VM.ssh_key in exc.message
    assert "Permission denied" in exc.message


@pytest.mark.allow_hardware
def test_run_in_guest_timeout_raises_ssh_error(VM, tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, input=None):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)

    with pytest.raises(errors.SshError) as excinfo:
        ssh.run_in_guest(wsl_info(tmp_path), VM, ["usbipd-mapper", "list"], timeout=6)
    assert VM.name in excinfo.value.message
    assert VM.ssh_key in excinfo.value.message


@pytest.mark.allow_hardware
def test_windows_context_prefers_builtin_openssh(VM, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh.Path, "exists", lambda self: True)
    win_info = context.RuntimeInfo(context=context.Context.WINDOWS, config_dir=tmp_path / "cfg")
    captured = {}

    def fake_run(argv, capture_output, text, timeout, input=None):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)
    ssh.run_in_guest(win_info, VM, ["usbipd-mapper", "list"])
    assert captured["argv"][0] == str(ssh._WINDOWS_SSH_PATH)


# --- per-context key resolution ---------------------------------------------


def test_resolve_key_falls_back_to_ssh_key_in_both_contexts(VM):
    """No overrides set: `ssh_key` serves both contexts."""
    assert ssh.resolve_key(context.Context.WSL, VM) == VM.ssh_key
    assert ssh.resolve_key(context.Context.WINDOWS, VM) == VM.ssh_key


def test_resolve_key_prefers_wsl_override_from_wsl(tmp_path):
    wsl_key = make_key(tmp_path, "id_wsl")
    vm = vm_mod.VmConfig(
        name="lab-vm-01",
        ssh="user@192.0.2.11",
        ssh_key=str(make_key(tmp_path, "id_default")),
        host_ip="192.0.2.10",
        ssh_key_wsl=str(wsl_key),
    )
    assert ssh.resolve_key(context.Context.WSL, vm) == str(wsl_key)
    # The Windows side has no override, so it still gets the shared default.
    assert ssh.resolve_key(context.Context.WINDOWS, vm) == vm.ssh_key


def test_resolve_key_prefers_windows_override_from_windows(tmp_path):
    win_key = make_key(tmp_path, "id_win")
    vm = vm_mod.VmConfig(
        name="lab-vm-01",
        ssh="user@192.0.2.11",
        ssh_key=str(make_key(tmp_path, "id_default")),
        host_ip="192.0.2.10",
        ssh_key_windows=str(win_key),
    )
    assert ssh.resolve_key(context.Context.WINDOWS, vm) == str(win_key)
    assert ssh.resolve_key(context.Context.WSL, vm) == vm.ssh_key


def test_resolve_key_missing_file_names_path_field_and_context(tmp_path):
    vm = vm_mod.VmConfig(
        name="lab-vm-01",
        ssh="user@192.0.2.11",
        ssh_key=str(make_key(tmp_path, "id_default")),
        host_ip="192.0.2.10",
        ssh_key_wsl=str(tmp_path / "nope"),
    )
    with pytest.raises(errors.SshError) as excinfo:
        ssh.resolve_key(context.Context.WSL, vm)
    exc = excinfo.value
    assert exc.exit_code == 1
    assert str(tmp_path / "nope") in exc.message
    assert "ssh_key_wsl" in exc.message
    assert "wsl" in exc.message
    assert exc.detail["field"] == "ssh_key_wsl"


@pytest.mark.allow_hardware
def test_run_in_guest_uses_the_context_specific_key(tmp_path, monkeypatch):
    wsl_key = make_key(tmp_path, "id_wsl")
    vm = vm_mod.VmConfig(
        name="lab-vm-01",
        ssh="user@192.0.2.11",
        ssh_key=r"C:\Users\user\.ssh\lab_key",
        host_ip="192.0.2.10",
        ssh_key_wsl=str(wsl_key),
    )
    captured = {}

    def fake_run(argv, capture_output, text, timeout, input=None):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(ssh.subprocess, "run", fake_run)
    ssh.run_in_guest(wsl_info(tmp_path), vm, ["usbipd-mapper", "list"])

    argv = captured["argv"]
    assert argv[argv.index("-i") + 1] == str(wsl_key)
    assert vm.ssh_key not in argv


def test_ssh_failure_error_names_the_resolved_key_not_the_raw_field(tmp_path):
    vm = vm_mod.VmConfig(
        name="lab-vm-01",
        ssh="user@192.0.2.11",
        ssh_key=r"C:\Users\user\.ssh\lab_key",
        host_ip="192.0.2.10",
        ssh_key_wsl="/home/user/.ssh/lab_key_wsl",
    )
    exc = ssh.ssh_failure_error(context.Context.WSL, vm, "Permission denied (publickey).")
    assert "/home/user/.ssh/lab_key_wsl" in exc.message
    assert vm.ssh_key not in exc.message

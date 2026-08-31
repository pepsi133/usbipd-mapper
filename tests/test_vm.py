"""``host.vm`` unit tests."""

import tomlkit

from usbipd_mapper import context, errors
from usbipd_mapper.host import vm as vm_mod

CONFIG_TEXT = """
[[vm]]
name = "lab-vm-01"
ssh = "user@192.0.2.11"
ssh_key = "C:\\\\Users\\\\user\\\\.ssh\\\\lab_key"
host_ip = "192.0.2.10"

[[vm]]
name = "lab-vm-02"
ssh = "user@192.0.2.12"
ssh_key = "C:\\\\Users\\\\user\\\\.ssh\\\\lab_key"
host_ip = "192.0.2.10"
"""


def doc():
    return tomlkit.parse(CONFIG_TEXT)


def test_all_vms_parses_every_entry():
    vms = vm_mod.all_vms(doc())
    assert [v.name for v in vms] == ["lab-vm-01", "lab-vm-02"]
    assert vms[0].host_ip == "192.0.2.10"


def test_vm_config_user_and_host_split_on_at():
    vm = vm_mod.find_vm(doc(), "lab-vm-01")
    assert vm.user == "user"
    assert vm.host == "192.0.2.11"


def test_vm_config_host_with_no_user_prefix():
    entry = vm_mod.VmConfig(name="x", ssh="192.0.2.11", ssh_key="k", host_ip="192.0.2.10")
    assert entry.user is None
    assert entry.host == "192.0.2.11"


def test_find_vm_returns_matching_entry():
    vm = vm_mod.find_vm(doc(), "lab-vm-02")
    assert vm.ssh == "user@192.0.2.12"


def test_find_vm_unknown_name_is_usage_error():
    try:
        vm_mod.find_vm(doc(), "lab-vm-99")
        assert False, "expected UsageError"
    except errors.UsageError as exc:
        assert exc.exit_code == 2
        assert exc.detail["known"] == ["lab-vm-01", "lab-vm-02"]


def test_find_vm_by_guest_ip_matches_ssh_host():
    vm = vm_mod.find_vm_by_guest_ip(doc(), "192.0.2.12")
    assert vm is not None
    assert vm.name == "lab-vm-02"


def test_find_vm_by_guest_ip_no_match_returns_none():
    assert vm_mod.find_vm_by_guest_ip(doc(), "192.0.2.99") is None
    assert vm_mod.find_vm_by_guest_ip(doc(), None) is None


def test_is_reachable_false_on_connection_error(monkeypatch):
    def fail_connect(addr, timeout):
        raise OSError("refused")

    monkeypatch.setattr(vm_mod.socket, "create_connection", fail_connect)
    vm = vm_mod.find_vm(doc(), "lab-vm-01")
    assert vm_mod.is_reachable(vm) is False


def test_is_reachable_true(monkeypatch):
    import contextlib

    @contextlib.contextmanager
    def fake_connect(addr, timeout):
        yield object()

    monkeypatch.setattr(vm_mod.socket, "create_connection", fake_connect)
    vm = vm_mod.find_vm(doc(), "lab-vm-01")
    assert vm_mod.is_reachable(vm) is True


# --- per-context ssh keys ---------------------------------------------------

PER_CONTEXT_TEXT = """
[[vm]]
name = "lab-vm-01"
ssh = "user@192.0.2.11"
ssh_key = "C:\\\\Users\\\\user\\\\.ssh\\\\lab_key"
ssh_key_wsl = "/home/user/.ssh/lab_key_wsl"
host_ip = "192.0.2.10"

[[vm]]
name = "lab-vm-02"
ssh = "user@192.0.2.12"
ssh_key = "/shared/key"
ssh_key_windows = "C:\\\\Users\\\\user\\\\.ssh\\\\lab_key_win"
host_ip = "192.0.2.10"
"""


def per_context_doc():
    import tomlkit as _tomlkit

    return _tomlkit.parse(PER_CONTEXT_TEXT)


def test_all_vms_reads_optional_per_context_keys():
    vms = vm_mod.all_vms(per_context_doc())
    assert vms[0].ssh_key_wsl == "/home/user/.ssh/lab_key_wsl"
    assert vms[0].ssh_key_windows is None
    assert vms[1].ssh_key_windows == "C:\\Users\\user\\.ssh\\lab_key_win"
    assert vms[1].ssh_key_wsl is None


def test_key_for_uses_wsl_override_under_wsl():
    vm = vm_mod.find_vm(per_context_doc(), "lab-vm-01")
    assert vm.key_for(context.Context.WSL) == (
        "/home/user/.ssh/lab_key_wsl",
        "ssh_key_wsl",
    )


def test_key_for_falls_back_to_ssh_key_when_context_has_no_override():
    vm = vm_mod.find_vm(per_context_doc(), "lab-vm-01")
    # No ssh_key_windows on this entry, so Windows gets the shared default.
    assert vm.key_for(context.Context.WINDOWS) == (vm.ssh_key, "ssh_key")


def test_key_for_uses_windows_override_under_windows():
    vm = vm_mod.find_vm(per_context_doc(), "lab-vm-02")
    assert vm.key_for(context.Context.WINDOWS) == ("C:\\Users\\user\\.ssh\\lab_key_win", "ssh_key_windows")
    assert vm.key_for(context.Context.WSL) == ("/shared/key", "ssh_key")


def test_key_for_is_backward_compatible_with_a_bare_ssh_key():
    """A config with neither override -- both contexts must keep resolving
    to exactly the old `ssh_key`."""
    vm = vm_mod.find_vm(doc(), "lab-vm-01")
    for ctx in (context.Context.WINDOWS, context.Context.WSL, context.Context.GUEST):
        assert vm.key_for(ctx) == (vm.ssh_key, "ssh_key")

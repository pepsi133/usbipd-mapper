"""``sync`` (PHASE.md task 4) — no archive equivalent test-wise (BUILD.md:
"Some deliverables have no archive equivalent ... give it its own acceptance
tests"), so this is written fresh against the spec.

``host.ssh.run_in_guest`` is the boundary mocked — actually shelling out to
``ssh`` is impossible in CI, same as ``test_ssh.py``/``test_attach_cli.py``.
The point under test is what :func:`sync.build_cache_payload` puts in the
pushed JSON (PHASE.md task 4: "at minimum the guest's own identity and the
host address it dials back on. It must not push SSH private keys, and it
must not push anything from LOCAL.md") and how ``sync``'s own orchestration
(``--vm`` vs. every configured VM, one-failure-vs-all-fail) behaves.
"""

import contextlib
import io
import json
from pathlib import Path

import pytest

from usbipd_mapper import cli, errors
from usbipd_mapper.host import ssh, usbipd

POLICY_TEXT = "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\n"

CONFIG_TEXT = """
[[vm]]
name = "lab-vm-01"
ssh = "user@192.0.2.11"
ssh_key = "/nonexistent/key"
host_ip = "192.0.2.10"

[[vm]]
name = "lab-vm-02"
ssh = "user@192.0.2.12"
ssh_key = "/nonexistent/key2"
host_ip = "192.0.2.10"

[[device]]
name = "uart-bench-3v3"
match = { vid_pid = "10c4:ea60", serial = "0001" }

[[device]]
name = "model-wide-name"
match = { vid_pid = "0403:6001" }
"""


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def isolated_config_dir(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.toml").write_text(CONFIG_TEXT)
    return cfg


@pytest.fixture
def fake_usbipd(monkeypatch):
    monkeypatch.setattr(usbipd, "find_usbipd_exe", lambda configured_path=None: Path("/fake/usbipd.exe"))
    monkeypatch.setattr(usbipd, "state", lambda exe: [])
    monkeypatch.setattr(usbipd, "policy_list_text", lambda exe: POLICY_TEXT)
    monkeypatch.setattr(usbipd, "list_text", lambda exe: "")


@pytest.fixture
def fake_ssh(monkeypatch):
    """Records every ``run_in_guest`` call; ``tee``'s ``input_text`` is what
    the test inspects to see exactly what ``sync`` pushed."""
    calls = []

    def fake_run_in_guest(info, vm, argv, input_text=None, timeout=None):
        calls.append({"vm": vm.name, "argv": argv, "input_text": input_text})
        return 0, "", ""

    monkeypatch.setattr(ssh, "run_in_guest", fake_run_in_guest)
    return calls


def _payload(calls, vm_name):
    tee_call = next(c for c in calls if c["vm"] == vm_name and c["argv"][0] == "tee")
    return json.loads(tee_call["input_text"])


def test_sync_pushes_device_names_and_host_ip(isolated_config_dir, fake_usbipd, fake_ssh):
    code, out, err = run(["--json", "sync"])
    assert code == 0, err

    payload = _payload(fake_ssh, "lab-vm-01")
    assert payload["host_ip"] == "192.0.2.10"
    assert {"name": "uart-bench-3v3", "vid_pid": "10c4:ea60", "serial": "0001"} in payload["devices"]
    assert {"name": "model-wide-name", "vid_pid": "0403:6001", "serial": None} in payload["devices"]


def test_sync_never_pushes_ssh_key_or_ssh_target(isolated_config_dir, fake_usbipd, fake_ssh):
    """PHASE.md task 4: 'must not push SSH private keys'. The payload's own
    keys are asserted directly -- there is no `ssh`/`ssh_key` field to leak
    in the first place, by construction of build_cache_payload."""
    run(["--json", "sync"])
    payload = _payload(fake_ssh, "lab-vm-01")
    assert set(payload.keys()) == {"generated", "host_ip", "devices"}
    for dev in payload["devices"]:
        assert set(dev.keys()) == {"name", "vid_pid", "serial"}


def test_sync_pushes_to_every_configured_vm_by_default(isolated_config_dir, fake_usbipd, fake_ssh):
    code, out, err = run(["--json", "sync"])
    assert code == 0, err
    envelope = json.loads(out)
    assert {e["vm"] for e in envelope["data"]["synced"]} == {"lab-vm-01", "lab-vm-02"}


def test_sync_explicit_vm_only_pushes_that_one(isolated_config_dir, fake_usbipd, fake_ssh):
    code, out, err = run(["--json", "sync", "--vm", "lab-vm-01"])
    assert code == 0, err
    envelope = json.loads(out)
    assert [e["vm"] for e in envelope["data"]["synced"]] == ["lab-vm-01"]
    assert not any(c["vm"] == "lab-vm-02" for c in fake_ssh)


def test_sync_explicit_vm_unreachable_fails_the_whole_command(isolated_config_dir, fake_usbipd, monkeypatch):
    monkeypatch.setattr(ssh, "run_in_guest", lambda info, vm, argv, input_text=None, timeout=None: (255, "", "refused"))
    code, out, err = run(["--json", "sync", "--vm", "lab-vm-01"])
    assert code == 1
    assert json.loads(out)["error"]["code"] == "ssh_failed"


def test_sync_all_vms_one_unreachable_is_a_warning_not_a_failure(isolated_config_dir, fake_usbipd, monkeypatch):
    def fake_run_in_guest(info, vm, argv, input_text=None, timeout=None):
        if vm.name == "lab-vm-02":
            return 255, "", "refused"
        return 0, "", ""

    monkeypatch.setattr(ssh, "run_in_guest", fake_run_in_guest)
    code, out, err = run(["--json", "sync"])
    assert code == 0, err
    envelope = json.loads(out)
    assert [e["vm"] for e in envelope["data"]["synced"]] == ["lab-vm-01"]
    assert any("lab-vm-02" in w for w in envelope["warnings"])


def test_sync_no_vm_configured_is_usage_error(tmp_path, monkeypatch, fake_usbipd):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.toml").write_text("")
    code, out, err = run(["--json", "sync"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"


def test_sync_on_guest_context_is_usage_error(tmp_path, monkeypatch):
    from usbipd_mapper import context

    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    monkeypatch.setattr(context, "detect_context", lambda: context.Context.GUEST)
    code, out, err = run(["--json", "sync"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"


def test_sync_rejects_when_config_is_strictly_invalid(tmp_path, monkeypatch, fake_usbipd):
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(cfg))
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.toml").write_text('[[rule]]\nname = "bad"\nmatch = { vid_pid = "10c4:ea60" }\nmode = "until_reboot"\n')
    code, out, err = run(["--json", "sync"])
    assert code == 9
    assert json.loads(out)["error"]["code"] == "config_rejected"

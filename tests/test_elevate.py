"""``host.elevate.run_elevated`` unit tests.

``powershell.exe``/UAC can't run in CI, so ``subprocess.run`` is faked here —
each fake stands in for one possible way the elevated side could behave
(normal success, the ``&&``-in-ArgumentList trap, a declined UAC prompt).

Every test here calls the real ``run_elevated`` -- that is what this file is
for -- so each is marked ``@pytest.mark.allow_hardware`` (tests/conftest.py,
PHASE.md phase 6.1 task 1) to opt out of the suite-wide guard that replaces
``run_elevated`` with a raising stand-in by default. Safe because every test
below also fakes ``subprocess.run`` itself, so no real process is ever
spawned even with the seam unpatched.
"""

import subprocess
from pathlib import Path

import pytest

from usbipd_mapper import context, errors
from usbipd_mapper.host import elevate


def make_info(tmp_path):
    return context.RuntimeInfo(context=context.Context.WINDOWS, config_dir=tmp_path / "cfg")


@pytest.fixture(autouse=True)
def windows_temp(tmp_path, monkeypatch):
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.delenv("TMP", raising=False)
    return tmp_path


@pytest.mark.allow_hardware
def test_run_elevated_parses_rc_lines_and_cleans_up(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text):
        cmd_path = next(p for p in tmp_path.iterdir() if p.suffix == ".cmd")
        cmd_path.with_suffix(".log").write_text("policy_add_3-3_rc=0\r\n")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(elevate.subprocess, "run", fake_run)

    result = elevate.run_elevated(
        make_info(tmp_path),
        Path(r"C:\Program Files\usbipd-win\usbipd.exe"),
        [elevate.ElevatedCommand("policy_add_3-3", ["policy", "add", "--busid", "3-3"])],
    )

    assert result == {"policy_add_3-3": 0}
    assert not list(tmp_path.glob("*.cmd"))
    assert not list(tmp_path.glob("*.log"))


@pytest.mark.allow_hardware
def test_run_elevated_writes_one_line_per_command_no_chaining(tmp_path, monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text):
        cmd_path = next(p for p in tmp_path.iterdir() if p.suffix == ".cmd")
        captured["script"] = cmd_path.read_bytes().decode()  # preserve \r\n -- read_text() normalizes it away
        cmd_path.with_suffix(".log").write_text("a_rc=0\r\nb_rc=1260\r\n")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(elevate.subprocess, "run", fake_run)

    result = elevate.run_elevated(
        make_info(tmp_path),
        Path(r"C:\Program Files\usbipd-win\usbipd.exe"),
        [
            elevate.ElevatedCommand("a", ["policy", "add", "--busid", "3-3"]),
            elevate.ElevatedCommand("b", ["unbind", "--busid", "3-3"]),
        ],
    )

    assert result == {"a": 0, "b": 1260}
    script = captured["script"]
    assert script.endswith("\r\n")
    assert "&&" not in script  # the trap this module exists to route around
    assert script.count("usbipd.exe") == 2  # one invocation per command, not chained


@pytest.mark.allow_hardware
def test_run_elevated_detects_the_silent_ampersand_ampersand_noop(tmp_path, monkeypatch):
    """`Start-Process -Verb RunAs` with `&&` in `-ArgumentList` returns rc=0
    and changes nothing — the log never gets a matching `_rc=` line. That
    must surface as a failure, not a silently-reported success."""

    def fake_run(argv, capture_output, text):
        # Start-Process itself "succeeded" (UAC accepted), but nothing ever
        # wrote to the log -- exactly what the && trap looked like live.
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(elevate.subprocess, "run", fake_run)

    with pytest.raises(errors.UsbipdCallError) as exc_info:
        elevate.run_elevated(
            make_info(tmp_path),
            Path("usbipd.exe"),
            [elevate.ElevatedCommand("policy_add_3-3", ["policy", "add", "--busid", "3-3"])],
        )
    assert exc_info.value.detail["missing"] == ["policy_add_3-3"]
    assert not list(tmp_path.glob("*.cmd"))
    assert not list(tmp_path.glob("*.log"))


@pytest.mark.allow_hardware
def test_run_elevated_maps_uac_decline_to_exit_3(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="canceled by user")

    monkeypatch.setattr(elevate.subprocess, "run", fake_run)

    with pytest.raises(errors.UacDeclinedError) as exc_info:
        elevate.run_elevated(make_info(tmp_path), Path("usbipd.exe"), [elevate.ElevatedCommand("x", ["policy", "list"])])
    assert exc_info.value.exit_code == 3
    assert exc_info.value.code == "uac_declined"

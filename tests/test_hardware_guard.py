"""Proof that the suite-wide hardware guard fires (tests/conftest.py,
PHASE.md phase 6.1 task 1).

Each test below calls one seam -- or the argv-level backstop -- directly,
with nothing mocked, and asserts it raises instead of reaching real
hardware. This is the only way to know the guard actually works, not just
that it was written -- the same reasoning phase 4's repo-hygiene guard
needed a planted-identifier proof for (see ``test_repo_hygiene.py``).

None of these tests reach real hardware themselves: the guard is expected to
raise before any of the seam functions' real bodies run.
"""

from __future__ import annotations

import subprocess

import pytest

from usbipd_mapper.host import elevate, ssh, usbipd


def test_find_usbipd_exe_seam_fires_when_unmocked():
    with pytest.raises(AssertionError, match="find_usbipd_exe"):
        usbipd.find_usbipd_exe()


def test_usbipd_run_seam_fires_when_unmocked():
    with pytest.raises(AssertionError, match=r"usbipd\._run"):
        usbipd._run(None, ["state"])


def test_run_elevated_seam_fires_when_unmocked():
    with pytest.raises(AssertionError, match="run_elevated"):
        elevate.run_elevated(None, None, [])


def test_run_in_guest_seam_fires_when_unmocked():
    with pytest.raises(AssertionError, match="run_in_guest"):
        ssh.run_in_guest(None, None, ["true"])


@pytest.mark.parametrize("binary", ["usbipd.exe", "powershell.exe", "ssh", "wslpath", "usbip"])
def test_subprocess_backstop_fires_for_every_hardware_binary(binary):
    """The backstop for a future code path that reaches one of these without
    going through a seam above -- proven for each name PHASE.md lists, not
    just one."""
    with pytest.raises(AssertionError, match="unmocked"):
        subprocess.run([binary, "--version"])


def test_subprocess_backstop_is_not_a_blanket_ban():
    """test_repo_hygiene.py depends on `git` reaching the real
    `subprocess.run` -- this is what proves the backstop is a hardware
    denylist, not every executable."""
    proc = subprocess.run(["git", "--version"], capture_output=True, text=True)
    assert proc.returncode == 0


@pytest.mark.allow_hardware
def test_allow_hardware_marker_lets_the_real_seam_through():
    """The opt-in escape hatch itself: marked, ``find_usbipd_exe`` reaches
    its real implementation instead of the guard -- proven by the real
    not-found error surfacing, on a configured path that genuinely doesn't
    exist, rather than the guard's own AssertionError."""
    with pytest.raises(usbipd.errors.UsbipdNotFoundError):
        usbipd.find_usbipd_exe(configured_path="/nonexistent/definitely-not-usbipd.exe")

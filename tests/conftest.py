"""Suite-wide hardware guard (PHASE.md phase 6.1 task 1).

An early draft of ``test_exit_code_contract.py`` let a real elevated
``policy add`` reach the live host before ``elevate.run_elevated`` was
mocked in that test. It only failed because elevation was declined. The
guard that caught it was added *inside that one file*
(``_never_really_elevate`` there) -- every other test file that touches
elevation, SSH, or ``usbipd.exe`` is responsible for mocking those seams
itself, and the next file added inherits exactly the gap the escaped draft
had.

This file makes reaching real hardware from the test suite a hard failure by
default, everywhere, rather than something each file has to remember.

Two layers:

1. **Seam-level.** The four functions that are this project's own single
   point of contact with real hardware/host/guest are replaced, for the
   whole session, with something that raises instead of running. A test
   that wants the genuine implementation opts in per-test with
   ``@pytest.mark.allow_hardware`` (see below) rather than mocking around
   this file.
2. **Argv-level backstop.** ``subprocess.run`` itself is patched so a call
   whose executable is one of the hardware-reaching binaries below fails,
   catching any future code path that doesn't go through the seams. This is
   deliberately *not* a blanket subprocess ban -- ``test_repo_hygiene.py``
   legitimately shells out to ``git ls-files``, and ``context.py``
   legitimately calls ``cmd.exe`` to resolve ``%APPDATA%`` from WSL. Only
   the enumerated hardware binaries are denied; everything else passes
   through to the real ``subprocess.run``.

**What this does not, and cannot, catch:** a call that reaches hardware
through some binary not in ``_HARDWARE_BINARIES`` (e.g. a future dependency
that shells out to something not on this list), or a seam replaced by a
test's own mock that happens to be wrong (mocking is still on the test
author, this only stops *unmocked* seams from running for real). See
``docs/IMPLEMENTATION-NOTES.md`` for the full list.

``@pytest.mark.allow_hardware`` -- who uses it and why: exactly the tests
that are themselves the unit tests *for* one of the four seams below
(``test_elevate.py``'s ``run_elevated`` tests, most of ``test_ssh.py``'s
``run_in_guest`` tests) plus a handful of ``test_exit_code_contract.py``
tests that deliberately drive the real ``find_usbipd_exe``/``_run``/
``run_in_guest`` with only ``subprocess.run`` faked underneath, matching
that file's own stated convention of faking no higher than the true I/O
boundary. Every one of those tests already fakes ``subprocess.run`` (or,
for the ``find_usbipd_exe``-only case, has nothing left downstream to
fake -- the real function never gets past a filesystem check that
genuinely fails on this box) -- the marker lets the seam call through to
its real implementation, it does not by itself skip the argv backstop's
protection against an actual process spawn reaching hardware, because
these tests never let a real spawn happen in the first place.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest

from usbipd_mapper.host import elevate, ssh, usbipd

# (module, attribute) for each of the project's own seams onto real
# hardware/host/guest (PHASE.md: "Default deny at the project's own seams").
_SEAM_TARGETS: list[tuple[Any, str]] = [
    (usbipd, "find_usbipd_exe"),
    (usbipd, "_run"),
    (elevate, "run_elevated"),
    (ssh, "run_in_guest"),
]

# Executables that reach a real host, guest, or piece of hardware. Denied at
# the subprocess level as a backstop for any future code path that bypasses
# the seams above. Everything else -- notably `git`, which
# test_repo_hygiene.py shells out to -- passes through untouched.
_HARDWARE_BINARIES = {"usbipd.exe", "powershell.exe", "ssh", "wslpath", "usbip"}

_real_subprocess_run = subprocess.run

# Toggled per-test by _hardware_guard_marker below. A dict, not a bare bool,
# so the closures created once at session start keep seeing live state.
_allow_hardware = {"active": False}


def _current_test() -> str:
    return os.environ.get("PYTEST_CURRENT_TEST", "<unknown test>")


def _seam_wrapper(qualified_name: str, original: Callable[..., Any]) -> Callable[..., Any]:
    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        if _allow_hardware["active"]:
            return original(*args, **kwargs)
        raise AssertionError(
            f"{qualified_name} was called, unmocked, during {_current_test()} -- "
            "this test suite must never reach live hardware. Mock this seam "
            "in the test, or if it must run for real, mark the test "
            "@pytest.mark.allow_hardware (see tests/conftest.py)."
        )

    return _wrapped


def _binary_name(argv: Any) -> str:
    if not argv:
        return ""
    return Path(str(argv[0])).name.lower()


def _guarded_subprocess_run(*args: Any, **kwargs: Any):
    argv = args[0] if args else kwargs.get("args")
    name = _binary_name(argv)
    if not _allow_hardware["active"] and name in _HARDWARE_BINARIES:
        raise AssertionError(
            f"subprocess.run(...) invoked {name!r}, unmocked, during {_current_test()} -- "
            "this test suite must never reach live hardware. Mock the seam "
            "that issues this call, or mark the test @pytest.mark.allow_hardware "
            "(see tests/conftest.py)."
        )
    return _real_subprocess_run(*args, **kwargs)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "allow_hardware: opt this one test out of the hardware guard "
        "(tests/conftest.py) so it can call the real seam it exercises. "
        "Apply per-test, never per-file.",
    )


@pytest.fixture(scope="session", autouse=True)
def _hardware_guard():
    """Default-deny the project's hardware seams for the whole session, plus
    an argv-level backstop on ``subprocess.run`` (PHASE.md phase 6.1 task 1).
    See the module docstring for what this covers and what it does not."""
    mp = pytest.MonkeyPatch()
    for module, attr in _SEAM_TARGETS:
        original = getattr(module, attr)
        qualified_name = f"{module.__name__}.{attr}"
        mp.setattr(module, attr, _seam_wrapper(qualified_name, original))
    mp.setattr(subprocess, "run", _guarded_subprocess_run)
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _hardware_guard_marker(request: pytest.FixtureRequest):
    """Per-test toggle for the session-wide guard above: a test marked
    ``allow_hardware`` gets the real seam implementations; every other test
    gets the raising stand-ins."""
    marker = request.node.get_closest_marker("allow_hardware")
    _allow_hardware["active"] = marker is not None
    try:
        yield
    finally:
        _allow_hardware["active"] = False

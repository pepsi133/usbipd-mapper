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
author, this only stops *unmocked* seams from running for real). Also:
``cmd.exe``, ``sudo`` and ``lsmod`` all pass the backstop untouched.
``cmd.exe`` is a deliberate exemption -- ``context.py`` genuinely needs it
from WSL to resolve ``%APPDATA%`` -- but it has a live consequence worth
naming: an unmocked test that reaches it can resolve, and therefore read or
write, the user's **real** config store (PHASE.md phase 6.2 task 4; not a
defect, since that's live user state rather than hardware, and so outside
this guard's scope -- see ``docs/IMPLEMENTATION-NOTES.md``). See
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
its real implementation.

**The marker lifts the seam layer only (PHASE.md phase 6.2 task 3).** The
argv backstop reads no marker at all and stays armed for every test,
marked or not: a marked test's own claim that it fakes ``subprocess.run``
beneath the real seam is exactly the thing worth a second, unconditional
check, not the thing the marker should get to also switch off. A marked
test that turns out to let a real spawn through still hits the backstop and
fails loudly, rather than the marker silently covering for it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Callable

import pytest

from usbipd_mapper import context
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


class HardwareBreach(BaseException):
    """Raised by the guard below instead of ``AssertionError`` (PHASE.md
    phase 6.2 task 2). ``cli.main`` has a deliberate, contract-shaped
    ``except Exception`` last resort for real users; ``AssertionError`` is
    an ``Exception``, so a test that drives the guard through ``cli.main``
    and asserts only on the exit code went green while the guard was firing
    -- the breach became an ordinary non-zero return instead of a test
    failure. Subclassing ``BaseException`` instead puts this outside what
    that (or any other reasonable) ``except Exception`` can catch."""


def _current_test() -> str:
    return os.environ.get("PYTEST_CURRENT_TEST", "<unknown test>")


def _seam_wrapper(qualified_name: str, original: Callable[..., Any]) -> Callable[..., Any]:
    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        if _allow_hardware["active"]:
            return original(*args, **kwargs)
        raise HardwareBreach(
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
    """The argv-level backstop. Unlike the seam wrapper above, this does
    **not** consult ``_allow_hardware`` (PHASE.md phase 6.2 task 3): the
    marker opts a test out of the seam-level stand-in only, on the reasoning
    that the test itself fakes ``subprocess.run`` beneath the real seam. If
    that reasoning is wrong for some test -- the real seam it lets through
    reaches one of ``_HARDWARE_BINARIES`` for real -- this still has to
    catch it, marked or not, or the marker becomes a way to spawn real
    hardware with the suite still green."""
    argv = args[0] if args else kwargs.get("args")
    name = _binary_name(argv)
    if name in _HARDWARE_BINARIES:
        raise HardwareBreach(
            f"subprocess.run(...) invoked {name!r}, unmocked, during {_current_test()} -- "
            "this test suite must never reach live hardware. Mock the seam "
            "that issues this call -- @pytest.mark.allow_hardware only lifts "
            "the seam-level stand-in, this backstop stays armed regardless "
            "(see tests/conftest.py)."
        )
    return _real_subprocess_run(*args, **kwargs)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "allow_hardware: opt this one test out of the seam-level hardware "
        "guard (tests/conftest.py) so it can call the real seam it "
        "exercises. Does not lift the argv-level subprocess backstop, "
        "which stays armed regardless. Apply per-test, never per-file.",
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
def _isolated_config_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """closure D10: every test starts with ``USBIPD_MAPPER_CONFIG_DIR``
    pointed at its own scratch directory. ``context.resolve_config_dir``
    honours the variable below ``--config-dir``, so a test that mocks the
    hardware seams but forgets the config store can no longer read or write
    the user's real ``%APPDATA%\\usbipd-mapper`` (the ``cmd.exe`` exemption
    in the module docstring above is exactly how it got there). A test that
    needs the per-context default deletes the variable itself, the way
    ``test_context.py`` already does."""
    monkeypatch.setenv(context.CONFIG_DIR_ENV_VAR, str(tmp_path))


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

"""``host/bootid.py`` — the host's ``LastBootUpTime`` (docs/MEASURED.md
"Host boot identity", PHASE.md task 3).

Every path here is about *not* failing: the value is only ever compared for
equality with what a lease recorded, and every way of not getting it has to
come back as ``None`` so ``sweep`` leaves boot-scoped leases alone rather
than guessing.
"""

from __future__ import annotations

import subprocess

import pytest

from usbipd_mapper.host import bootid


@pytest.fixture(autouse=True)
def clean_cache():
    bootid.reset_cache()
    yield
    bootid.reset_cache()


class _Proc:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def test_reads_the_trimmed_powershell_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc(0, "2026-08-25T17:46:28.5000000Z\r\n"))
    assert bootid.read_boot_id() == "2026-08-25T17:46:28.5000000Z"


def test_it_asks_for_a_round_trip_utc_string(monkeypatch):
    """Locale-independent and identical from Windows or WSL interop — that
    is what makes equality against a stored value meaningful (one
    state.json, written from either side)."""
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return _Proc(0, "x")

    monkeypatch.setattr(subprocess, "run", fake_run)
    bootid.read_boot_id()
    assert seen["argv"][0] == "powershell.exe"
    assert "Win32_OperatingSystem" in seen["argv"][-1]
    assert "ToUniversalTime" in seen["argv"][-1]


@pytest.mark.parametrize(
    "outcome",
    [
        _Proc(1, ""),
        _Proc(0, "   "),
        FileNotFoundError("powershell.exe"),
        subprocess.TimeoutExpired("powershell.exe", 15.0),
    ],
)
def test_every_failure_is_none_not_an_exception(monkeypatch, outcome):
    def fake_run(*a, **kw):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert bootid.read_boot_id() is None


def test_the_value_is_read_once_per_process(monkeypatch):
    """A process cannot outlive the boot it runs in, so caching is correct
    by construction."""
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append(1) or _Proc(0, "B1"))
    assert bootid.current_boot_id() == "B1"
    assert bootid.current_boot_id() == "B1"
    assert len(calls) == 1


def test_a_failed_read_is_cached_too(monkeypatch):
    """A box without powershell.exe will not grow one mid-run; retrying once
    a second forever is worse than being wrong once."""
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append(1) or _Proc(1, ""))
    assert bootid.current_boot_id() is None
    assert bootid.current_boot_id() is None
    assert len(calls) == 1


def test_refresh_forces_a_re_read(monkeypatch):
    values = ["B1", "B2"]
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc(0, values.pop(0)))
    assert bootid.current_boot_id() == "B1"
    assert bootid.current_boot_id(refresh=True) == "B2"


# ── a failed read is retried on a long backoff ──


def test_a_failed_read_is_retried_after_the_backoff(monkeypatch):
    """Caching one failed PowerShell launch for the process lifetime would
    stamp every boot-scoped lease `sweep` checks with a `None` boot id for
    the rest of the run — a WSL interop hiccup at startup must heal itself."""
    calls = []
    values = [_Proc(1, ""), _Proc(0, "B1")]
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append(1) or values[len(calls) - 1])
    clock = [1000.0]
    monkeypatch.setattr(bootid.time, "monotonic", lambda: clock[0])

    assert bootid.current_boot_id() is None
    clock[0] += bootid.FAILURE_RETRY_SECONDS + 1
    assert bootid.current_boot_id() == "B1"
    assert len(calls) == 2


def test_a_failed_read_is_not_retried_before_the_backoff(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append(1) or _Proc(1, ""))
    clock = [1000.0]
    monkeypatch.setattr(bootid.time, "monotonic", lambda: clock[0])

    assert bootid.current_boot_id() is None
    clock[0] += bootid.FAILURE_RETRY_SECONDS - 1
    assert bootid.current_boot_id() is None
    assert len(calls) == 1


def test_a_successful_read_is_never_retried(monkeypatch):
    """A process cannot outlive its own boot, so a success stays cached
    however long the process runs."""
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append(1) or _Proc(0, "B1"))
    clock = [1000.0]
    monkeypatch.setattr(bootid.time, "monotonic", lambda: clock[0])

    assert bootid.current_boot_id() == "B1"
    clock[0] += bootid.FAILURE_RETRY_SECONDS * 100
    assert bootid.current_boot_id() == "B1"
    assert len(calls) == 1

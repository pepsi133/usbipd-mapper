"""``common/leases.py`` — duration grammar, the lease record, expiry
(PHASE.md task 4).

Pure unit tests: no ``usbipd.exe``, no host. The parts that need a live host
(a real ``LastBootUpTime``, a real ``detach``) are exercised in
``test_sweep_cli.py`` against a faked device list, and live in the phase 5
acceptance transcript.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from usbipd_mapper import errors
from usbipd_mapper.common import leases as leases_mod
from usbipd_mapper.common import store as store_mod

NOW = datetime(2026, 8, 30, 12, 0, 0, tzinfo=timezone.utc)


def _lease(**over):
    base = dict(
        id="10c4:ea60/0001",
        busid="3-3",
        vm="lab-vm-01",
        mode=leases_mod.MODE_TTL,
        attached_at="2026-08-30T11:00:00Z",
        expires_at="2026-08-30T13:00:00Z",
    )
    base.update(over)
    return leases_mod.Lease(**base)


# ── duration parsing ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("10m", 600), ("2h", 7200), ("24h", 86400), ("7d", 604800), ("1h30m", 5400), ("1d2h3m", 93780)],
)
def test_parse_duration_accepts_the_documented_spellings(text, seconds):
    assert leases_mod.parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["10", "0", "", "  ", "10s", "1w", "h", "10 m", "-5m", "1.5h", None])
def test_parse_duration_rejects_everything_else(text):
    """A bare integer is the one that matters: silently guessing units is
    how a device stays attached for days."""
    with pytest.raises(errors.UsageError):
        leases_mod.parse_duration(text)


def test_parse_duration_rejects_a_zero_total():
    with pytest.raises(errors.UsageError, match="zero duration"):
        leases_mod.parse_duration("0m")


def test_is_duration_never_raises():
    assert leases_mod.is_duration("1h30m") is True
    assert leases_mod.is_duration("10") is False
    assert leases_mod.is_duration(None) is False


# ── expiry ───────────────────────────────────────────────────────────────


def test_a_ttl_lease_expires_at_its_absolute_instant():
    lease = _lease(expires_at="2026-08-30T11:59:59Z")
    assert leases_mod.is_expired(lease, NOW) is True
    assert leases_mod.expiry_reason(lease, NOW) == "ttl"


def test_a_ttl_lease_with_time_left_is_not_expired():
    assert leases_mod.is_expired(_lease(), NOW) is False


def test_expiry_is_inclusive_of_the_exact_instant():
    assert leases_mod.is_expired(_lease(expires_at=leases_mod.iso_utc(NOW)), NOW) is True


def test_a_permanent_lease_never_expires():
    lease = _lease(mode=leases_mod.MODE_PERMANENT, expires_at=None)
    assert leases_mod.is_expired(lease, NOW + timedelta(days=3650)) is False


def test_an_unparseable_expires_at_does_not_raise():
    """A lease record is user-editable JSON on disk; one bad field must not
    take down the sweep of every other lease."""
    assert leases_mod.is_expired(_lease(expires_at="not a date"), NOW) is False


# ── compute_expiry ───────────────────────────────────────────────────────


def test_compute_expiry_turns_a_ttl_into_an_absolute_utc_instant():
    assert leases_mod.compute_expiry(leases_mod.MODE_TTL, "2h", NOW) == "2026-08-30T14:00:00Z"


def test_compute_expiry_is_none_for_permanent():
    assert leases_mod.compute_expiry(leases_mod.MODE_PERMANENT, None, NOW) is None


def test_compute_expiry_rejects_a_ttl_mode_with_no_ttl():
    with pytest.raises(errors.UsageError):
        leases_mod.compute_expiry(leases_mod.MODE_TTL, None, NOW)


# ── rendering ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("expires", "expected"),
    [
        ("2026-09-01T09:48:00Z", "in 1d 21h"),
        ("2026-08-31T09:48:00Z", "in 21h 48m"),
        ("2026-08-30T12:30:00Z", "in 30m"),
        ("2026-08-30T12:00:30Z", "in <1m"),
    ],
)
def test_format_remaining_human_rendering(expires, expected):
    assert leases_mod.format_remaining(_lease(expires_at=expires), NOW) == expected


def test_format_remaining_special_cases():
    assert leases_mod.format_remaining(_lease(expires_at="2026-08-30T11:00:00Z"), NOW) == "expired"
    assert leases_mod.format_remaining(_lease(mode=leases_mod.MODE_PERMANENT, expires_at=None), NOW) == "never"


# ── persistence ──────────────────────────────────────────────────────────


def test_round_trip_through_state_json(tmp_path):
    path = tmp_path / "state.json"
    leases_mod.save(path, [_lease()])
    loaded = leases_mod.load(path)
    assert loaded == [_lease()]


def test_save_preserves_history_and_pending(tmp_path):
    """``store.save``'s round trip is what makes this work; a lease rewrite
    must not truncate what other phases wrote."""
    path = tmp_path / "state.json"
    doc = store_mod.StateDoc(
        records={
            "dev-1": store_mod.HistoryRecord(
                id="dev-1", first_seen="2026-01-01T00:00:00Z", last_seen="2026-01-01T00:00:00Z"
            )
        },
        pending=[{"id": "dev-9", "busid": "7-1"}],
    )
    store_mod.save(path, doc)

    leases_mod.save(path, [_lease()])

    raw = json.loads(path.read_text())
    assert [d["id"] for d in raw["devices"]] == ["dev-1"]
    assert raw[store_mod.PENDING_KEY] == [{"id": "dev-9", "busid": "7-1"}]
    assert raw["leases"][0]["busid"] == "3-3"


def test_from_dict_tolerates_a_hand_edited_record():
    lease = leases_mod.Lease.from_dict(
        {"id": "x", "busid": "3-3", "vm": "v", "mode": "ttl", "attached_at": "t", "expires_at": None, "boot_id": None}
    )
    assert lease.mode == "ttl"
    # No expiry recorded -> nothing to expire on the clock. It is swept by
    # the "device is no longer attached" check instead, never the clock.
    assert leases_mod.is_expired(lease, NOW) is False


def test_from_dict_ignores_unknown_keys():
    lease = leases_mod.Lease.from_dict({"id": "x", "vm": "v", "mode": "ttl", "attached_at": "t", "who": "?"})
    assert lease.id == "x"
    assert lease.busid is None


def test_from_dict_defaults_a_missing_mode_to_permanent():
    lease = leases_mod.Lease.from_dict({"id": "x", "vm": "v", "attached_at": "t"})
    assert lease.mode == leases_mod.MODE_PERMANENT


def test_replace_swaps_the_same_device_and_keeps_the_others():
    old = _lease(id="a", busid="1-1")
    other = _lease(id="b", busid="2-2")
    new = _lease(id="a", busid="1-1", vm="lab-vm-02")
    assert leases_mod.replace([old, other], new) == [other, new]


def test_load_of_a_missing_file_is_empty(tmp_path):
    assert leases_mod.load(tmp_path / "nope.json") == []


# ── survives_reboot (PHASE.md task 7) ────────────────────────────────────


def test_a_ttl_lease_made_in_an_earlier_boot_survives():
    assert leases_mod.survives_reboot(_lease(boot_id="boot-a"), "boot-b") is True


def test_a_ttl_lease_made_in_this_boot_does_not():
    """Same boot means the device really did go away -- dropped as gone is
    the correct reading."""
    assert leases_mod.survives_reboot(_lease(boot_id="boot-a"), "boot-a") is False


def test_a_permanent_lease_never_survives_via_this_mechanism():
    """No expiry to bound a kept-but-unattached record, and nothing in this
    build ever re-attaches a permanent lease -- see the docstring."""
    assert leases_mod.survives_reboot(_lease(mode=leases_mod.MODE_PERMANENT, boot_id="boot-a"), "boot-b") is False


@pytest.mark.parametrize("lease_boot,current", [(None, "boot-b"), ("boot-a", None)])
def test_a_missing_boot_id_on_either_side_decides_nothing(lease_boot, current):
    assert leases_mod.survives_reboot(_lease(boot_id=lease_boot), current) is False


# ── closure D3: remove ─────────────────────────────────────────────────────


def test_remove_drops_only_the_named_device():
    keep = leases_mod.Lease(id="0403:6001/AAAA", busid="6-4", vm="lab-vm-01", mode="permanent", attached_at="")
    gone = leases_mod.Lease(id="10c4:ea60/0001", busid="3-3", vm="lab-vm-01", mode="permanent", attached_at="")
    assert leases_mod.remove([keep, gone], gone.id) == [keep]
    assert leases_mod.remove([keep], gone.id) == [keep]

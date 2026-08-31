"""common/rules.py -- durable_match_for (PHASE.md task 1, non-negotiable 1).

Every test here either produces exactly {vid_pid, serial} or refuses --
`durable_match_for` has no third shape. The last test in this file is the
tier-deletion regression the phase prompt explicitly asks for: it must fail
if a busid or location tier is ever reintroduced.
"""

from __future__ import annotations

import pytest

from usbipd_mapper import errors
from usbipd_mapper.common import identity, rules
from usbipd_mapper.common.device import Device


def _dev(busid="3-3", vid="10c4", pid="ea60", serial="0001", description="CP2102"):
    return Device(
        id=identity.canonical_id(vid, pid, serial, busid),
        instance_id=rf"USB\VID_{vid.upper()}&PID_{pid.upper()}\{serial}",
        busid=busid,
        vid=vid,
        pid=pid,
        serial=serial,
        description=description,
        client_ip=None,
        persisted_guid=None,
        state="NotShared",
        is_serial=identity.is_serial(serial),
    )


def test_durable_match_prefers_a_real_serial():
    dev = _dev(serial="0001")
    assert rules.durable_match_for(dev, [dev]) == {"vid_pid": "10c4:ea60", "serial": "0001"}


def test_refuses_when_serial_is_a_windows_port_path_tail():
    """`identity.is_serial` already knows `5&3B5FD5D2&0&9` isn't a serial --
    this must refuse, never fall back to busid or a synthesized location."""
    dev = _dev(serial="5&3B5FD5D2&0&9")
    with pytest.raises(errors.NoDurableMatchError) as excinfo:
        rules.durable_match_for(dev, [dev])
    assert excinfo.value.exit_code == 10
    assert "port-path" in excinfo.value.message
    assert "vid_pid alone" in excinfo.value.message


def test_refuses_when_serial_is_absent():
    dev = _dev(serial=None)
    with pytest.raises(errors.NoDurableMatchError) as excinfo:
        rules.durable_match_for(dev, [dev])
    assert "no serial at all" in excinfo.value.message


def test_refuses_when_a_factory_default_serial_collides_live():
    """Two live CP2102s both reporting '0001' -- a real serial that does not
    discriminate must take the refusal path exactly like a missing one."""
    a = _dev(busid="3-3", serial="0001")
    b = _dev(busid="3-5", serial="0001")
    with pytest.raises(errors.NoDurableMatchError) as excinfo:
        rules.durable_match_for(a, [a, b])
    assert "3-5" in excinfo.value.detail["colliding_busids"]
    assert "does not discriminate" in excinfo.value.message


def test_collision_check_only_looks_at_the_same_model():
    """A serial collision on a *different* vid_pid must not spuriously
    block matching this device."""
    a = _dev(busid="3-3", vid="10c4", pid="ea60", serial="0001")
    other_model = _dev(busid="3-5", vid="0403", pid="6001", serial="0001")
    assert rules.durable_match_for(a, [a, other_model]) == {"vid_pid": "10c4:ea60", "serial": "0001"}


def test_durable_match_never_reintroduces_a_busid_or_location_tier():
    """Regression guard for the highest-risk edit in the phase: whatever
    durable_match_for returns (or the detail of what it refuses), it must
    never contain a busid or location value as a match key -- an address is
    never persisted as identity (non-negotiable 1)."""
    cases = [
        _dev(busid="3-3", serial="0001"),  # usable serial
        _dev(busid="6-2", serial="5&3B5FD5D2&0&9"),  # port-path tail
        _dev(busid="9-1", serial=None),  # no serial
    ]
    for dev in cases:
        try:
            match = rules.durable_match_for(dev, cases)
        except errors.NoDurableMatchError:
            continue
        assert set(match.keys()) <= {"vid_pid", "serial"}
        assert "busid" not in match
        assert "location" not in match

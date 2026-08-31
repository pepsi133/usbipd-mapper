"""``host.enrollment`` unit tests (PHASE.md task 3, acceptance item 5).

The scenario every test here is a variation of was measured on the
predecessor, not imagined (docs/MEASURED.md "Bus addressing"): a reboot
renumbered the bus, an AutoBind policy stayed pinned to a busid, and that
busid came back holding a different device than the policy was created for.
The occupant was reported ``Allowed``, which is the state an unelevated
enrollment check would otherwise treat as "already enrolled, nothing to
verify" — so a power cycle alone was enough to make a device nobody chose
attachable in one unelevated command.

This module (``host/enrollment.py``) is ported whole from the predecessor,
minus the ``--yes`` override path (non-negotiable 2 / PHASE.md task 3) —
there is no CLI attach command yet to wire ``check()`` into (that lands in
phase 3, "the check lives in front of attach"), so these tests exercise
``check``/``adopt``/``drifted`` directly rather than through the CLI.
"""

from __future__ import annotations

from pathlib import Path

from usbipd_mapper.common import store as store_mod
from usbipd_mapper.common.device import Device
from usbipd_mapper.host import enrollment

# The two devices from the measured reboot-renumbering scenario, and the
# socket the policy was pinned to.
NRF_ID = "1915:521f/0A1B2C3D4E5F"
POLY_ID = "047f:0162/5A5A5A5A5A5A5A5A5A5A5A5A5A5A5A5A"
GUID = "aaaaaaaa-2222-3333-4444-555555555555"
BUSID = "10-1"

# The socket is Allowed, so an unelevated check never reads it as "nothing to
# verify" -- `Device.from_raw` derives Allowed purely from this policy text
# matching the busid, exactly as it does live.
POLICY_TEXT = (
    "Policy rules:\n"
    "GUID                                  EFFECT  OPERATION  BUSID  VID:PID  \n"
    f"{GUID}  Allow   AutoBind   {BUSID}            \n"
)
HARDWARE_ID_GUID = "bbbbbbbb-1111-2222-3333-444444444444"
HARDWARE_ID_POLICY = (
    "Policy rules:\n"
    "GUID                                  EFFECT  OPERATION  BUSID  VID:PID  \n"
    f"{HARDWARE_ID_GUID}  Allow   AutoBind          047f:0162\n"
)
NO_POLICY = "Policy rules:\nGUID  EFFECT  OPERATION  BUSID  VID:PID\n"

POLY_RAW = {
    "BusId": BUSID,
    "ClientIPAddress": None,
    "Description": "USB Input Device",
    "InstanceId": r"USB\VID_047F&PID_0162\5A5A5A5A5A5A5A5A5A5A5A5A5A5A5A5A",
    "PersistedGuid": None,
}
POLY_SIBLING_ID = "047f:0162/AAAA1111BBBB2222CCCC3333DDDD4444"
POLY_SIBLING_RAW = {
    "BusId": "10-2",
    "ClientIPAddress": None,
    "Description": "USB Input Device",
    "InstanceId": r"USB\VID_047F&PID_0162\AAAA1111BBBB2222CCCC3333DDDD4444",
    "PersistedGuid": None,
}
NRF_RAW = {
    "BusId": "6-1",
    "ClientIPAddress": None,
    "Description": "USB Serial Device (COM10)",
    "InstanceId": r"USB\VID_1915&PID_521F\0A1B2C3D4E5F",
    "PersistedGuid": None,
}


def _device(raw: dict, policy_text: str = POLICY_TEXT) -> Device:
    return Device.from_raw(raw, policy_text)


def _records(**guids: str) -> dict[str, store_mod.HistoryRecord]:
    """History keyed by canonical id, with ``policy_guid`` set where the
    caller says — the exact half of ``state.json`` the identity check reads."""
    out = {}
    for dev_id, guid in guids.items():
        real_id = {"nrf": NRF_ID, "poly": POLY_ID, "sibling": POLY_SIBLING_ID}[dev_id]
        out[real_id] = store_mod.HistoryRecord(
            id=real_id,
            first_seen="2026-08-30T10:00:00Z",
            last_seen="2026-08-30T10:00:00Z",
            descriptions=["USB Serial Device (COM10)" if dev_id == "nrf" else "USB Input Device"],
            policy_guid=guid or None,
        )
    return out


def _devices(raws: list[dict], policy_text: str = POLICY_TEXT) -> list[Device]:
    return [Device.from_raw(raw, policy_text) for raw in raws]


# ── host/enrollment.check ────────────────────────────────────────────────


def test_the_device_the_policy_was_created_for_matches():
    occ = enrollment.check(_device({**NRF_RAW, "BusId": BUSID}), _records(nrf=GUID), POLICY_TEXT)
    assert occ.status == enrollment.MATCH and not occ.must_refuse


def test_a_different_occupant_of_the_enrolled_socket_is_a_mismatch():
    """The reboot-renumbering case itself: the policy is the nRF's, the
    socket now holds the Poly."""
    occ = enrollment.check(_device(POLY_RAW), _records(nrf=GUID), POLICY_TEXT)
    assert occ.status == enrollment.MISMATCH
    assert occ.must_refuse
    assert occ.enrolled_id == NRF_ID and occ.guid == GUID


def test_a_policy_nothing_claims_is_unrecorded_not_allowed():
    """A rule created outside the tool, or one whose record was lost, is
    indistinguishable from one a reboot moved here — so it refuses rather
    than guessing in the permissive direction."""
    occ = enrollment.check(_device(POLY_RAW), _records(), POLICY_TEXT)
    assert occ.status == enrollment.UNRECORDED and occ.must_refuse


def test_an_unrecorded_hardware_id_policy_refuses_like_any_other():
    """``policy.add_args`` only ever emits ``--busid``, so every hardware-id
    rule this check can meet was created outside the tool -- as unrecorded
    as the busid rules that get refused, and wider in effect, since it makes
    every device of the model Allowed. Letting it through on scope alone
    would have the asymmetry backwards."""
    occ = enrollment.check(_device(POLY_RAW, HARDWARE_ID_POLICY), _records(), HARDWARE_ID_POLICY)
    assert occ.status == enrollment.UNRECORDED and occ.must_refuse


def test_a_recorded_hardware_id_policy_warns_but_does_not_refuse():
    """Once a record claims it, the rule has a known subject and the only
    remaining fact is its breadth -- worth saying, not worth refusing over."""
    dev = _device(POLY_RAW, HARDWARE_ID_POLICY)
    occ = enrollment.check(dev, _records(poly=HARDWARE_ID_GUID), HARDWARE_ID_POLICY)
    assert occ.status == enrollment.HARDWARE_ID and not occ.must_refuse
    assert "covers every 047f:0162" in enrollment.warning_message(dev, occ)


def test_a_sibling_unit_of_a_recorded_hardware_id_model_is_not_a_mismatch():
    """The scope distinction. A busid rule claimed by another device means
    the address was reused -- refuse. A hardware-id rule claimed by another
    unit of the same model means exactly what the rule says it covers, so it
    proceeds, warning that the rule was recorded against the other unit."""
    dev = _device(POLY_SIBLING_RAW, HARDWARE_ID_POLICY)
    occ = enrollment.check(dev, _records(poly=HARDWARE_ID_GUID), HARDWARE_ID_POLICY)
    assert occ.status == enrollment.HARDWARE_ID and not occ.must_refuse
    assert "not this unit" in enrollment.warning_message(dev, occ)


def test_no_policy_at_all_is_nothing_to_check():
    occ = enrollment.check(_device(POLY_RAW, NO_POLICY), _records(), NO_POLICY)
    assert occ.status == enrollment.NO_POLICY and not occ.must_refuse


def test_the_refusal_message_names_both_devices_and_the_way_out_and_no_yes_override():
    dev = _device(POLY_RAW)
    message = enrollment.refusal_message(dev, enrollment.check(dev, _records(nrf=GUID), POLICY_TEXT))
    assert NRF_ID in message  # who the policy was for
    assert POLY_ID in message  # who is in the socket now
    assert "release 10-1" in message and "enroll 10-1" in message
    assert "--yes" not in message


def test_the_unrecorded_refusal_message_has_no_yes_override_either():
    dev = _device(POLY_RAW)
    message = enrollment.refusal_message(dev, enrollment.check(dev, _records(), POLICY_TEXT))
    assert "--yes" not in message


def test_there_is_no_override_warning_function_left():
    """Non-negotiable 2 / PHASE.md task 3: the override path is deleted
    entirely, not merely unreachable -- ``override_warning`` no longer
    exists on the module at all."""
    assert not hasattr(enrollment, "override_warning")


# ── host/enrollment.drifted ──────────────────────────────────────────────


def test_drift_reports_the_policy_that_moved_onto_another_device():
    devices = _devices([POLY_RAW, NRF_RAW])
    records = _records(nrf=GUID)
    (drift,) = enrollment.drifted(records, devices, POLICY_TEXT)
    assert drift.enrolled_id == NRF_ID and drift.occupant_id == POLY_ID
    assert drift.busid == BUSID and not drift.vacant
    line = enrollment.drift_line(drift)
    assert "was created for" in line and "now covers" in line and "release 10-1" in line


def test_drift_reports_an_enrolled_socket_that_is_now_empty():
    """Not a live mis-attribution, but the precondition for one: whatever is
    plugged in there next inherits the enrollment."""
    devices = _devices([NRF_RAW])
    records = _records(nrf=GUID)
    (drift,) = enrollment.drifted(records, devices, POLICY_TEXT)
    assert drift.vacant and "now empty" in enrollment.drift_line(drift)


def test_the_vacant_remedy_names_where_the_device_went_not_the_empty_socket():
    """`release` resolves its selector against live devices, so a remedy
    naming the vacant busid would hand back a command that fails with "no
    device matches". The nRF moved to 6-1, so that is what the remedy has
    to say."""
    devices = _devices([NRF_RAW])
    records = _records(nrf=GUID)
    (drift,) = enrollment.drifted(records, devices, POLICY_TEXT)
    line = enrollment.drift_line(drift)
    assert drift.enrolled_busid == "6-1"
    assert "release 6-1" in line
    assert f"release {BUSID}" not in line


def test_the_vacant_remedy_says_so_when_the_device_is_gone_entirely():
    records = _records(nrf=GUID)
    (drift,) = enrollment.drifted(records, [], POLICY_TEXT)
    assert drift.enrolled_busid is None
    assert "not plugged in" in enrollment.drift_line(drift)


def test_no_drift_when_the_enrolled_device_is_still_in_its_socket():
    devices = _devices([{**NRF_RAW, "BusId": BUSID}])
    records = _records(nrf=GUID)
    assert enrollment.drifted(records, devices, POLICY_TEXT) == []


def test_a_hardware_id_policy_cannot_drift():
    """It was written against a model, and the model does not change when
    the bus renumbers — so it is skipped rather than reported every boot."""
    devices = _devices([POLY_RAW, NRF_RAW], HARDWARE_ID_POLICY)
    records = _records(nrf=HARDWARE_ID_GUID)
    assert enrollment.drifted(records, devices, HARDWARE_ID_POLICY) == []


def test_a_recorded_guid_no_longer_in_the_policy_list_is_not_drift():
    """Someone removed the rule outside this tool. Stale bookkeeping, not a
    mis-aimed enrollment — and there is no socket left to warn about."""
    devices = _devices([POLY_RAW, NRF_RAW], NO_POLICY)
    records = _records(nrf=GUID)
    assert enrollment.drifted(records, devices, NO_POLICY) == []


# ── enrollment.adopt: one claimant per GUID ──────────────────────────────


def test_adopting_a_rule_clears_the_record_that_claimed_it_before():
    """Two records claiming one GUID breaks the uniqueness
    ``_record_for_guid`` assumes, and would have made which one wins a
    matter of dict order."""
    records = _records(nrf=GUID, poly="")
    displaced = enrollment.adopt(records, GUID, _device(POLY_RAW))
    assert records[NRF_ID].policy_guid is None
    assert records[POLY_ID].policy_guid == GUID
    assert displaced and NRF_ID in displaced and POLY_ID in displaced


def test_adopting_says_whose_rule_it_took():
    """A refusal points at `enroll` as the remedy, which converts the
    mismatch into a match -- this must not happen with nothing said."""
    displaced = enrollment.adopt(_records(nrf=GUID, poly=""), GUID, _device(POLY_RAW))
    assert displaced and "was recorded for" in displaced
    assert "release 10-1" in displaced


def test_a_first_enrollment_displaces_nothing():
    records = _records(poly="")
    assert enrollment.adopt(records, GUID, _device(POLY_RAW)) is None
    assert records[POLY_ID].policy_guid == GUID


def test_re_adopting_the_same_rule_for_the_same_device_is_quiet():
    records = _records(poly=GUID)
    assert enrollment.adopt(records, GUID, _device(POLY_RAW)) is None
    assert records[POLY_ID].policy_guid == GUID


def test_adopting_makes_the_refused_device_attachable(tmp_path: Path):
    """End to end: a refusal recommends `enroll` as the remedy, so the
    remedy has to actually work -- and has to leave exactly one claimant
    behind."""
    records = _records(nrf=GUID, poly="")
    dev = _device(POLY_RAW)
    assert enrollment.check(dev, records, POLICY_TEXT).status == enrollment.MISMATCH
    enrollment.adopt(records, GUID, dev)
    assert enrollment.check(dev, records, POLICY_TEXT).status == enrollment.MATCH
    assert [r.id for r in records.values() if r.policy_guid] == [POLY_ID]

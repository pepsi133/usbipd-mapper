from usbipd_mapper.common import device


def test_parse_instance_id_normal():
    vid, pid, serial = device.parse_instance_id(r"USB\VID_10C4&PID_EA60\0001")
    assert (vid, pid, serial) == ("10c4", "ea60", "0001")


def test_parse_instance_id_port_path_serial():
    """Some devices carry a Windows port path instead of a serial,
    distinguishable by an '&' in it."""
    vid, pid, serial = device.parse_instance_id(r"USB\VID_0B95&PID_1790\5&3B5FD5D2&0&9")
    assert (vid, pid) == ("0b95", "1790")
    assert "&" in serial


def test_parse_instance_id_unmatched_falls_back():
    vid, pid, serial = device.parse_instance_id(r"USB\ROOT_HUB30\4&1234")
    assert (vid, pid, serial) == ("", "", None)


def test_display_serial_short_is_unchanged():
    assert device.display_serial("0001") == "0001"


def test_display_serial_long_is_truncated():
    assert device.display_serial("5&3B5FD5D204ED") == "…04ED"


def test_display_serial_none_is_dash():
    assert device.display_serial(None) == "-"


def test_policy_allows_matches_busid_as_whole_token():
    text = "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\nxxxx  Allow  AutoBind  4-4  7777:8888\n"
    assert device.policy_allows(text, "4-4", "7777:8888")
    assert not device.policy_allows(text, "1-4", "0000:0000")


def test_policy_allows_does_not_substring_match():
    """'1-1' must not match inside '11-11' etc."""
    text = "xxxx  Allow  AutoBind  11-11  aaaa:bbbb\n"
    assert not device.policy_allows(text, "1-1", "0000:0000")


RAW_ATTACHED = {
    "BusId": "4-1",
    "ClientIPAddress": "192.0.2.10",
    "Description": "Attached device",
    "InstanceId": r"USB\VID_1111&PID_2222\SERIAL1",
    "PersistedGuid": "guid-1",
}
RAW_SHARED_CONNECTED = {
    "BusId": "4-2",
    "ClientIPAddress": None,
    "Description": "Shared connected device",
    "InstanceId": r"USB\VID_3333&PID_4444\SERIAL2",
    "PersistedGuid": "guid-2",
}
RAW_SHARED_ABSENT = {
    "BusId": None,
    "ClientIPAddress": None,
    "Description": "Persisted but unplugged device",
    "InstanceId": r"USB\VID_5555&PID_6666\SERIAL3",
    "PersistedGuid": "guid-3",
}
RAW_ALLOWED = {
    "BusId": "4-4",
    "ClientIPAddress": None,
    "Description": "Allowed device",
    "InstanceId": r"USB\VID_7777&PID_8888\SERIAL4",
    "PersistedGuid": None,
}
RAW_NOT_SHARED = {
    "BusId": "4-5",
    "ClientIPAddress": None,
    "Description": "Not shared device",
    "InstanceId": r"USB\VID_9999&PID_0000\SERIAL5",
    "PersistedGuid": None,
}
POLICY_TEXT = "GUID  EFFECT  OPERATION  BUSID  HARDWARE-ID\nxxxx  Allow  AutoBind  4-4  7777:8888\n"


def test_derive_state_attached_wins_even_if_persisted():
    dev = device.Device.from_raw(RAW_ATTACHED, POLICY_TEXT, "")
    assert dev.state == device.STATE_ATTACHED
    assert dev.connected is True


def test_derive_state_shared_when_bound_not_attached():
    dev = device.Device.from_raw(RAW_SHARED_CONNECTED, POLICY_TEXT, "")
    assert dev.state == device.STATE_SHARED
    assert dev.connected is True


def test_derive_state_shared_but_disconnected():
    dev = device.Device.from_raw(RAW_SHARED_ABSENT, POLICY_TEXT, "")
    assert dev.state == device.STATE_SHARED
    assert dev.connected is False


def test_derive_state_allowed_by_policy():
    dev = device.Device.from_raw(RAW_ALLOWED, POLICY_TEXT, "")
    assert dev.state == device.STATE_ALLOWED
    assert dev.connected is True


def test_derive_state_not_shared_default():
    dev = device.Device.from_raw(RAW_NOT_SHARED, POLICY_TEXT, "")
    assert dev.state == device.STATE_NOT_SHARED


# ── closure D5: the forced flag comes from the text of `usbipd list` ───────

LIST_TEXT = (
    "Connected:\n"
    "BUSID  VID:PID    DEVICE                                                        STATE\n"
    "1-3    046d:c539  Logitech USB Input Device                                     Not shared\n"
    "3-3    10c4:ea60  CP2102 USB to UART Bridge Controller                          Shared (forced)\n"
    "6-4    0403:6001  USB Serial Converter                                          Shared\n"
    "\n"
    "Persisted:\n"
    "GUID                                  DEVICE\n"
)


def test_forced_busids_reads_only_the_forced_rows():
    assert device.forced_busids(LIST_TEXT) == {"3-3"}
    assert device.forced_busids("") == set()


def test_from_raw_sets_forced_from_list_text():
    raw = dict(RAW_SHARED_CONNECTED, BusId="3-3")
    assert device.Device.from_raw(raw, POLICY_TEXT, LIST_TEXT).forced is True
    assert device.Device.from_raw(raw, POLICY_TEXT, "").forced is False
    plain = dict(RAW_SHARED_CONNECTED, BusId="6-4")
    assert device.Device.from_raw(plain, POLICY_TEXT, LIST_TEXT).forced is False

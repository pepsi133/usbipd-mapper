from usbipd_mapper.common import device, identity


def test_is_serial_true_for_real_serial():
    assert identity.is_serial("0001") is True


def test_is_serial_false_for_port_path():
    """A Windows port path contains '&' and is not a serial."""
    assert identity.is_serial("5&3B5FD5D2&0&9") is False


def test_is_serial_false_for_none():
    assert identity.is_serial(None) is False


def test_serial_key_present_for_real_serial():
    assert identity.serial_key("10c4", "ea60", "0001") == "10c4:ea60/0001"


def test_serial_key_none_for_port_path():
    assert identity.serial_key("046d", "c539", "5&3B5FD5D2&0&9") is None


def test_canonical_id_serial_case():
    vid, pid, serial = device.parse_instance_id(r"USB\VID_10C4&PID_EA60\0001")
    assert identity.is_serial(serial) is True
    assert identity.canonical_id(vid, pid, serial, busid="3-3") == "10c4:ea60/0001"


def test_canonical_id_port_path_case():
    vid, pid, serial = device.parse_instance_id(r"USB\VID_046D&PID_C539\5&3B5FD5D2&0&9")
    assert identity.is_serial(serial) is False
    assert identity.canonical_id(vid, pid, serial, busid="1-9") == "046d:c539@1-9"


def test_canonical_id_port_path_falls_back_to_tail_when_no_busid():
    """Persisted-but-absent (BusId: null) port-path device: no live socket
    to key on, so the port-path tail itself stands in."""
    tail = "5&3B5FD5D2&0&9"
    assert identity.canonical_id("046d", "c539", tail, busid=None) == f"046d:c539@{tail}"


def _dev(busid, vid="10c4", pid="ea60", serial="0001", connected=True, state="NotShared"):
    return device.Device(
        id=identity.canonical_id(vid, pid, serial, busid if connected else None),
        instance_id=rf"USB\VID_{vid.upper()}&PID_{pid.upper()}\{serial}",
        busid=busid if connected else None,
        vid=vid,
        pid=pid,
        serial=serial,
        description="CP2102 USB to UART Bridge Controller",
        client_ip=None,
        persisted_guid=None,
        state=state,
        is_serial=identity.is_serial(serial),
    )


def test_find_collisions_flags_two_connected_devices_sharing_a_serial():
    """Two synthetic CP2102s both at the factory-default serial collide."""
    devs = [_dev("3-3"), _dev("3-5")]
    collisions = identity.find_collisions(devs)
    assert set(collisions.keys()) == {"10c4:ea60/0001"}
    assert {d.busid for d in collisions["10c4:ea60/0001"]} == {"3-3", "3-5"}


def test_find_collisions_ignores_disconnected_devices():
    devs = [_dev("3-3"), _dev(None, connected=False)]
    assert identity.find_collisions(devs) == {}


def test_find_collisions_empty_when_serials_differ():
    devs = [_dev("3-3", serial="0001"), _dev("3-5", serial="0002")]
    assert identity.find_collisions(devs) == {}

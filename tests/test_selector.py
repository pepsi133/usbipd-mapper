from pathlib import Path

import pytest

from usbipd_mapper import errors
from usbipd_mapper.common import config, identity, selector
from usbipd_mapper.common.device import Device

_NO_SUCH_FILE = Path("/no/such/usbipd-mapper-config-file.toml")


def _dev(busid, vid, pid, serial):
    return Device(
        id=identity.canonical_id(vid, pid, serial, busid),
        instance_id=rf"USB\VID_{vid.upper()}&PID_{pid.upper()}\{serial}",
        busid=busid,
        vid=vid,
        pid=pid,
        serial=serial,
        description="test device",
        client_ip=None,
        persisted_guid=None,
        state="NotShared",
        is_serial=identity.is_serial(serial),
    )


def test_resolve_by_configured_device_name():
    dev = _dev("3-3", "10c4", "ea60", "0001")
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "uart-bench", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}}]
    assert selector.resolve("uart-bench", [dev], doc) is dev


def test_resolve_by_busid():
    dev = _dev("3-3", "10c4", "ea60", "0001")
    doc = config.load(_NO_SUCH_FILE)
    assert selector.resolve("3-3", [dev], doc) is dev


def test_resolve_by_vid_pid_serial():
    dev = _dev("3-3", "10c4", "ea60", "0001")
    doc = config.load(_NO_SUCH_FILE)
    assert selector.resolve("10c4:ea60/0001", [dev], doc) is dev


def test_resolve_by_bare_vid_pid_when_unique():
    dev = _dev("3-3", "10c4", "ea60", "0001")
    doc = config.load(_NO_SUCH_FILE)
    assert selector.resolve("10c4:ea60", [dev], doc) is dev


def test_resolve_bare_vid_pid_ambiguous_when_more_than_one():
    a = _dev("3-3", "10c4", "ea60", "0001")
    b = _dev("3-5", "10c4", "ea60", "0002")
    doc = config.load(_NO_SUCH_FILE)
    with pytest.raises(errors.SelectorAmbiguousError) as excinfo:
        selector.resolve("10c4:ea60", [a, b], doc)
    assert excinfo.value.exit_code == 6


def test_resolve_not_found():
    doc = config.load(_NO_SUCH_FILE)
    with pytest.raises(errors.SelectorNotFoundError) as excinfo:
        selector.resolve("9-9", [], doc)
    assert excinfo.value.exit_code == 4


def test_looks_like_selector_matches_busid_and_vid_pid_shapes():
    assert selector.looks_like_selector("3-3")
    assert selector.looks_like_selector("10c4:ea60")
    assert selector.looks_like_selector("10c4:ea60/0001")
    assert not selector.looks_like_selector("uart-bench")


def test_validate_new_name_rejects_selector_shaped_name():
    doc = config.load(_NO_SUCH_FILE)
    with pytest.raises(errors.UsageError):
        selector.validate_new_name("10c4:ea60", doc)


def test_validate_new_name_rejects_a_name_already_in_use():
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "taken", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}}]
    with pytest.raises(errors.UsageError):
        selector.validate_new_name("taken", doc)


def test_validate_new_name_accepts_a_free_ordinary_name():
    doc = config.load(_NO_SUCH_FILE)
    selector.validate_new_name("uart-bench-2", doc)  # must not raise

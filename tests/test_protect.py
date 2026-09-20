from usbipd_mapper.common import protect


def test_builtin_devices_are_protected_with_no_config():
    merged = protect.merge([])
    for entry in protect.BUILTIN:
        is_protected, reason = protect.is_protected(entry["vid_pid"], merged)
        assert is_protected
        assert reason == entry["reason"]


def test_unlisted_vid_pid_is_not_protected():
    merged = protect.merge([])
    is_protected, reason = protect.is_protected("ffff:ffff", merged)
    assert not is_protected
    assert reason is None


def test_config_can_disable_a_builtin_entry():
    vid_pid = protect.BUILTIN[0]["vid_pid"]
    merged = protect.merge([{"vid_pid": vid_pid, "reason": "bench-only unit", "protected": False}])
    is_protected, reason = protect.is_protected(vid_pid, merged)
    assert not is_protected
    assert reason is None


def test_config_can_add_a_new_protected_entry():
    merged = protect.merge([{"vid_pid": "aaaa:bbbb", "reason": "test rig fixture", "protected": True}])
    is_protected, reason = protect.is_protected("aaaa:bbbb", merged)
    assert is_protected
    assert reason == "test rig fixture"


def test_config_entry_missing_protected_key_defaults_true():
    merged = protect.merge([{"vid_pid": "aaaa:bbbb", "reason": "no protected key"}])
    is_protected, _ = protect.is_protected("aaaa:bbbb", merged)
    assert is_protected


def test_kinesis_keyboard_is_builtin_protected():
    """closure D1: the host's keyboard is as dangerous to bind away as its
    mouse -- with neither there is no way to answer the UAC prompt that
    would undo the bind."""
    merged = protect.merge([])
    is_protected, reason = protect.is_protected("29ea:0102", merged)
    assert is_protected
    assert "keyboard" in reason

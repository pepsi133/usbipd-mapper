from pathlib import Path

import pytest

from usbipd_mapper import errors
from usbipd_mapper.common import config, device, identity

_NO_SUCH_FILE = Path("/no/such/usbipd-mapper-config-file.toml")

# closure D9: a [[rule]] must name a configured [[vm]], so every rule fixture
# below that says vm = "lab-vm-01" carries this entry in front of it.
_VM = '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nhost_ip = "192.0.2.10"\n\n'


def _dev(busid="3-3", vid="10c4", pid="ea60", serial="0001"):
    return device.Device(
        id=identity.canonical_id(vid, pid, serial, busid),
        instance_id=rf"USB\VID_{vid.upper()}&PID_{pid.upper()}\{serial}",
        busid=busid,
        vid=vid,
        pid=pid,
        serial=serial,
        description="CP2102 USB to UART Bridge Controller",
        client_ip=None,
        persisted_guid=None,
        state="NotShared",
        is_serial=identity.is_serial(serial),
    )


# ── find_device_name: non-negotiable 1's two allowed match shapes ───────────


def test_find_device_name_matches_on_serial():
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "uart-bench-3v3", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}}]
    assert config.find_device_name(doc, _dev()) == "uart-bench-3v3"
    assert config.find_device_name(doc, _dev(serial="0002")) is None


def test_find_device_name_bare_vid_pid_matches_every_unit_of_the_model():
    """Documented limitation: with no serial to discriminate, a bare
    vid_pid match fires for every device of that model."""
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "some-cp2102", "match": {"vid_pid": "10c4:ea60"}}]
    assert config.find_device_name(doc, _dev(serial="0001")) == "some-cp2102"
    assert config.find_device_name(doc, _dev(serial="0002")) == "some-cp2102"


def test_find_device_name_skips_an_entry_using_a_rejected_match_key():
    """A legacy entry keyed on location/busid doesn't crash the lookup —
    it just never matches (PHASE.md 0.8: list must keep working against a
    config phase 0.5 hasn't rewritten yet)."""
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "legacy", "match": {"vid_pid": "10c4:ea60", "busid": "3-3"}}]
    assert config.find_device_name(doc, _dev()) is None


def test_find_device_name_missing_file_is_empty():
    doc = config.load(_NO_SUCH_FILE)
    assert config.find_device_name(doc, _dev()) is None


# ── strict rejection (non-negotiable 6 / PHASE.md 0.6) ──────────────────────


def test_validate_rejects_a_mode_this_build_never_implemented(tmp_path):
    """PHASE 5 task 4 re-opened `mode`/`ttl`, but only for the two modes this
    build can act on (`permanent`, `ttl`) -- the archive's `until_reboot`/
    `once` existed only to tell a daemon whether to re-attach a lease on its
    own, and there is no daemon here."""
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "until_reboot"\n'
    )
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "mode"
    assert "until_reboot" in violation.message


def test_validate_accepts_permanent_mode(tmp_path):
    """PHASE 5 task 4: `mode`/`ttl` are re-opened -- `permanent` (no `ttl`
    needed) is one of the two modes this build implements."""
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "permanent"\n'
    )
    doc = config.load(path)
    assert config.validate(doc) == []


def test_validate_accepts_ttl_mode_with_a_valid_ttl(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "ttl"\nttl = "2h"\n'
    )
    doc = config.load(path)
    assert config.validate(doc) == []


def test_validate_rejects_ttl_mode_with_no_ttl(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "ttl"\n'
    )
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "ttl"


def test_validate_rejects_ttl_mode_with_a_malformed_ttl(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "ttl"\nttl = "10"\n'
    )
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "ttl"


def test_validate_rejects_location_match_key(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[[device]]\nname = "d1"\nmatch = {vid_pid = "10c4:ea60", location = "PCIROOT(0)"}\n')
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "location"


def test_validate_rejects_busid_match_key(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(_VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", busid = "3-3"}\nvm = "lab-vm-01"\n')
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "busid"


def test_validate_rejects_any_port_table(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[[port]]\nname = "bench-left"\nbusid = "3-3"\n')
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.table == "port"


def test_validate_returns_every_violation_in_one_pass(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[port]]\nname = "bench-left"\nbusid = "3-3"\n\n'
        '[[device]]\nname = "d1"\nmatch = {vid_pid = "10c4:ea60", location = "PCIROOT(0)"}\n\n'
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "until_reboot"\n'
    )
    doc = config.load(path)
    keys = {v.key for v in config.validate(doc)}
    assert keys == {"port", "location", "mode"}


def test_compliant_config_has_no_violations(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[device]]\nname = "d1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n\n'
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\n'
    )
    doc = config.load(path)
    assert config.validate(doc) == []


def test_realistic_config_with_vm_device_and_rule_validates_clean(tmp_path):
    """PHASE.md task 0: a clean, minimal, placeholder-only config naming a
    guest must validate -- this is the config suite's baseline case. Before
    task 0, [[vm]] was rejected as an unrecognised top-level table, so no
    valid config could name a guest at all."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.10"\nssh_key = "/home/user/.ssh/id_ed25519"\n'
        'host_ip = "192.0.2.1"\n\n'
        '[[device]]\nname = "d1"\nmatch = {vid_pid = "0403:6001", serial = "AAA"}\n\n'
        '[[rule]]\nname = "r1"\nmatch = {vid_pid = "0403:6001", serial = "AAA"}\nvm = "lab-vm-01"\n'
    )
    doc = config.load(path)
    assert config.validate(doc) == []
    config.assert_valid(doc, path)  # must not raise


def test_validate_rejects_unknown_vm_key(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.10"\nssh_key = "/k"\nhost_ip = "192.0.2.1"\n'
        'nikcname = "typo"\n'
    )
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.table == "vm"
    assert violation.key == "nikcname"


def test_validate_rejects_typoed_match_key(tmp_path):
    """A whitelist, not a denylist of the two keys anyone thought of -- an
    unrecognised match key must be rejected, not silently ignored (an
    ignored `serail` would widen a serial-scoped match to the bare
    model)."""
    path = tmp_path / "config.toml"
    path.write_text('[[rule]]\nname = "r1"\nmatch = {vid_pid = "0403:6001", serail = "SERIALAAA"}\n')
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "serail"


def test_validate_rejects_unknown_top_level_table(tmp_path):
    """A typoed [[divice]] must not be silently inert."""
    path = tmp_path / "config.toml"
    path.write_text('[[divice]]\nname = "d1"\nmatch = {vid_pid = "10c4:ea60"}\n')
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.table == "divice"


def test_validate_rejects_unknown_key_in_known_table(tmp_path):
    """An unknown key inside a known table ([[device]]/[[rule]]) is rejected,
    not silently inert."""
    path = tmp_path / "config.toml"
    path.write_text('[[device]]\nname = "d1"\nmatch = {vid_pid = "10c4:ea60"}\nnikcname = "typo"\n')
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "nikcname"



def test_validate_rejects_ttl(tmp_path):
    """PHASE.md 0.5 task 1: `ttl = "30m"` validated at exit 0 while `mode =
    "ttl"` was rejected -- leases are phase 5, so nothing acts on either."""
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nttl = "30m"\n'
    )
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert violation.key == "ttl"
    assert "30m" in violation.message


def test_validate_rejects_empty_port_table(tmp_path):
    """PHASE.md 0.5 task 1: `if doc.get("port")` is falsy for an empty
    [[port]] table, so an empty one slipped through -- presence must be
    enough to reject, not truthiness."""
    doc = config.load(_NO_SUCH_FILE)
    doc["port"] = []
    (violation,) = config.validate(doc)
    assert violation.table == "port"


def test_unsupported_mode_rejection_names_the_supported_values(tmp_path):
    """Non-negotiable 6: no error message may recommend a value that is not
    yet implemented -- the message must name the two modes this build can
    actually act on, not one this build still rejects."""
    path = tmp_path / "config.toml"
    path.write_text(
        _VM + '[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n'
        'vm = "lab-vm-01"\nmode = "once"\n'
    )
    doc = config.load(path)
    (violation,) = config.validate(doc)
    assert "'permanent', 'ttl'" in violation.message
    assert "once" in violation.message


def test_assert_valid_raises_config_error_naming_key_file_and_remedy(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[[port]]\nname = "bench-left"\nbusid = "3-3"\n')
    doc = config.load(path)
    with pytest.raises(errors.ConfigError) as excinfo:
        config.assert_valid(doc, path)
    assert str(path) in excinfo.value.message
    assert excinfo.value.exit_code == 9
    assert excinfo.value.detail["file"] == str(path)
    assert len(excinfo.value.detail["violations"]) == 1


def test_load_strict_raises_on_a_bad_scratch_config(tmp_path):
    """PHASE.md acceptance 4: exercised against a scratch --config-dir, not
    the live host config — see docs/IMPLEMENTATION-NOTES.md for why `list`/
    `doctor` themselves tolerate a bad config rather than raising this."""
    path = tmp_path / "config.toml"
    path.write_text('[[rule]]\nname = "r1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\nmode = "until_reboot"\n')
    with pytest.raises(errors.ConfigError):
        config.load_strict(path)


def test_load_strict_passes_a_compliant_scratch_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[[device]]\nname = "d1"\nmatch = {vid_pid = "10c4:ea60", serial = "0001"}\n')
    doc = config.load_strict(path)
    assert config.find_device_name(doc, _dev()) == "d1"


# ── [[protect]] schema (PHASE.md task 3) ─────────────────────────────────────


def test_protect_table_with_only_allowed_keys_validates_clean():
    doc = config.load(_NO_SUCH_FILE)
    doc["protect"] = [{"vid_pid": "aaaa:bbbb", "reason": "test fixture", "protected": True}]
    assert config.validate(doc) == []


def test_protect_table_rejects_unknown_key():
    doc = config.load(_NO_SUCH_FILE)
    doc["protect"] = [{"vid_pid": "aaaa:bbbb", "nikcname": "typo"}]
    (violation,) = config.validate(doc)
    assert violation.table == "protect"
    assert violation.key == "nikcname"


# ── model-wide detection (PHASE.md task 4) ───────────────────────────────────


def test_is_model_wide_true_without_a_serial_key():
    assert config.is_model_wide({"match": {"vid_pid": "10c4:ea60"}})


def test_is_model_wide_false_with_a_serial_key():
    assert not config.is_model_wide({"match": {"vid_pid": "10c4:ea60", "serial": "0001"}})


# ── find_rule_entry mirrors find_device_entry ────────────────────────────────


def test_find_rule_entry_matches_first_in_file_order():
    doc = config.load(_NO_SUCH_FILE)
    doc["rule"] = [
        {"name": "r1", "match": {"vid_pid": "10c4:ea60"}},
        {"name": "r2", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}},
    ]
    entry = config.find_rule_entry(doc, _dev())
    assert entry["name"] == "r1"


def test_find_rule_entry_none_when_nothing_matches():
    doc = config.load(_NO_SUCH_FILE)
    assert config.find_rule_entry(doc, _dev()) is None


# ── all_names / set_device_name / clear_device_name (PHASE.md task 5) ───────


def test_all_names_collects_device_names_only():
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "d1", "match": {"vid_pid": "10c4:ea60"}}]
    assert config.all_names(doc) == {"d1"}


def test_set_device_name_adds_a_new_entry():
    doc = config.load(_NO_SUCH_FILE)
    config.set_device_name(doc, _dev(), {"vid_pid": "10c4:ea60", "serial": "0001"}, "bench-3v3")
    assert config.find_device_name(doc, _dev()) == "bench-3v3"


def test_set_device_name_overwrites_an_existing_entry_in_place():
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "old-name", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}}]
    config.set_device_name(doc, _dev(), {"vid_pid": "10c4:ea60", "serial": "0001"}, "new-name")
    assert len(doc["device"]) == 1
    assert config.find_device_name(doc, _dev()) == "new-name"


def test_clear_device_name_removes_the_entry_and_reports_it_existed():
    doc = config.load(_NO_SUCH_FILE)
    doc["device"] = [{"name": "d1", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}}]
    assert config.clear_device_name(doc, _dev()) is True
    assert config.find_device_name(doc, _dev()) is None


def test_clear_device_name_is_false_when_nothing_to_clear():
    doc = config.load(_NO_SUCH_FILE)
    assert config.clear_device_name(doc, _dev()) is False


def test_save_preserves_comments_and_formatting(tmp_path):
    """PHASE.md acceptance 5: writing to a scratch config that has comments
    and alignment must leave both intact."""
    path = tmp_path / "config.toml"
    path.write_text(
        "# a hand-edited config, please keep this comment\n\n"
        '[[vm]]\nname    = "lab-vm-01"   # aligned on purpose\nssh     = "user@192.0.2.10"\n'
        'ssh_key = "/home/user/.ssh/id_ed25519"\nhost_ip = "192.0.2.1"\n'
    )
    doc = config.load_strict(path)
    config.set_device_name(doc, _dev(), {"vid_pid": "10c4:ea60", "serial": "0001"}, "bench-3v3")
    config.save(path, doc)

    text = path.read_text()
    assert "# a hand-edited config, please keep this comment" in text
    assert "# aligned on purpose" in text
    assert 'ssh_key = "/home/user/.ssh/id_ed25519"' in text
    assert 'name = "bench-3v3"' in text

    reloaded = config.load_strict(path)
    assert config.find_device_name(reloaded, _dev()) == "bench-3v3"


# ── closure D2: a match with no vid_pid matches nothing ────────────────────


def test_validate_rejects_a_match_with_no_vid_pid(tmp_path):
    """closure D2: `_match_matches` compares vid_pid first, so a match table
    that carries only a serial -- or nothing at all -- can never fire. It
    used to validate clean and silently match nothing."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[[device]]\nname = "serial-only"\nmatch = { serial = "0001" }\n\n'
        '[[rule]]\nname = "empty-match"\nmatch = { }\nvm = "lab-vm-01"\n\n'
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nhost_ip = "192.0.2.10"\n'
    )
    rejections = config.validate(config.load(path))
    by_where = {(r.table, r.key): r.message for r in rejections}
    assert ("device", "vid_pid") in by_where
    assert "'serial-only'" in by_where[("device", "vid_pid")]
    assert "matches nothing" in by_where[("device", "vid_pid")]
    assert ("rule", "vid_pid") in by_where
    assert "'empty-match'" in by_where[("rule", "vid_pid")]


# ── closure D9: a rule's vm must name a [[vm]] entry ───────────────────────


def test_validate_rejects_a_rule_whose_vm_names_no_vm_entry(tmp_path):
    """closure D9: `attach` resolves the rule's vm through `find_vm`, which
    fails at attach time. Catch it at load, naming the rule and the vm."""
    path = tmp_path / "config.toml"
    path.write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nhost_ip = "192.0.2.10"\n\n'
        '[[rule]]\nname = "typo-vm"\nmatch = { vid_pid = "10c4:ea60" }\nvm = "lab-vm-1"\n'
    )
    rejections = config.validate(config.load(path))
    (rejection,) = [r for r in rejections if r.table == "rule" and r.key == "vm"]
    assert "'typo-vm'" in rejection.message
    assert "'lab-vm-1'" in rejection.message
    assert "lab-vm-01" in rejection.message


def test_validate_accepts_a_rule_whose_vm_exists(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[[vm]]\nname = "lab-vm-01"\nssh = "user@192.0.2.11"\nhost_ip = "192.0.2.10"\n\n'
        '[[rule]]\nname = "ok"\nmatch = { vid_pid = "10c4:ea60" }\nvm = "lab-vm-01"\n'
    )
    assert [r for r in config.validate(config.load(path)) if r.key == "vm"] == []

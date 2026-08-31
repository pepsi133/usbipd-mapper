"""``guest.cache`` — read-only ``cache.json``, ``host_ip`` resolution
precedence, and the adapter onto ``common.selector``'s expected shape
(PHASE.md task 3).

Adapted from the predecessor: this build has no ``[[port]]`` table at all
(BUILD.md scope — physical-socket naming dropped), so ``Cache`` and
``to_config_doc`` here carry only ``devices``, and a device's durable match
is always ``vid_pid``[/``serial``] — never a busid fallback (non-negotiable
1: an address is never persisted as identity, not even in a host-pushed
cache the guest treats as read-only).
"""

import json

import pytest

from usbipd_mapper import context, errors
from usbipd_mapper.guest import cache


def _info(tmp_path):
    return context.RuntimeInfo(context=context.Context.GUEST, config_dir=tmp_path)


def test_load_missing_file_is_none(tmp_path):
    assert cache.load(tmp_path / "cache.json") is None


def test_load_parses_cache(tmp_path):
    payload = {
        "generated": "2026-08-29T02:10:00Z",
        "host_ip": "192.0.2.10",
        "devices": [{"name": "uart-bench-3v3", "vid_pid": "10c4:ea60", "serial": "0001"}],
    }
    path = tmp_path / "cache.json"
    path.write_text(json.dumps(payload))
    loaded = cache.load(path)
    assert loaded.host_ip == "192.0.2.10"
    assert loaded.devices == payload["devices"]


def test_to_config_doc_none_cache_is_empty():
    assert cache.to_config_doc(None) == {}


def test_to_config_doc_shapes_device_match():
    c = cache.Cache(
        generated=None,
        host_ip=None,
        devices=[{"name": "uart-bench-3v3", "vid_pid": "10c4:ea60", "serial": "0001"}],
    )
    doc = cache.to_config_doc(c)
    assert doc["device"] == [{"name": "uart-bench-3v3", "match": {"vid_pid": "10c4:ea60", "serial": "0001"}}]


def test_to_config_doc_omits_serial_key_when_none():
    """No busid fallback here, unlike the predecessor -- a device with no
    discriminating serial gets a bare vid_pid match (covers every device of
    that model), never an address (non-negotiable 1)."""
    c = cache.Cache(
        generated=None,
        host_ip=None,
        devices=[{"name": "some-hub-device", "vid_pid": "0b95:1790", "serial": None}],
    )
    doc = cache.to_config_doc(c)
    assert doc["device"][0]["match"] == {"vid_pid": "0b95:1790"}


def test_resolve_host_ip_prefers_cache_over_config(tmp_path):
    (tmp_path / "cache.json").write_text(json.dumps({"host_ip": "192.0.2.10", "devices": []}))
    (tmp_path / "config.toml").write_text('host_ip = "192.0.2.20"\n')
    assert cache.resolve_host_ip(_info(tmp_path)) == "192.0.2.10"


def test_resolve_host_ip_falls_back_to_local_config_toml_pre_sync(tmp_path):
    """The guest must be usable before its first sync -- no cache.json yet,
    only a hand-set config.toml."""
    (tmp_path / "config.toml").write_text('host_ip = "192.0.2.10"\n')
    assert cache.resolve_host_ip(_info(tmp_path)) == "192.0.2.10"


def test_resolve_host_ip_raises_clear_error_when_neither_exists(tmp_path):
    with pytest.raises(errors.UsageError):
        cache.resolve_host_ip(_info(tmp_path))

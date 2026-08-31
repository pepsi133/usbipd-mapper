"""``guest.attached`` — load/save round trip, and :func:`reconcile`'s
self-healing (PHASE.md task 3).

Not a port: the predecessor's module of this name is explicitly never-port
in PHASE.md ("known-broken monotonic accumulator (five entries recorded
against zero kernel imports)") — it wrote an entry on attach and only ever
removed one through a successful detach *via this tool*, so anything that
dropped the kernel's vhci import out of band (a guest reboot) left the entry
forever. :func:`reconcile` is the fix under test here: a fake presence
callable stands in for ``guest.sysfs.device_present`` so this policy is
tested without a real ``/sys`` tree.
"""

from usbipd_mapper.guest import attached


def _entry(dev_id="10c4:ea60/0001", busid="3-3", port="00", vid="10c4"):
    return attached.AttachedEntry(
        id=dev_id, busid=busid, vid=vid, pid="ea60", serial="0001", port=port, attached_at="2026-08-31T00:00:00Z"
    )


def test_load_missing_file_is_empty(tmp_path):
    assert attached.load(tmp_path / "attached.json") == {}


def test_save_then_load_round_trips(tmp_path):
    path = tmp_path / "attached.json"
    entries = {"10c4:ea60/0001": _entry()}
    attached.save(path, entries)
    loaded = attached.load(path)
    assert loaded == entries


def test_save_is_atomic_no_tmp_file_left_behind(tmp_path):
    path = tmp_path / "attached.json"
    attached.save(path, {"10c4:ea60/0001": _entry()})
    leftovers = [p for p in path.parent.iterdir() if p.name != path.name]
    assert leftovers == []


def test_reconcile_keeps_entries_the_kernel_still_has():
    entries = {"a": _entry(dev_id="a", busid="3-3")}
    kept, stale = attached.reconcile(entries, present=lambda vid, pid, serial: True)
    assert kept == entries
    assert stale == []


def test_reconcile_drops_entries_the_kernel_no_longer_has():
    """The self-healing fix for the never-port module's bug: an entry with
    no matching kernel device at all is stale, not "still attached forever"."""
    gone = _entry(dev_id="a", busid="3-3")
    entries = {"a": gone}
    kept, stale = attached.reconcile(entries, present=lambda vid, pid, serial: False)
    assert kept == {}
    assert stale == [gone]


def test_reconcile_is_per_entry_not_all_or_nothing():
    present_entry = _entry(dev_id="a", busid="3-3", vid="10c4")
    gone_entry = _entry(dev_id="b", busid="10-1", vid="1915")
    entries = {"a": present_entry, "b": gone_entry}

    def present(vid, pid, serial):
        return vid == "10c4"  # only "a"'s vid matches in this fake

    kept, stale = attached.reconcile(entries, present)
    assert kept == {"a": present_entry}
    assert stale == [gone_entry]

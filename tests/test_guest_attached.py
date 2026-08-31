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
    kept, stale, adopted = attached.reconcile(entries, present=lambda vid, pid, serial: True)
    assert kept == entries
    assert stale == []
    assert adopted == []


def test_reconcile_drops_entries_the_kernel_no_longer_has():
    """The self-healing fix for the never-port module's bug: an entry with
    no matching kernel device at all is stale, not "still attached forever"."""
    gone = _entry(dev_id="a", busid="3-3")
    entries = {"a": gone}
    kept, stale, adopted = attached.reconcile(entries, present=lambda vid, pid, serial: False)
    assert kept == {}
    assert stale == [gone]
    assert adopted == []


def test_reconcile_is_per_entry_not_all_or_nothing():
    present_entry = _entry(dev_id="a", busid="3-3", vid="10c4")
    gone_entry = _entry(dev_id="b", busid="10-1", vid="1915")
    entries = {"a": present_entry, "b": gone_entry}

    def present(vid, pid, serial):
        return vid == "10c4"  # only "a"'s vid matches in this fake

    kept, stale, adopted = attached.reconcile(entries, present)
    assert kept == {"a": present_entry}
    assert stale == [gone_entry]
    assert adopted == []


def test_reconcile_without_imported_never_adopts():
    """`imported=None` (the default) keeps old callers' behavior unchanged
    -- no adoption attempted, `adopted` always empty."""
    entries = {"a": _entry(dev_id="a")}
    kept, stale, adopted = attached.reconcile(entries, present=lambda vid, pid, serial: True)
    assert adopted == []


def test_reconcile_adopts_an_import_on_an_unclaimed_port():
    """PHASE.md task 2: something other than this tool's `guest attach`
    (i.e. the host) attached a device -- it must be adopted so `status`/
    `detach` can see it, with the host's busid recorded as unknown (None)
    since the guest has no way to learn it for an import it didn't create."""
    kept, stale, adopted = attached.reconcile(
        {},
        present=lambda vid, pid, serial: True,
        imported=lambda: {"07": ("10c4", "ea60", "0001")},
    )
    assert stale == []
    assert len(adopted) == 1
    entry = adopted[0]
    assert entry.id == "10c4:ea60/0001"
    assert entry.busid is None
    assert entry.port == "07"
    assert entry.vid == "10c4" and entry.pid == "ea60" and entry.serial == "0001"
    assert kept == {"10c4:ea60/0001": entry}


def test_reconcile_does_not_adopt_a_port_a_kept_entry_already_claims():
    tracked = _entry(dev_id="10c4:ea60/0001", port="07")
    kept, stale, adopted = attached.reconcile(
        {"10c4:ea60/0001": tracked},
        present=lambda vid, pid, serial: True,
        imported=lambda: {"07": ("10c4", "ea60", "0001")},
    )
    assert adopted == []
    assert kept == {"10c4:ea60/0001": tracked}


def test_reconcile_adopts_a_no_serial_device_keyed_by_port_not_a_persisted_busid():
    """A device with no discriminating serial still needs a usable dict key
    -- the local port stands in (session-local only, never written to
    config.toml as a durable match, so this doesn't reopen non-negotiable
    1)."""
    kept, stale, adopted = attached.reconcile(
        {},
        present=lambda vid, pid, serial: True,
        imported=lambda: {"02": ("0403", "6001", None)},
    )
    assert len(adopted) == 1
    assert adopted[0].id == "0403:6001@02"
    assert adopted[0].serial is None

"""Repo-hygiene guards (BUILD.md "Repo hygiene", PHASE.md P2-1, PHASE 4 task 1,
PHASE 5 task 1, PHASE 6.1 task 2).

This repo is public-destined and reads a predecessor archive that is not:
``docs/plan/`` and ``docs/evidence/`` there are dense with real serials,
hostnames and identifiers from that private plan, and cite it as
``PLAN D<n>``/``PLAN §<n>``/``phase-<n>[.<n>][-name].md``. Porting code from
that archive has repeatedly carried those citations across, including into
user-facing refusal messages (P2-1) -- so this test pins the absence of the
pattern over every tracked file, not just the ones a phase happened to touch.

Phase 4 task 1: a real guest username/address (``host/vm.py``) and a real
device serial (a test fixture) both reached committed history last phase,
neither caught by the citation check above, because it only pins one known
bad string. **A denylist of known-bad strings only ever catches what someone
remembered to list** -- the same mistake ``config.py``'s old
``_ALLOWED_MATCH_KEYS`` made sitting unused beside a two-entry denylist. The
tests below invert it: assert what is *allowed* (an RFC 5737 IPv4 literal, a
documented ``user@host`` placeholder), so an identifier nobody thought to
list still fails for not matching the whitelist, rather than passing for not
matching a list of things already seen.

**What these checks do not, and structurally cannot, catch:**

- A real hostname or device label that merely *looks* like a placeholder
  (lowercase, hyphenated, e.g. the real guest's own name) is indistinguishable
  from a fabricated one like ``lab-vm-01`` by shape alone -- same hole as a
  serial with no reliable shape. It is caught here only when it appears
  paired with a non-placeholder IP or username, which every real leak in this
  repo's history so far has been.
- Only the host half of a ``user@host`` string and bare IPv4 literals are
  checked. A bare hostname with no ``user@`` prefix and no IP nearby (e.g. a
  ``[[vm]] name = "..."`` label alone) is not scanned -- ``name`` is also a
  free-text label on ``[[device]]``/``[[rule]]`` entries and on
  ``pyproject.toml``'s ``authors``, so a blanket scan over every ``name =
  "..."`` string would flag legitimate, non-hostname values (a device's
  chosen label, the package author's real name) as false positives. Real
  leak risk here rides on ``ssh``/``host_ip``, both covered below.
- A serial number has no reliable shape at all (docs/MEASURED.md "Identity"
  -- some are plain digits, some alphanumeric) and is not checked here by
  design; nothing structural distinguishes a real one from a placeholder.

PHASE 5 task 1 closes the serial gap above -- not with more shape rules, but
by dropping shape entirely for a source that is authoritative instead:
``LOCAL.md``, gitignored, current by construction (the user edits it directly
when a device changes), and already the enumeration of every real serial,
hostname and username this project's hardware work ever touches. The four
prior leaks were all real serials with no distinguishing shape reaching a
*tracked* file; ``LOCAL.md`` names every one of them in one place, so this
denylist maintains itself as the user's hardware changes instead of growing
one entry at a time inside this test.

Parsed narrowly, not "every backtick-quoted token in the file": several
``LOCAL.md`` cells are generic paths and binary names (`usbipd.exe`,
``%APPDATA%\\...\\config.toml``) that legitimately also appear, unmodified, in
this repo's own tracked docs and source -- denylisting those would fail the
guard on a clean checkout. Only the "Hosts" table's hostname/username cells
and the "Safe test devices" table's serial column are pulled.

The Silicon Labs CP2102 factory-default serial (``LOCAL.md``'s own "factory
default" note on that row) is deliberately excluded: docs/MEASURED.md already
documents that exact value, publicly, as a known manufacturer default that
identifies no specific unit -- the opposite of the four real leaks this guard
exists to catch, which each named one physical device. Excluded by reading
the "factory default" annotation off the row, not by hardcoding the value
itself, so a second colliding-by-default device added later is excluded the
same way without editing this file.

Known false-positive risk, inherent to literal denylisting: a value that
happens to double as public information (e.g. a guest login name that is
also a well-known Linux distribution) would flag a legitimate mention of that
public fact as if it were the private one. Not observed in this repo today
(checked at the time this guard was written); if it ever fires on one,
that's the tradeoff, not a bug -- rename the false positive's cause in
prose, don't weaken the guard.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
from pathlib import Path

import pytest

_FORBIDDEN_RE = re.compile(r"PLAN D\d|PLAN §|phase-\d")

_REPO_ROOT = Path(__file__).resolve().parent.parent

# RFC 5737 documentation ranges -- the only IPv4 space allowed in a tracked
# file (BUILD.md "Repo hygiene": "Placeholders must look like placeholders:
# ... 192.0.2.10 (RFC 5737 documentation range)").
_RFC5737_NETWORKS = [
    ipaddress.ip_network("192.0.2.0/24"),  # TEST-NET-1
    ipaddress.ip_network("198.51.100.0/24"),  # TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),  # TEST-NET-3
]
# Obvious non-addresses this build's own source actually uses -- not a
# growing denylist of real values seen in the wild, just the handful of
# syntactically-IPv4-shaped strings that are never anyone's real address.
_IPV4_EXEMPT_LITERALS = {"0.0.0.0"}

_IPV4_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d{1,3}){3})(?!\d)")

# `user@host` -- deliberately not `\S+@\S+`: a canonical id like
# `10c4:ea60@3-3` (common/identity.py's busid-keyed fallback form) also
# contains an `@`, and a bare-digit local part like the `0000@nowhere` id
# shape used in test fixtures is not a username. Requiring the local part to
# start with a letter, and rejecting a match immediately preceded by `:`,
# excludes both without a denylist of the id shapes themselves.
_USER_HOST_RE = re.compile(r"(?<![:\w])([A-Za-z_][\w.+-]*)@([A-Za-z0-9][\w.-]*)")
# The only local-part placeholder this build's own examples use. A real
# username (the guest login in LOCAL.md, never this) fails this whitelist by
# construction.
_ALLOWED_USER_PLACEHOLDERS = {"user"}
# Not a `user@host` example at all: docs/MEASURED.md describes
# `common/identity.py`'s canonical-id *shape* in prose as "`vid_pid@busid`"
# -- the literal field names, not example data -- which the regex below
# can't tell apart from a real address by shape alone. Exempted by the exact
# pair, not the citation-check pattern's denylist-of-strings-seen shape: this
# is a fixed, load-bearing piece of the module's own vocabulary, not a
# leaked value someone forgot to list.
_NON_ADDRESS_USER_HOST_PAIRS = {("vid_pid", "busid")}
# Lowercase, digits, hyphens only -- what `lab-vm-01` looks like. A real
# hostname sharing this shape is the documented hole above; one that
# doesn't (mixed case, underscores, a bare product/machine name) is caught.
_HOSTNAME_PLACEHOLDER_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


def _tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(_REPO_ROOT), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [_REPO_ROOT / line for line in out.splitlines() if line]


def _iter_lines():
    for path in _tracked_files():
        if path == Path(__file__).resolve():
            continue  # this file names the patterns it guards against
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            yield path, lineno, line


def test_no_private_predecessor_document_citations():
    hits: list[str] = []
    for path, lineno, line in _iter_lines():
        if _FORBIDDEN_RE.search(line):
            hits.append(f"{path.relative_to(_REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not hits, "private predecessor document citation(s) found:\n" + "\n".join(hits)


def _classify_ipv4(candidate: str) -> str:
    """``"rfc5737"`` / ``"other_ip"`` / ``"not_ip"`` for ``candidate``.

    An octet over 255 (or any other shape a dotted-quad regex can match but
    ``ipaddress`` rejects) is ``"not_ip"`` -- it was never a real address to
    begin with, so it is out of scope for this check rather than a violation
    of it (BUILD.md task 1: "or be an obvious non-address ... a version
    string" -- a 4-dotted-number string that isn't a valid IPv4 at all is
    exactly that case, structurally, with no denylist of specific strings
    needed).
    """
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return "not_ip"
    if ip.is_loopback:  # 127.0.0.0/8 names no host, so it is as safe as a documentation address
        return "rfc5737"
    return "rfc5737" if any(ip in net for net in _RFC5737_NETWORKS) else "other_ip"


def test_ipv4_literals_are_in_documentation_ranges():
    hits: list[str] = []
    for path, lineno, line in _iter_lines():
        for match in _IPV4_RE.finditer(line):
            raw = match.group(1)
            if raw in _IPV4_EXEMPT_LITERALS:
                continue
            if _classify_ipv4(raw) == "other_ip":
                hits.append(
                    f"{path.relative_to(_REPO_ROOT)}:{lineno}: IPv4 literal {raw!r} is not in an RFC 5737 "
                    f"documentation range (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24): {line.strip()}"
                )
    assert not hits, "non-placeholder IPv4 literal(s) found:\n" + "\n".join(hits)


def test_user_at_host_strings_use_documented_placeholders():
    hits: list[str] = []
    for path, lineno, line in _iter_lines():
        for match in _USER_HOST_RE.finditer(line):
            user, host = match.group(1), match.group(2)
            if (user, host) in _NON_ADDRESS_USER_HOST_PAIRS:
                continue
            if user not in _ALLOWED_USER_PLACEHOLDERS:
                hits.append(
                    f"{path.relative_to(_REPO_ROOT)}:{lineno}: user@host local part {user!r} is not a "
                    f"documented placeholder (only {sorted(_ALLOWED_USER_PLACEHOLDERS)}): {line.strip()}"
                )
                continue
            kind = _classify_ipv4(host)
            if kind == "other_ip":
                hits.append(
                    f"{path.relative_to(_REPO_ROOT)}:{lineno}: user@host {user}@{host} uses an IPv4 "
                    f"address outside the RFC 5737 documentation ranges: {line.strip()}"
                )
            elif kind == "not_ip" and not _HOSTNAME_PLACEHOLDER_RE.match(host):
                hits.append(
                    f"{path.relative_to(_REPO_ROOT)}:{lineno}: user@host hostname {host!r} doesn't look "
                    f"like a placeholder (lowercase letters, digits, hyphens, e.g. 'lab-vm-01'): {line.strip()}"
                )
    assert not hits, "non-placeholder user@host string(s) found:\n" + "\n".join(hits)


_LOCAL_MD = _REPO_ROOT / "LOCAL.md"


def _table_rows(block: str, ncols: int) -> list[list[str]]:
    """Pipe-table data rows in ``block`` with exactly ``ncols`` cells.

    Drops the blank/dashed markdown separator row and any row whose cell
    count doesn't match -- this is a two-table file, not a general markdown
    parser, and being strict about shape here is what keeps a header like
    ``| Device | Serial | Notes |`` out of the identifier list below (it's
    filtered separately, by name, since it has no dash row to key off).
    """
    rows = []
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != ncols:
            continue
        if all(re.fullmatch(r"-*", c) for c in cells):
            continue
        if not any(cells):
            continue
        rows.append(cells)
    return rows


def _local_md_identifiers(text: str) -> list[tuple[str, str]]:
    """``[(value, source), ...]`` for every hostname/username/serial
    ``LOCAL.md``'s "Hosts" and "Safe test devices" tables enumerate.

    See the module docstring for why this is narrower than "every
    backtick-quoted token in the file".
    """
    identifiers: list[tuple[str, str]] = []

    hosts_match = re.search(r"## Hosts\n(.*?)(?:\n##|\Z)", text, re.S)
    if hosts_match:
        for label, value in _table_rows(hosts_match.group(1), ncols=2):
            value = value.strip("`")
            if label == "Windows host":
                identifiers.append((value, "LOCAL.md Hosts: Windows host"))
            elif label == "Guest":
                for token in value.split(","):
                    token = token.strip().strip("`")
                    if not token:
                        continue
                    if "@" in token:
                        user, host = token.split("@", 1)
                        identifiers.append((user, "LOCAL.md Hosts: Guest username"))
                        identifiers.append((host, "LOCAL.md Hosts: Guest address"))
                    else:
                        identifiers.append((token, "LOCAL.md Hosts: Guest hostname"))
            elif label == "Host IP on the guest network":
                identifiers.append((value, "LOCAL.md Hosts: host IP"))

    devices_match = re.search(r"## Safe test devices\n(.*?)(?:\n##|\Z)", text, re.S)
    if devices_match:
        for device, serial, notes in _table_rows(devices_match.group(1), ncols=3):
            if device == "Device":  # header row -- no dash row to filter it by name
                continue
            serial = serial.strip("`")
            if serial and "factory default" not in notes.lower():
                identifiers.append((serial, f"LOCAL.md Safe test devices: {device} serial"))

    return [(value, source) for value, source in identifiers if value]


def test_local_md_identifiers_are_absent_from_tracked_files():
    """PHASE 5 task 1: the fourth identifier leak in a row was a real serial
    ``LOCAL.md`` already enumerated. Denylist it from that source directly
    instead of adding one more remembered string here."""
    if not _LOCAL_MD.exists():
        pytest.skip(
            "LOCAL.md is absent (fresh clone or CI) -- the identifier guard "
            "has no input to check, so it is skipped, not silently passed."
        )

    identifiers = _local_md_identifiers(_LOCAL_MD.read_text())
    assert identifiers, "LOCAL.md exists but the guard extracted zero identifiers from it -- check its table shape hasn't changed"

    hits: list[str] = []
    for path, lineno, line in _iter_lines():
        for value, source in identifiers:
            if value in line:
                hits.append(f"{path.relative_to(_REPO_ROOT)}:{lineno}: contains {source} value {value!r}: {line.strip()}")
    assert not hits, "LOCAL.md-enumerated identifier(s) found in tracked files:\n" + "\n".join(hits)


# ── PHASE 6.1 task 2 / PHASE 6.2 task 1: the same identifiers, scanned in
# commit messages ────────────────────────────────────────────────────────
#
# Four rounds of the guards above all scan tracked *file content* -- none
# reads commit messages. Three commit messages on `main` carried real
# identifiers and would have been published, and two of them were the
# commits that *added* the hygiene guards above, because the messages
# narrate the negative tests and quote the values they planted. A denylist
# check over file content structurally cannot catch that: the value never
# has to appear in a tracked file at all to reach `git log`.
#
# PHASE 6.2 task 1: the first cut of this scan only ever ran plain
# ``git log``, which walks ``HEAD`` alone -- invisible to a side branch, and
# invisible to ``refs/original/refs/heads/main``, the exact ref a history
# rewrite leaves behind full of pre-rewrite messages (this repo has produced
# both: two stray branches carrying leaked identifiers, found and deleted by
# hand, and a `refs/original/` tree that was only caught because someone
# re-scanned with `--all` after the fact). ``git log --all`` walks every
# ref. Paired with ``--source``, ``%S`` names which ref the traversal
# reached each commit through, so a hit reads "reachable via
# refs/original/refs/heads/main" rather than a bare hash with no clue
# whether the remedy is "clean up refs/original" or "rewrite a commit on
# main". Annotated-tag message text lives outside ``%B`` on the tagged
# commit entirely, so it needs its own pass over ``git for-each-ref``.

_RECORD_SEP = "\x1e"  # ASCII record separator -- not going to appear in a commit message
_FIELD_SEP = "\x1f"  # ASCII unit separator, between fields of one record


def _commit_log_entries(repo_root: Path) -> list[tuple[str, str, str]]:
    """``[(short_hash, source_ref, full_message), ...]`` for every commit
    reachable from *any* ref in ``repo_root`` (``git log --all``), not just
    ``HEAD``. Custom separators, not newlines, because a commit message is
    itself multi-line."""
    out = subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "log",
            "--all",
            "--source",
            f"--format=%h{_FIELD_SEP}%S{_FIELD_SEP}%B{_RECORD_SEP}",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    entries = []
    for record in out.split(_RECORD_SEP):
        record = record.strip("\n")
        if not record:
            continue
        short_hash, _sep, rest = record.partition(_FIELD_SEP)
        source_ref, _sep2, message = rest.partition(_FIELD_SEP)
        entries.append((short_hash, source_ref, message))
    return entries


def _tag_annotation_entries(repo_root: Path) -> list[tuple[str, str]]:
    """``[(tag_ref, annotation_text), ...]``. An annotated tag's message is
    not part of any commit's ``%B`` -- ``git log`` never sees it regardless
    of ``--all`` -- so it is read directly off the tag object instead."""
    out = subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "for-each-ref",
            f"--format=%(refname){_FIELD_SEP}%(contents){_RECORD_SEP}",
            "refs/tags",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    entries = []
    for record in out.split(_RECORD_SEP):
        record = record.strip("\n")
        if not record:
            continue
        ref, _sep, contents = record.partition(_FIELD_SEP)
        entries.append((ref, contents))
    return entries


def _identifier_hits_in_commit_messages(repo_root: Path, identifiers: list[tuple[str, str]]) -> list[str]:
    hits: list[str] = []
    for short_hash, source_ref, message in _commit_log_entries(repo_root):
        for value, source in identifiers:
            if value in message:
                hits.append(
                    f"commit {short_hash} (reachable via {source_ref or '<unknown ref>'}): "
                    f"contains {source} value {value!r}"
                )
    for tag_ref, contents in _tag_annotation_entries(repo_root):
        for value, source in identifiers:
            if value in contents:
                hits.append(f"tag {tag_ref} annotation: contains {source} value {value!r}")
    return hits


def test_commit_messages_do_not_contain_local_md_identifiers():
    """The check `test_local_md_identifiers_are_absent_from_tracked_files`
    runs over every tracked file's content, run instead over every commit
    message in this repository's history via ``git log --format=%B``. Same
    skip behaviour as that test when ``LOCAL.md`` is absent: skip loudly,
    never pass silently with nothing checked."""
    if not _LOCAL_MD.exists():
        pytest.skip(
            "LOCAL.md is absent (fresh clone or CI) -- the commit-message "
            "identifier guard has no input to check, so it is skipped, not "
            "silently passed."
        )

    identifiers = _local_md_identifiers(_LOCAL_MD.read_text())
    assert identifiers, "LOCAL.md exists but the guard extracted zero identifiers from it -- check its table shape hasn't changed"

    hits = _identifier_hits_in_commit_messages(_REPO_ROOT, identifiers)
    assert not hits, (
        "LOCAL.md-enumerated identifier(s) found in commit message(s):\n"
        + "\n".join(hits)
        + "\n\nA commit message cannot be edited without rewriting history -- "
        "fixing this before the first push is far cheaper than after."
    )


def test_commit_message_scan_catches_a_planted_identifier(tmp_path):
    """Cannot plant a bad commit message on `main` to prove this fires --
    that would require rewriting this repo's own history. Proven instead in
    a throwaway repository under pytest's own ``tmp_path`` (an interrupted
    run then leaves nothing behind carrying a real identifier for cleanup to
    miss -- previously this used ``tempfile.mkdtemp`` with a manual
    ``finally: shutil.rmtree``, which is exactly the failure mode ``tmp_path``
    exists to remove).

    PHASE 6.2 task 1: a HEAD-only scan passes a commit planted on a side
    branch or in a tag annotation, which is exactly why it didn't surface
    the gap -- a negative test that only ever plants on ``HEAD`` cannot
    prove a fix for that gap either. So this plants a distinct real
    ``LOCAL.md`` identifier three ways -- on ``HEAD``, on a side branch, and
    in an annotated tag's message -- and requires the scan to catch all
    three, naming the side branch by name for the one it came from.
    ``test_commit_messages_do_not_contain_local_md_identifiers`` above is
    what shows the real repo passes."""
    if not _LOCAL_MD.exists():
        pytest.skip("LOCAL.md is absent -- nothing to plant or check against")

    identifiers = _local_md_identifiers(_LOCAL_MD.read_text())
    assert identifiers, "LOCAL.md exists but the guard extracted zero identifiers from it -- check its table shape hasn't changed"
    assert len(identifiers) >= 3, "need three distinct identifiers to plant one per shape without cross-matching"
    head_value, head_source = identifiers[0]
    branch_value, branch_source = identifiers[1]
    tag_value, tag_source = identifiers[2]

    scratch = tmp_path / "commit-scan-proof"
    scratch.mkdir()
    run = lambda *args: subprocess.run(args, cwd=scratch, capture_output=True, text=True, check=True)  # noqa: E731
    run("git", "init", "-q")
    run("git", "config", "user.email", "test@example.invalid")
    run("git", "config", "user.name", "test")

    (scratch / "f.txt").write_text("hello\n")
    run("git", "add", "f.txt")
    run("git", "commit", "-q", "-m", f"planted on HEAD citing {head_source}: {head_value}")

    run("git", "checkout", "-q", "-b", "sidebranch")
    run("git", "commit", "-q", "--allow-empty", "-m", f"planted on sidebranch citing {branch_source}: {branch_value}")
    run("git", "checkout", "-q", "-")  # back off sidebranch; the ref itself stays

    run("git", "tag", "-a", "badtag", "-m", f"planted in tag annotation citing {tag_source}: {tag_value}")

    hits = _identifier_hits_in_commit_messages(scratch, identifiers)
    assert any(head_value in hit for hit in hits), "HEAD-planted identifier not caught"
    assert any(branch_value in hit for hit in hits), "side-branch-planted identifier not caught"
    assert any(
        branch_value in hit and "sidebranch" in hit for hit in hits
    ), "side-branch hit didn't name the branch it came from"
    assert any(tag_value in hit for hit in hits), "tag-annotation-planted identifier not caught"

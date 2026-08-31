"""Repo-hygiene guards (BUILD.md "Repo hygiene", PHASE.md P2-1).

This repo is public-destined and reads a predecessor archive that is not:
``docs/plan/`` and ``docs/evidence/`` there are dense with real serials,
hostnames and identifiers from that private plan, and cite it as
``PLAN D<n>``/``PLAN §<n>``/``phase-<n>[.<n>][-name].md``. Porting code from
that archive has repeatedly carried those citations across, including into
user-facing refusal messages (P2-1) -- so this test pins the absence of the
pattern over every tracked file, not just the ones a phase happened to touch.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

_FORBIDDEN_RE = re.compile(r"PLAN D\d|PLAN §|phase-\d")

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(_REPO_ROOT), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [_REPO_ROOT / line for line in out.splitlines() if line]


def test_no_private_predecessor_document_citations():
    hits: list[str] = []
    for path in _tracked_files():
        if path == Path(__file__).resolve():
            continue  # this file names the pattern itself
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _FORBIDDEN_RE.search(line):
                hits.append(f"{path.relative_to(_REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not hits, "private predecessor document citation(s) found:\n" + "\n".join(hits)

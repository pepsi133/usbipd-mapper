"""Elevated command runner (PHASE.md "the elevation runner").

``usbipd bind``/``unbind``/``policy add``/``policy remove`` need Administrator
(docs/MEASURED.md "Privilege boundary"). ``Start-Process -Verb RunAs`` with an ``&&``-joined
``-ArgumentList`` **silently no-ops** — hit during the live test: rc 0,
nothing changed — so elevated commands are never chained on one command line.

Working pattern instead, verified live:

1. Write a ``.cmd`` to the Windows temp dir, CRLF line endings, one ``usbipd``
   call per line, each redirected into a log file and followed by
   ``echo <name>_rc=%ERRORLEVEL%``.
2. ``powershell.exe -NoProfile -Command "Start-Process -Verb RunAs -Wait
   -FilePath '<cmd path>'"``.
3. Read the log, parse the ``_rc=`` lines — a missing line is a failure
   (most likely the ``&&`` trap above, or the ``.cmd`` erroring before it
   could write its own log).
4. Delete the ``.cmd`` and the log.

``Start-Process``'s own exit code says only whether UAC was *accepted*, never
whether the commands inside actually succeeded — hence the log. A declined
UAC prompt makes ``Start-Process`` itself fail, which is mapped here to
:class:`errors.UacDeclinedError` (exit 3).

From WSL, the same ``powershell.exe`` invocation works, but every path baked
into the ``.cmd`` (the script itself, the log, ``usbipd.exe``) must be a
Windows path — the elevated ``cmd.exe`` runs entirely on the Windows side and
has no notion of ``/mnt/c/...``.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from .. import context, errors

_RC_RE = re.compile(r"^(\S+)_rc=(-?\d+)$")


@dataclass(frozen=True)
class ElevatedCommand:
    """One ``usbipd`` invocation to run inside the elevated ``.cmd``.

    ``name`` must be unique within a batch — it's both the log line's prefix
    and the key callers use to look up that command's return code.
    """

    name: str
    args: list[str]  # e.g. ["policy", "add", "--effect", "Allow", ...] — no exe, no shell operators


def _quote_cmd(arg: str) -> str:
    """Quote one token for a Windows ``.cmd`` command line.

    Every value passed through here is a busid, a GUID, or a flag — none of
    which contain quotes — so this only needs to add quotes around
    whitespace, not escape embedded ones.
    """
    if not arg or any(c in arg for c in " \t\"&|<>^"):
        return '"' + arg.replace('"', '""') + '"'
    return arg


def _to_windows_path(path: Path, ctx: context.Context) -> str:
    """``path`` as the elevated (Windows-side) ``cmd.exe`` needs to see it."""
    if ctx is context.Context.WINDOWS:
        return str(path)
    result = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def _windows_temp_dir(ctx: context.Context) -> tuple[Path, str]:
    """``(writable_path, windows_style_dir)`` for the Windows temp directory.

    Windows-native: ``%TEMP%`` needs no translation. WSL: ask ``cmd.exe`` for
    it (never hardcode a username, same reasoning as
    ``context._wsl_windows_appdata_dir``) and translate with ``wslpath``.
    Only the user who owns that profile can write there.
    """
    if ctx is context.Context.WINDOWS:
        win_temp = os.environ.get("TEMP") or os.environ.get("TMP")
        if not win_temp:
            raise errors.UsbipdCallError("neither %TEMP% nor %TMP% is set")
        return Path(win_temp), win_temp.rstrip("\\")

    if ctx is context.Context.WSL:
        cmd_result = subprocess.run(["cmd.exe", "/c", "echo %TEMP%"], capture_output=True, text=True, check=True)
        win_temp = cmd_result.stdout.strip()
        wsl_result = subprocess.run(["wslpath", "-u", win_temp], capture_output=True, text=True, check=True)
        return Path(wsl_result.stdout.strip()), win_temp.rstrip("\\")

    raise errors.UsbipdCallError(f"elevation is not supported in context {ctx.value!r}")


def run_elevated(info: context.RuntimeInfo, exe: Path, commands: list[ElevatedCommand]) -> dict[str, int]:
    """Run every ``ElevatedCommand`` behind a single UAC prompt.

    Returns ``{command.name: returncode}``. Raises
    :class:`errors.UacDeclinedError` if the UAC prompt itself was declined,
    or :class:`errors.UsbipdCallError` if any command's ``_rc=`` line never
    shows up in the log — the ``&&``-in-``-ArgumentList`` trap this whole
    module exists to route around.
    """
    write_dir, win_dir = _windows_temp_dir(info.context)
    exe_win = _to_windows_path(exe, info.context)

    token = uuid.uuid4().hex
    cmd_path = write_dir / f"usbipd-mapper-{token}.cmd"
    log_path = write_dir / f"usbipd-mapper-{token}.log"
    log_path_win = f"{win_dir}\\{log_path.name}"
    cmd_path_win = f"{win_dir}\\{cmd_path.name}"

    lines = []
    for command in commands:
        argv = " ".join(_quote_cmd(a) for a in [exe_win, *command.args])
        lines.append(f'{argv} >> "{log_path_win}" 2>&1')
        lines.append(f"echo {command.name}_rc=%ERRORLEVEL% >> \"{log_path_win}\"")
    # CRLF line endings — required for a Windows .cmd, and newline="" stops
    # Python from doubling the \r we already wrote.
    cmd_path.write_text("\r\n".join(lines) + "\r\n", newline="")

    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                f"Start-Process -Verb RunAs -Wait -FilePath '{cmd_path_win}'",
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise errors.UacDeclinedError(
                "the UAC elevation prompt was declined or could not be shown",
                detail={"stderr": proc.stderr.strip(), "returncode": proc.returncode},
            )
        log_text = log_path.read_text() if log_path.exists() else ""
    finally:
        cmd_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)

    results: dict[str, int] = {}
    for line in log_text.splitlines():
        match = _RC_RE.match(line.strip())
        if match:
            results[match.group(1)] = int(match.group(2))

    missing = [c.name for c in commands if c.name not in results]
    if missing:
        raise errors.UsbipdCallError(
            "an elevated command reported no result — most likely the "
            "`&&`-in-ArgumentList trap (docs/MEASURED.md \"Elevation on Windows\") or the .cmd "
            "erroring before it could write its own log",
            detail={"missing": missing, "log": log_text[-2000:]},
        )
    return results

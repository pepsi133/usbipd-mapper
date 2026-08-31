"""Host -> guest SSH hop.

The direction is deliberately fixed: the host reaches into the guest, never
the reverse — that is the whole shape of the control plane this tool is
(docs/MEASURED.md "The constraint the whole design rests on"). Every call
here is a single ``ssh`` invocation, never ``powershell.exe`` — quoting
through an extra shell only adds ways to lose a special character.

``run_in_guest`` never prompts. ``BatchMode=yes`` turns any password/passphrase
request into an immediate failure (ssh exit 255) instead of hanging forever
waiting for input that will never come on an unattended call.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
from pathlib import Path

from .. import context, errors
from .vm import VmConfig

CONNECT_TIMEOUT = 6

# Windows ships its own OpenSSH client here; prefer it over anything found on
# PATH so this doesn't accidentally pick up a Git-for-Windows ssh with a
# different config search path.
_WINDOWS_SSH_PATH = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")

# ssh's own reserved exit code for "the connection or the client itself
# failed" (refused, timed out, host key rejected, auth declined) — distinct
# from a non-zero exit *of the remote command*, which is any other code.
SSH_LEVEL_FAILURE_RC = 255


def _ssh_binary(ctx: context.Context) -> str:
    """Locate ``ssh`` for this context: the built-in ``ssh.exe`` on Windows,
    the Linux ``ssh`` from WSL and the guest."""
    if ctx is context.Context.WINDOWS:
        if _WINDOWS_SSH_PATH.exists():
            return str(_WINDOWS_SSH_PATH)
        found = shutil.which("ssh.exe") or shutil.which("ssh")
        if found:
            return found
        raise errors.SshError(
            f"ssh.exe not found at {_WINDOWS_SSH_PATH} or on PATH — install the "
            "Windows OpenSSH Client optional feature",
            detail={"expected_path": str(_WINDOWS_SSH_PATH)},
        )
    # WSL and GUEST both run the Linux ssh on PATH.
    found = shutil.which("ssh")
    if found:
        return found
    raise errors.SshError("ssh not found on PATH", detail={})


def resolve_key(ctx: context.Context, vm: VmConfig) -> str:
    """The key file ``vm`` should be reached with from ``ctx``, verified to
    exist.

    One config is shared by the Windows and WSL entry points, so the key is
    picked per context via :meth:`VmConfig.key_for`. Checking the file here
    rather than letting ``ssh`` fail turns an opaque
    ``Permission denied (publickey)`` into a message naming the path and the
    field that chose it.
    """
    raw, field = vm.key_for(ctx)
    path = Path(raw).expanduser()
    if not path.exists():
        raise errors.SshError(
            f"ssh key for {vm.name} not found: {path} — from `{field}` in config.toml, "
            f"chosen for the {ctx.value} context",
            detail={"vm": vm.name, "ssh_key": str(path), "field": field, "context": ctx.value},
        )
    return str(path)


def _quote_remote_token(token: str) -> str:
    """``shlex.quote``, except a literal ``~`` or ``~/...`` path is left
    unquoted.

    Every other token gets quoted so the guest's login shell can't misparse
    it — an unquoted glob like ``/dev/ttyUSB*`` can fail there with
    "no matches found" rather than passing through untouched. But
    ``shlex.quote``'s safe-character set excludes ``~``, so quoting a
    home-relative path would produce a *literal* ``~`` directory instead of
    letting the remote shell expand it — the one deliberate exception.
    """
    if token == "~" or token.startswith("~/"):
        return token
    return shlex.quote(token)


def is_ssh_level_failure(rc: int) -> bool:
    """Did ``ssh`` itself fail (refused/timed out/auth declined), as opposed
    to the remote command running and returning non-zero on its own?"""
    return rc == SSH_LEVEL_FAILURE_RC


def run_in_guest(
    info: context.RuntimeInfo,
    vm: VmConfig,
    argv: list[str],
    input_text: str | None = None,
    timeout: float | None = None,
) -> tuple[int, str, str]:
    """Run ``argv`` inside ``vm`` over SSH, returning ``(rc, stdout, stderr)``.

    ``argv`` is quoted token-by-token (see ``_quote_remote_token``) and
    rejoined into one string, then passed as ssh's single trailing argument —
    the remote command must arrive as one argument, not several, or ssh's own
    shell re-splits it. Never raises on the remote command's own non-zero
    exit; only a connection-level problem before ssh could even reach the
    guest raises :class:`errors.SshError`, and only when ``timeout`` fires.
    """
    ssh_bin = _ssh_binary(info.context)
    key = resolve_key(info.context, vm)
    remote_cmd = " ".join(_quote_remote_token(a) for a in argv)
    cmd = [
        ssh_bin,
        "-i",
        key,
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={CONNECT_TIMEOUT}",
        "-o",
        "StrictHostKeyChecking=accept-new",
        vm.ssh,
        remote_cmd,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input_text)
    except subprocess.TimeoutExpired as exc:
        raise errors.SshError(
            f"ssh to {vm.name} ({vm.ssh}) using key {key} timed out after {timeout}s",
            detail={"vm": vm.name, "ssh": vm.ssh, "ssh_key": key, "argv": argv},
        ) from exc
    except FileNotFoundError as exc:
        raise errors.SshError(f"could not run {ssh_bin!r}: {exc}", detail={"ssh_bin": ssh_bin}) from exc
    return proc.returncode, proc.stdout, proc.stderr


def ssh_failure_error(ctx: context.Context, vm: VmConfig, stderr: str) -> errors.SshError:
    """Build the exit-1 error for an SSH-level failure — never says which
    remote command was running, since ssh never got far enough to run one;
    always names the key path and VM. The key named is the one ``ctx``
    resolved to, not the raw ``ssh_key`` field."""
    key = vm.key_for(ctx)[0]
    return errors.SshError(
        f"ssh to {vm.name} ({vm.ssh}) using key {key} failed — {stderr.strip() or 'no output'}",
        detail={"vm": vm.name, "ssh": vm.ssh, "ssh_key": key, "stderr": stderr.strip()},
    )

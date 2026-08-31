"""Exception hierarchy mapped 1:1 to the CLI's exit-code contract.

Every code path that should end the process with a non-zero, non-1 exit
code raises one of these instead of calling ``sys.exit`` directly, so
``cli.main`` has a single place that turns an exception into both the exit
code and the JSON ``error`` envelope.

The exit codes below are the full v1 contract (BUILD.md non-negotiable 4:
"Every documented exit code must be reachable by some real path"), declared
once here even though most of the underlying commands are not implemented
until a later phase — the point is that the contract does not shift under
callers as features land.
"""

from __future__ import annotations

from typing import Any


class UsbipdMapperError(Exception):
    """Base class for all deliberate (non-crash) CLI failures.

    ``exit_code`` and ``code`` are class attributes so subclasses only need
    to declare the two values from the contract table; instances carry the
    per-call ``message`` and ``detail``.
    """

    exit_code: int = 1
    code: str = "error"

    def __init__(self, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail if detail is not None else {}


class UsageError(UsbipdMapperError):
    """Bad arguments — unknown command, missing required option, etc."""

    exit_code = 2
    code = "usage_error"


class AccessDeniedError(UsbipdMapperError):
    """``usbipd`` refused an operation that needs Administrator (see
    docs/MEASURED.md "Privilege boundary")."""

    exit_code = 3
    code = "access_denied"


class UacDeclinedError(UsbipdMapperError):
    """The UAC elevation prompt was cancelled.

    Same exit code as :class:`AccessDeniedError` — both mean "the privileged
    operation did not happen" — but a distinct ``code`` so a caller can tell
    "you said no" apart from "usbipd itself refused it".
    """

    exit_code = 3
    code = "uac_declined"


class SelectorNotFoundError(UsbipdMapperError):
    """A device/port selector matched nothing."""

    exit_code = 4
    code = "not_found"


class ProtectedDeviceError(UsbipdMapperError):
    """Refused: the device is on the hard protected denylist (non-negotiable 3).

    No CLI flag can waive this. See non-negotiable 3 in BUILD.md.
    """

    exit_code = 5
    code = "protected"


class EnrollmentIdentityError(UsbipdMapperError):
    """Refused: the device occupying an enrolled socket is not the device the
    policy was created for (non-negotiable 2). There is no ``--yes`` override
    in this build."""

    exit_code = 5
    code = "enrollment_identity"


class SelectorAmbiguousError(UsbipdMapperError):
    """A selector matched more than one device."""

    exit_code = 6
    code = "ambiguous"


class NotImplementedYetError(UsbipdMapperError):
    """The subcommand exists in the CLI tree but its phase isn't built yet."""

    exit_code = 7
    code = "not_implemented"


class InputNeededError(UsbipdMapperError):
    """A decision was needed but prompting is disallowed.

    Raised instead of prompting whenever ``--json`` or ``--yes`` is set, or
    stdin is not a TTY — never hang an agent on an interactive question
    (non-negotiable 4).
    """

    exit_code = 8
    code = "input_needed"


class ConfigError(UsbipdMapperError):
    """``config.toml`` contains a value this build rejects at load
    (non-negotiable 6): ``mode = "permanent"``, a ``location``/``busid``
    match key, or a ``[[port]]`` table. ``detail`` carries every violation
    found, not just the one named in ``message``."""

    exit_code = 9
    code = "config_rejected"


class NoDurableMatchError(UsbipdMapperError):
    """Refused: the device has no serial that can carry a durable match
    (non-negotiable 1) -- absent, a Windows port-path tail, or a real serial
    that collides with another currently-connected unit of the same model.
    ``detail`` carries enough to name the options: a bare ``vid_pid`` match
    (covers every device of that model) or a unit with a real, discriminating
    serial. Distinct exit code so a caller can tell this apart from every
    other refusal in the table."""

    exit_code = 10
    code = "no_durable_match"


class StateError(UsbipdMapperError):
    """``state.json`` (non-negotiable 6) carries a device record missing a
    field this build requires to construct it -- hand-edited, or written by
    an incompatible version. Lenient on unknown keys does not mean brittle
    on missing ones: this replaces a bare ``TypeError`` out of
    ``HistoryRecord.__init__`` with a message naming the file and the
    record. Exit 1: a corrupt local file, not a usage or config problem."""

    exit_code = 1
    code = "state_error"


class UsbipdNotFoundError(UsbipdMapperError):
    """``usbipd.exe`` could not be located."""

    exit_code = 1
    code = "usbipd_not_found"


class UsbipdCallError(UsbipdMapperError):
    """``usbipd.exe`` ran but exited non-zero for a reason other than access
    denial."""

    exit_code = 1
    code = "usbipd_call_failed"


class UsbipNotFoundError(UsbipdMapperError):
    """``usbip`` (the guest client binary) could not be located."""

    exit_code = 1
    code = "usbip_not_found"


class UsbipCallError(UsbipdMapperError):
    """``usbip`` (guest side) ran but exited non-zero, or its output could
    not be parsed."""

    exit_code = 1
    code = "usbip_call_failed"


class NotAttachedError(UsbipdMapperError):
    """A selector resolved to a real device, but the guest's own
    ``attached.json`` has no record of this tool attaching it — there is no
    port to detach (``usbip port`` cannot be trusted for this — see
    docs/MEASURED.md "Guest side")."""

    exit_code = 4
    code = "not_attached"


class SshError(UsbipdMapperError):
    """The host->guest SSH hop failed — bad key, declined auth, unreachable
    VM, or the remote shell rejected the command. Exit 1: this is a
    network/config problem for the user to fix, never a UAC/permission
    boundary."""

    exit_code = 1
    code = "ssh_failed"

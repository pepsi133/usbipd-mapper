"""Argparse tree, dispatch, and ``--json``/exit-code handling.

Phases 0-1 declared the read-only inspection commands (``list``, ``doctor``,
``match``, ``history``) plus ``name``, the only command in that range that
writes anything (``config.toml``, and only when the user runs it). Phase 2
added ``enroll``/``release``, both elevated. Phase 3 added ``attach``/
``detach`` — attach reaches a guest over SSH, detach is unelevated. Phase 4
added the guest client and ``sync``; phase 5 added ``sweep`` and ``status``.
The v1 command surface below is complete.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any, Sequence

from . import __version__, context, errors
from .commands import attach as attach_cmd
from .commands import detach as detach_cmd
from .commands import doctor as doctor_cmd
from .commands import enroll as enroll_cmd
from .commands import guest_attach as guest_attach_cmd
from .commands import guest_detach as guest_detach_cmd
from .commands import guest_list as guest_list_cmd
from .commands import guest_status as guest_status_cmd
from .commands import history as history_cmd
from .commands import list as list_cmd
from .commands import match as match_cmd
from .commands import name as name_cmd
from .commands import release as release_cmd
from .commands import status as status_cmd
from .commands import sweep as sweep_cmd
from .commands import sync as sync_cmd
from .common import result


class CLIParser(argparse.ArgumentParser):
    """Raises instead of exiting on a parse error, so main() controls output.

    Left to itself, argparse prints a usage message and calls ``sys.exit(2)``
    directly — bypassing the JSON error envelope required in ``--json``
    mode. Capturing the usage text in ``detail`` lets human-mode still show
    it (see ``_emit_error``).
    """

    def error(self, message: str) -> None:  # noqa: D102 - argparse override
        raise errors.UsageError(message, detail={"usage": self.format_usage().strip()})


def build_parser() -> CLIParser:
    parser = CLIParser(
        prog="usbipd-mapper",
        description="Named, rule-driven usbipd-win orchestration.",
    )
    parser.add_argument("--json", action="store_true", help="emit one JSON object on stdout, nothing else")
    # Bare version string on stdout, exit 0, whatever else is on the line --
    # argparse's version action prints and raises SystemExit(0), which
    # main() already turns into the return code.
    parser.add_argument("--version", action="version", version=__version__, help="print the version and exit")
    parser.add_argument("--config-dir", metavar="DIR", help="override the resolved config directory")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="increase diagnostic verbosity (stderr)")

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    subparsers.required = True

    subparsers.add_parser("list", help="list every device usbipd currently reports")
    doctor_parser = subparsers.add_parser("doctor", help="report enrollment drift and configuration problems")
    doctor_parser.add_argument(
        "--history",
        action="store_true",
        help="also list present-but-unenrolled devices (ordinary history, not a finding)",
    )

    match_parser = subparsers.add_parser("match", help="show which config entry matches a device, and why")
    match_parser.add_argument("selector", nargs="?", help="a device name, busid, vid:pid, or vid:pid/serial")

    name_parser = subparsers.add_parser("name", help="assign (or clear) a friendly name for a device")
    name_parser.add_argument("selector", help="a busid, vid:pid, or vid:pid/serial identifying the device")
    name_parser.add_argument("name", nargs="?", help="the name to assign")
    name_parser.add_argument("--clear", action="store_true", help="remove the device's configured name instead")

    subparsers.add_parser("history", help="show every device this tool has ever seen")

    enroll_parser = subparsers.add_parser(
        "enroll", help="create (or adopt) an AutoBind policy for a device — elevated"
    )
    enroll_parser.add_argument("selector", help="a device name, busid, vid:pid, or vid:pid/serial")
    enroll_parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "also run `usbipd bind --force` behind the same UAC prompt. A forced bind takes the device "
            "from its Windows driver; use it when a guest attach fails against a device that is Shared "
            "but not forced. Off by default."
        ),
    )

    release_parser = subparsers.add_parser(
        "release", help="remove a device's AutoBind policy and unbind it — elevated"
    )
    release_parser.add_argument("selector", help="a device name, busid, vid:pid, or vid:pid/serial")

    attach_parser = subparsers.add_parser(
        "attach", help="enroll if needed and attach a device to a guest over SSH — elevated on first enroll"
    )
    attach_parser.add_argument("selector", help="a device name, busid, vid:pid, or vid:pid/serial")
    attach_parser.add_argument("--vm", help="the [[vm]] to attach to; else the first matching [[rule]]")
    attach_parser.add_argument(
        "--ttl",
        metavar="DURATION",
        help=(
            "expire this attachment after DURATION (e.g. '2h', '30m') -- enforced only when `sweep` is "
            "run by hand or on a schedule you set up yourself; there is no daemon in this build that "
            "calls sweep on its own. Without --ttl (or a matching [[rule]]'s ttl), the lease never "
            "expires on its own clock."
        ),
    )

    detach_parser = subparsers.add_parser(
        "detach", help="detach a device from its guest (stays Shared and enrolled) — unelevated"
    )
    detach_parser.add_argument("selector", nargs="?", help="a device name, busid, vid:pid, or vid:pid/serial")
    detach_parser.add_argument("--all", action="store_true", help="detach every currently-Attached device")

    subparsers.add_parser("status", help="what this tool believes is attached, vs. what actually is")

    sweep_parser = subparsers.add_parser(
        "sweep", help="host: expire due leases (unelevated, never prompts) — run by hand or on your own schedule"
    )
    sweep_parser.add_argument("--dry-run", action="store_true", help="report what would be swept; change nothing")

    sync_parser = subparsers.add_parser(
        "sync", help="host: push device names and host_ip to a guest's read-only cache.json"
    )
    sync_parser.add_argument("--vm", help="the [[vm]] to sync; else every configured [[vm]]")

    return parser


def dispatch(args: argparse.Namespace, info: context.RuntimeInfo) -> dict[str, Any]:
    if args.command == "list":
        if info.context is context.Context.GUEST:
            return guest_list_cmd.handle(args, info)
        return list_cmd.handle(args, info)
    if args.command == "doctor":
        return doctor_cmd.handle(args, info)
    if args.command == "match":
        return match_cmd.handle(args, info)
    if args.command == "name":
        return name_cmd.handle(args, info)
    if args.command == "history":
        return history_cmd.handle(args, info)
    if args.command == "enroll":
        return enroll_cmd.handle(args, info)
    if args.command == "release":
        return release_cmd.handle(args, info)
    if args.command == "attach":
        # GUEST context lands on the bare `attach <selector>` (PHASE.md task
        # 3); WINDOWS/WSL is the host's `attach --vm` SSH hop.
        if info.context is context.Context.GUEST:
            return guest_attach_cmd.handle(args, info)
        return attach_cmd.handle(args, info)
    if args.command == "detach":
        if info.context is context.Context.GUEST:
            return guest_detach_cmd.handle(args, info)
        return detach_cmd.handle(args, info)
    if args.command == "status":
        if info.context is context.Context.GUEST:
            return guest_status_cmd.handle(args, info)
        return status_cmd.handle(args, info)
    if args.command == "sweep":
        return sweep_cmd.handle(args, info)
    if args.command == "sync":
        return sync_cmd.handle(args, info)
    raise AssertionError(f"unhandled command: {args.command!r}")  # pragma: no cover - argparse restricts choices


def render_human(command: str, envelope: dict[str, Any], ctx: context.Context) -> None:
    """Human-readable rendering for successful envelopes. Failures never
    reach here — they're rendered by ``_emit_error``.

    ``ctx`` disambiguates ``attach``/``detach``, whose envelope shape (and
    therefore render function) differs between the host and guest handlers
    ``dispatch`` picked — mirroring the same context check there rather than
    guessing from the data's shape.
    """
    data = envelope["data"]
    if command == "list":
        if not data["devices"]:
            print("no devices reported")
        else:
            print(list_cmd.render_table(data["devices"]))
        return
    if command == "doctor":
        print(doctor_cmd.render(data))
        return
    if command == "match":
        if "device" in data:
            print(match_cmd.render_device(data["device"]))
        elif data["devices"]:
            print(match_cmd.render_table(data["devices"]))
        else:
            print("no connected devices")
        return
    if command == "name":
        print(name_cmd.render(data))
        return
    if command == "history":
        print(history_cmd.render(data))
        return
    if command == "enroll":
        print(enroll_cmd.render(data))
        return
    if command == "release":
        print(release_cmd.render(data))
        return
    if command == "attach":
        if ctx is context.Context.GUEST:
            print(guest_attach_cmd.render(data))
        else:
            print(attach_cmd.render(data))
        return
    if command == "detach":
        if ctx is context.Context.GUEST:
            print(guest_detach_cmd.render(data))
        else:
            print(detach_cmd.render(data))
        return
    if command == "status":
        if ctx is context.Context.GUEST:
            print(guest_status_cmd.render(data))
        else:
            print(status_cmd.render(data))
        return
    if command == "sweep":
        print(sweep_cmd.render(data))
        return
    if command == "sync":
        print(sync_cmd.render(data))
        return
    raise AssertionError(f"unhandled command: {command!r}")  # pragma: no cover


def _emit_error(json_mode: bool, command: str | None, exc: errors.UsbipdMapperError) -> int:
    envelope = result.err(command or "usbipd-mapper", exc.code, exc.message, exc.detail)
    if json_mode:
        print(result.dump(envelope))
    else:
        usage = exc.detail.get("usage")
        if usage:
            print(usage, file=sys.stderr)
        print(f"error: {exc.message}", file=sys.stderr)
    return exc.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Cheap pre-scan: a parse error can happen before argparse ever assigns
    # args.json, but the contract still requires JSON-shaped output for it.
    json_mode = "--json" in argv

    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except errors.UsageError as exc:
        return _emit_error(json_mode, None, exc)
    except SystemExit as exc:
        # -h/--help already printed its own output and wants this exit code.
        return exc.code if isinstance(exc.code, int) else 0

    json_mode = args.json

    try:
        info = context.resolve(args.config_dir)
        envelope = dispatch(args, info)
    except errors.UsbipdMapperError as exc:
        return _emit_error(json_mode, args.command, exc)
    except Exception as exc:  # noqa: BLE001 - last-resort, still contract-shaped
        return _emit_error(json_mode, args.command, errors.UsbipdMapperError(str(exc)))

    if json_mode:
        print(result.dump(envelope))
    else:
        render_human(args.command, envelope, info.context)
        # Warnings ride the JSON envelope's "warnings" list unconditionally;
        # in human mode nothing has printed them until now. stderr, not
        # stdout, so nothing that matches stdout output exactly is disturbed.
        for warning in envelope.get("warnings", []):
            print(f"warning: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

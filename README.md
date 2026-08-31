# usbipd-mapper

Named, rule-driven USB passthrough for [`usbipd-win`](https://github.com/dorssel/usbipd-win) —
across a Windows 11 host, WSL, and Hyper-V Linux guests.

> **Status: phase 1.** Read-only inspection (`list`, `doctor`, `match`,
> `history`) works against a real host, plus `name` — the only command so
> far that writes anything, and only `config.toml`. Nothing that binds,
> unbinds, or changes a policy exists yet — that starts at phase 2. See
> `list`/`doctor`'s own output for what a given host currently looks like.

## Why this exists

`usbipd-win` gives you `BusId -> attach` and nothing else: no names, no
rules, no enrollment history, no drift detection — and its `attach` is
**WSL-only**, so it cannot attach anything to a Hyper-V guest at all. A
Hyper-V guest has to run `usbip attach` itself, which means a tool that
targets Hyper-V guests is necessarily a control plane on the host that
reaches guests over SSH, not a thing that attaches devices directly. That
single constraint shapes the whole design.

## Two things worth knowing early

**An AutoBind policy is keyed on a socket (`busid`), not a device.** A
routine reboot can renumber the bus, leaving a policy pointing at whatever
now occupies that busid — not the device it was created for. `usbipd policy
add` only accepts `--busid` or `--hardware-id`; neither follows the device
across a reboot, so this tool's own commands are the only place device
identity gets enforced. `doctor` is what surfaces this before anything is
attached — see `docs/MEASURED.md` for the measurements behind it.

**Detach does not release a device.** After the first attach, the device is
auto-bound; detaching returns it to `Shared`, not to unshared. Only an
elevated `release`/`unbind` gives it back to Windows outright. (Neither
`release` nor `detach` exist yet — phase 2 and phase 3, respectively.)

## Naming a device: `name` can refuse, on purpose

`name` writes a durable match into `config.toml` — either a real serial
(`{vid_pid, serial}`) or nothing at all. It never writes a busid or a
socket path: both renumber across a reboot (see `docs/MEASURED.md`), and a
config entry that silently starts matching a different physical device the
next time the host restarts is worse than a command that refuses up front.

If a device has no serial, or a Windows-generated port-path tail instead of
one, or a real serial that another connected unit of the same model also
reports, `name` refuses and tells you the two honest options: match on the
bare `vid:pid` (which will cover *every* device of that model — stated
plainly), or use a unit that actually has a discriminating serial. This is
not a bug report waiting to happen; it's the tool declining to write
something it can't back up.

## Protected devices

A small built-in list of devices — a mouse receiver, a UPS, the network
adapter carrying guest traffic — can never be bound away by this tool, and
**there is no command-line flag that overrides it**; the only way to change
it is a config edit. `match` reports a device's protected status so this is
visible before anything tries to act on it.

This denylist is a **host-side** control only. The guest is treated as less
trusted: the guest client (when it exists) does not enforce it, and nothing
running on the guest can prevent a guest that already has network reach to
the host's USB/IP port from attaching a device that is already `Shared`. The
denylist's real teeth are at bind time, on the host — deciding whether a
device becomes `Shared` at all in the first place.

## What's dropped from the design, on purpose

Physical-socket naming (a `port` subcommand keyed on
`DEVPKEY_Device_LocationPaths`) was measured *correct* against real
hardware and costs nothing at runtime, but is dropped from this build's
scope anyway: on the bench that motivated it, most devices already carried
a usable serial, and it served none of the devices that didn't. Cut purely
for surface area, not because the idea was wrong.

## Development

```
pip install -e ".[dev]"
pytest
```

The suite runs entirely on Linux with `usbipd.exe`/`usbip` mocked — green
means the mocked paths pass, not that a live host was ever touched. To run
against a real host, point `--config-dir` (or `$USBIPD_MAPPER_CONFIG_DIR`)
at a scratch directory before trying anything that isn't already read-only.

See `docs/MEASURED.md` for the hardware facts the design rests on.

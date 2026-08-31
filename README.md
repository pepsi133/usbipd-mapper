# usbipd-mapper

Named, rule-driven USB passthrough for [`usbipd-win`](https://github.com/dorssel/usbipd-win) —
across a Windows 11 host, WSL, and Hyper-V Linux guests.

> **Status: phase 0.** Package skeleton, runtime-context detection, and the
> read-only half of host adoption are in: `list` and `doctor` work against a
> real host. Nothing that binds, unbinds, or changes a policy exists yet —
> that starts at phase 2. See `list`/`doctor`'s own output for what a given
> host currently looks like.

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

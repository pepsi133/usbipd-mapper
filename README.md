# usbipd-mapper

Named, rule-driven USB passthrough for [`usbipd-win`](https://github.com/dorssel/usbipd-win) —
across a Windows 11 host, WSL, and Hyper-V Linux guests.

## Why this exists

`usbipd-win` gives you `BusId -> attach` on the command line, and nothing
else: no names, no rules, no enrollment history, no drift detection.

Worse: **`usbipd attach` is WSL-only.** It cannot attach a device to a
Hyper-V guest at all — a Hyper-V guest has to run `usbip attach` on itself.
So any tool that reaches Hyper-V guests is necessarily a **control plane on
the host that reaches into guests over SSH**, not a thing that attaches
devices directly. That single constraint — measured, not assumed, see
`docs/MEASURED.md` — is why this tool looks the way it does: `enroll`
creates a host-side AutoBind policy, then `attach` SSHes into the target
guest and runs `usbip attach` there itself, verifying from the host's own
`usbipd state` afterward rather than trusting what the guest printed.

## What it requires

- **Host:** Windows 11, [`usbipd-win`](https://github.com/dorssel/usbipd-win)
  installed, Python 3.11+. Run from Windows natively or from WSL — both are
  detected automatically (`usbipd-mapper doctor` reports which).
- **WSL as the target:** this tool has no WSL target. Use `usbipd.exe attach --wsl`
  directly. For ADB to a phone, see [`docs/WSL-ADB.md`](docs/WSL-ADB.md).
- **Guest:** a Linux Hyper-V guest with `usbip-utils` (the `usbip` binary)
  and the `vhci-hcd` kernel module loaded, reachable from the host over SSH
  with key-based auth (this tool never prompts for a password —
  `BatchMode=yes`). A narrow `sudoers.d` rule granting passwordless `sudo`
  to `/usr/sbin/usbip attach|detach|port` (out of band — this repo doesn't
  provision it). `usbipd-mapper doctor` run inside the guest checks all of
  this and tells you what's missing.
- SSH reachability from host to guest on the guest's own address, and from
  the guest back to the host on TCP `3240` (the port `usbipd` listens on).

## Install and first run

```
pip install -e .      # from a checkout; not published to PyPI yet
pipx install "git+https://github.com/pepsi133/usbipd-mapper.git"
usbipd-mapper doctor
```

`doctor` is read-only and safe to run on a completely fresh host — nothing
it does writes anything. On a fresh host with nothing enrolled it says so:

```
context:    windows
config dir: C:\Users\you\AppData\Roaming\usbipd-mapper (missing)
python:     3.13.2
platform:   Windows-11-...

[OK  ] config.toml has no unsupported values

[OK  ] nothing enrolled, bound, or recorded on this host
```

Once you've enrolled and attached a few devices, `doctor` reports **findings
only** by default — drift, not inventory. A device this tool has seen before
that's simply plugged in and not currently enrolled is not a finding; it's
ordinary history, and it's hidden unless you ask for it:

```
usbipd-mapper doctor --history
```

Configuration lives in `config.toml` next to `state.json`, in the platform's
usual per-user config directory (`%APPDATA%\usbipd-mapper\` on Windows,
`~/.config/usbipd-mapper/` from the Linux guest); `doctor`'s own output names
the exact path it resolved for the context it's running in.

## Commands

| Command | What it does | Elevation |
|---|---|---|
| `doctor` | Inventory drift and config problems; the first thing to run | none |
| `list` | Every device `usbipd`/`usbip` currently reports | none |
| `match <selector>` | Which config entry matches a device, and why; protected status; the durable-match refusal, if any | none |
| `history` | Every device this tool has ever seen | none |
| `name <selector> <name>` / `--clear` | Assign or remove a friendly name in `config.toml` | none |
| `enroll <selector>` | Create (or adopt) an AutoBind policy for a device | **UAC**, unless adopting |
| `release <selector>` | Unbind and drop a device's AutoBind policy | **UAC** |
| `attach <selector> [--vm V] [--ttl D]` | Enroll if needed, then SSH into the guest and attach | **UAC** on first enroll only |
| `detach <selector>` / `--all` | Detach from the guest; device stays `Shared` and enrolled | none |
| `status` | What this tool believes is attached (leases) vs. what actually is | none |
| `sweep [--dry-run]` | Expire due `--ttl` leases — a `detach`, never elevated | none |
| `sync [--vm V]` | Push device names and `host_ip` to a guest's read-only cache | none |
| *(guest)* `list` / `status` / `attach <selector>` / `detach` / `--all` / `doctor` | The same commands, run from inside the guest | none |

`--json` on any command emits one line, `{"ok", "command", "data",
"warnings"}` on success or `{"ok": false, "command", "error": {"code",
"message", "detail"}}` on failure, and nothing else on stdout — safe for a
script or an agent to parse. `-v`/`-vv` add diagnostic detail to stderr,
never to stdout.

`--json` is a global flag. It goes **before** the command, not after it:

```
usbipd-mapper --json list
```

A device **selector** is a configured name, a busid (`3-3` — valid only for
*this* run, never persisted, see below), `vid:pid/serial`, or a bare
`vid:pid` if it matches exactly one connected device.

## The enrollment-identity refusal — a feature, not a bug

An AutoBind policy is keyed on a **socket** (`--busid`), because that's the
only thing `usbipd policy add` accepts short of `--hardware-id` (which keys
on the whole model instead). Neither follows the *device*. A routine reboot
can renumber the bus underneath a policy — measured on real hardware, see
`docs/MEASURED.md` "Bus addressing": nine busids moved across one reboot,
nothing physically touched, and a policy created for a serial adapter came
back covering a USB audio device instead.

That matters because an `Allowed`/`Shared` device skips `enroll`'s own UAC
prompt entirely — it's already past `NotShared`. So without a check, a
reboot alone can hand a guest a device nobody chose, one unelevated `attach`
away, with no prompt in front of it.

**`attach` refuses** when the device currently occupying an enrolled socket
isn't the one the policy was created for:

```
$ usbipd-mapper attach 10-1 --vm lab-vm-01
error: policy 33333333-... was created for 1915:5211/OLDSERIAL (the nRF52840
this policy was created for), but busid 10-1 now holds 047f:0000/AAAAAAAA
(Poly headset) -- a reboot can renumber the bus underneath a busid-keyed
policy. Run `usbipd-mapper release 10-1` to drop the stale policy, or
`usbipd-mapper enroll 10-1` to enroll what is there now.
```

**There is no override.** Not `--yes`, not an environment variable, not a
flag of any kind — the predecessor tool had one, and it was demonstrated
live to let an unenrolled device reach a guest at exit 0. The way out is
`enroll` on the socket: on an already-`Allowed`/`Shared` device it *adopts*
the existing policy GUID, unelevated, with no UAC prompt — one command,
self-documenting, leaves a record.

`doctor` surfaces the same drift proactively, before you ever run `attach`
— both the `mismatch` case above and the `vacant` case, where the socket a
policy covers is simply empty right now and whatever gets plugged in there
next would inherit it.

## The protected denylist — and its honest limits

A small built-in list — a mouse/keyboard receiver, a UPS, the NIC carrying
guest network traffic — can never be enrolled or attached by this tool, and
**there is no command-line flag that overrides it**. The only way to change
it is a config edit (a `[[protect]]` table entry, keyed on `vid_pid`, can
extend the list or explicitly un-protect a built-in entry). It's checked at
every mutation entry point — `enroll` and `attach` both — not just one, so a
bus renumber can't walk around it by reaching a protected device through
whichever path skips the check.

```
$ usbipd-mapper enroll 1-23
error: 1-23 (0b95:1790) is protected: backs the vSwitch carrying the lab
data plane
```

**This is a host-side control, and only that.** The guest is treated as
less trusted: nothing running on the guest enforces this list, and nothing
could — a guest that already has network reach to the host's `usbipd` on
TCP `3240` can attach any device that's already `Shared`, full stop, with or
without this tool involved. (The guest client will report an unavailable
action for a device it can see is protected in its own synced config, as a
fast, friendly refusal for an agent running there — but that carries no
security weight; it's UX, not a boundary.) The denylist's real teeth are
where enforcement is actually possible: `enroll`/`attach`, on the host,
deciding whether a device becomes `Shared` in the first place. That's also
why drift reporting matters as more than a diagnostic — a stale busid-keyed
policy landing on a protected device's new socket makes it `Allowed`, and
therefore guest-reachable, without this tool being involved at all.

## Naming a device: refusal by design

`name` writes a durable match into `config.toml` — `{vid_pid, serial}`, or
nothing. It never writes a busid or a Windows port-path tail: both renumber
across a reboot (`docs/MEASURED.md` "Bus addressing" and "Identity"), and a
config entry that silently starts matching a different physical device the
next time the host restarts is worse than a command that refuses up front.

If a device has no serial, has a Windows-generated port-path tail instead of
one, or has a real serial that another *currently connected* unit of the
same model also reports, `name` (and `attach`'s attempt to write a lease
match) refuses and names the two honest options: match on the bare
`vid:pid` — which covers **every** device of that model, stated plainly —
or use a unit that actually has a discriminating serial. Two same-model
devices that both lack a serial genuinely cannot be told apart by this tool,
and it will not pretend otherwise.

## `--ttl`: what it does, and doesn't, do

`attach --ttl 2h` (or a matching `[[rule]]`'s own `mode = "ttl"` / `ttl =
"..."`) records a lease with an absolute expiry. **There is no daemon in
this build.** Nothing calls `sweep` on its own, ever — an expiry is
enforced only when *you* run `usbipd-mapper sweep`, by hand or on a
scheduler you set up yourself (cron, Task Scheduler, whatever you already
have). Until something runs `sweep`, an expired lease sits there expired
but still attached, and `status` will say so plainly rather than implying
it was cleaned up.

`sweep` never elevates — expiring a lease is a plain `usbipd detach`, and
`detach` needs no Administrator (`docs/MEASURED.md` "Privilege boundary").
It also never trusts a lease at face value: it re-verifies against the
host's own live state, re-checking after a short pause before concluding a
device is really gone (a device is briefly absent from `usbipd state` right
after a real detach — see `docs/MEASURED.md` "Timing"), and it distinguishes
"the device went away" from "the host rebooted" using the host's own boot
identity, so a reboot doesn't look like every lease's device vanishing at
once.

A lease with no `--ttl` given, and no matching `[[rule]]`'s `mode`, is
`mode = "permanent"` — the default, and also a literal you can write
explicitly. **If you're carrying a config across from an older,
daemon-based tool of the same name: `permanent` here means something
narrower than it may have meant there.** In this build it means only "this
lease has no expiry `sweep` will ever act on" — nothing re-attaches it on
its own, ever, because there is no daemon that could. It does **not** mean
"re-attach this device automatically whenever it reappears." If that's what
you're expecting from a `permanent` mapping, it isn't there in v1 — say so
plainly, once, here, rather than let the same word silently mean something
narrower and surprise you the first time a device is unplugged and never
comes back on its own.

## What was dropped on purpose

- **`monitor` (interactive hot-plug watcher) and `serve` (background
  daemon)**, and everything only they needed — the poll/diff engine and
  scheduled-task registration. Deferred, not abandoned: the predecessor's
  open findings live almost entirely in that layer (a `permanent` mapping
  not surviving a guest reboot, a protected device printing a removal line,
  the poll loop stalling behind a prompt), and shipping the CLI core that
  has nothing outstanding against it was the point of this rewrite. They
  come back once those findings are closed, ported clean rather than ported
  broken.
- **Physical-socket naming** (a `port` subcommand keyed on
  `DEVPKEY_Device_LocationPaths`, which — measured — survives a reboot that
  renumbers busids). Correct, and dropped anyway, purely for surface area:
  on the bench that motivated it, most devices already carried a usable
  serial, and it served none of the ones that didn't. Not a claim it was
  wrong.

## Development

```
pip install -e ".[dev]"
pytest
```

The suite runs entirely on Linux with `usbipd.exe`/`usbip` mocked at the I/O
boundary — green means the mocked paths pass, not that a live host was ever
touched. To run anything against a real host, point `--config-dir` (or
`$USBIPD_MAPPER_CONFIG_DIR`) at a scratch directory before trying anything
that isn't already read-only.

See `docs/MEASURED.md` for the hardware facts the design rests on, and
`SECURITY.md` for the denylist's real guarantees and how to report a
vulnerability.

## Exit codes

Every command's `--json` failure envelope carries a machine-readable
`error.code` string; the process exit code groups related failures. Every
row below is reachable by a real code path and pinned by
`tests/test_exit_code_contract.py`, which enumerates every declared error
class and drives at least one real command to each one.

| Exit | `error.code` | Meaning |
|---|---|---|
| 0 | — | success |
| 1 | `error` | an otherwise-uncategorized failure (also the top-level crash safety net) |
| 1 | `state_error` | `state.json` has a record missing a field this build requires |
| 1 | `usbipd_not_found` | `usbipd.exe` could not be located |
| 1 | `usbipd_call_failed` | `usbipd.exe` ran but exited non-zero, not from access denial |
| 1 | `usbip_not_found` | (guest) `usbip` could not be located |
| 1 | `usbip_call_failed` | (guest) `usbip` ran but exited non-zero, or its output didn't parse |
| 1 | `ssh_failed` | the host→guest SSH hop failed before any remote command could run |
| 2 | `usage_error` | bad arguments — unknown command, missing required option |
| 3 | `access_denied` | `usbipd`/`usbip` refused an operation that needs Administrator/root |
| 3 | `uac_declined` | the UAC elevation prompt was cancelled or couldn't be shown |
| 4 | `not_found` | a selector matched no device |
| 4 | `not_attached` | (guest) a selector resolved, but nothing tracked as attached by this tool |
| 5 | `protected` | refused: the device is on the protected denylist — no override |
| 5 | `enrollment_identity` | refused: the occupant of an enrolled socket isn't who it was enrolled for — no override |
| 6 | `ambiguous` | a selector matched more than one device |
| 9 | `config_rejected` | `config.toml` contains a value this build rejects at load |
| 10 | `no_durable_match` | the device has no serial that can carry a durable match |

**Watch the collision at exit 3.** `usbipd.exe`'s own elevation failures
also surface as exit code 3 (`docs/MEASURED.md` "Privilege boundary") — this
tool's own `access_denied`/`uac_declined` reuse the same integer
deliberately, since both mean the same thing at the process level: "the
privileged operation did not happen." What tells them apart is the `--json`
envelope's `error.code` (`access_denied` vs. `uac_declined` vs. anything
`usbipd.exe` itself might have printed on stderr, carried in `error.detail`)
— never the bare integer alone if you need to know which.

Under `--json`, or whenever stdin isn't a TTY, this tool never blocks
waiting for input — it fails with a distinct code instead. In practice
nothing in this build ever prompts interactively at all, in any mode: every
command either proceeds or refuses outright.

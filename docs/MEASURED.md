# Measured facts

Everything here was established against real hardware, not inferred. Each item
is load-bearing: the code depends on it, and none of it is obvious from
reading the code that resulted. If you are about to "simplify" something that
looks redundant, check this file first — several of these look like dead code
until the day they aren't.

Dates are when the measurement was taken. Environment: Windows 11 host,
`usbipd-win` 5.3.0, WSL2, Hyper-V Linux guests, `usbip-utils` 2.0 in the
guest.

## The constraint the whole design rests on

**`usbipd attach` is WSL-only.** A Hyper-V guest cannot be attached to from
the host; it must run `usbip attach` itself. That is why the host is a control
plane that reaches guests over SSH rather than a tool that attaches things
directly.

## Device states

`usbipd` devices move through four states:

```
NotShared --(policy add)--> Allowed --(auto-bind)--> Shared --(attach)--> Attached
```

- **`Allowed` is byte-identical to `NotShared` in `usbipd state` JSON.** There
  is no field that distinguishes them. Only `usbipd policy list` does. Remove
  that cross-reference and enrollment detection silently reports every
  enrolled device as un-enrolled.
- `detach` returns a device to **`Shared`**, not `NotShared`. It stays bound
  and enrolled. Releasing an enrollment is a separate, elevated operation.
- Auto-bind populates `PersistedGuid`.

## Privilege boundary (measured, not documented upstream)

| Unelevated | Requires Administrator |
|---|---|
| `list`, `state`, `policy list`, **`detach`** | `bind`, `unbind`, `policy add`, `policy remove` |

Elevation failures surface as **exit code 3**.

`detach` being unelevated is why lease expiry never raises a UAC prompt, and
why an unelevated background process can clean up after itself. This single
fact makes a whole class of design possible; do not assume symmetry with
`attach`.

The `Usbipd.ConnectedClient` claim and release entries (EventId 1 and 2)
live in the Windows Application log, outside the `usbipd` provider log, so
a reader that watches only the provider log never sees them.

## Elevation on Windows

**`Start-Process -Verb RunAs` with `&&` in `-ArgumentList` silently no-ops.**
It returns rc 0 and does nothing at all. There is no error.

The working pattern: write a CRLF `.cmd` file to `%TEMP%`, run
`powershell.exe -NoProfile -Command "Start-Process -Verb RunAs -Wait -FilePath '<cmd>'"`,
have the `.cmd` echo `_rc=<code>` lines to a log, and parse those. A missing
`_rc=` line means the no-op trap was hit, not that the command succeeded.

Under WSL, translate paths with `wslpath -w` before handing them to Windows.

## Timing

**A device is absent from `usbipd state` entirely for under a second
immediately after a `detach`**, then reappears as `Shared`. Measured: t+0s
absent, t+1s `Shared`.

Anything that watches for device removal must debounce this — require the
device to be missing from **two or more consecutive polls** before calling it
gone. A single observation is not evidence. Anything that verifies "is this
still attached" must re-read after a short delay before concluding it is not.

Note the asymmetry: the window follows a *detach*, at which point the device
genuinely is no longer attached. So concluding "not attached" from one read is
safe; concluding "the device is gone" is not.

## Identity

- A device's canonical id is `vid_pid/serial` when the serial discriminates,
  and `vid_pid@busid` when it does not.
- **A serial that is a port-path tail is not a serial.** Windows reports
  strings like `5&1A2B3C4D&0&9` in the serial field for devices that have
  none. These change with the socket and must not be treated as identity.
- Some chips ship with an un-programmed factory serial — Silicon Labs CP2102
  boards commonly report `0001`. Unique in a lab with one such board,
  colliding the moment there are two.

## Bus addressing — busid is an address, not an identity

**A routine reboot renumbers busids.** Measured 2026-08-30 and again
2026-08-31, same hardware, nothing moved physically: nine of the devices
present changed busid across one reboot. Whole hub roots shift, so a `10-x`
group can become `6-x` while an unrelated device inherits `10-1`.

Consequences:

- **AutoBind policies are busid-keyed**, so an enrollment can end up covering
  a completely different physical device after a reboot. Observed: a policy
  created for a serial adapter came back covering a USB audio device.
- An `Allowed` device skips the enrollment code path — and therefore the
  elevation prompt that stands in front of exposing a device to remote USB/IP
  clients. So a reboot alone can leave a device nobody chose attachable in one
  unelevated command.
- `usbipd policy add` accepts **only** `--busid` or `--hardware-id (VID:PID)`.
  Neither follows the device: one follows the socket, the other follows the
  model. **There is no serial-scoped policy.** Device identity can therefore
  only be enforced in this tool's own attach path — that is not one option
  among several, it is the only mechanism that exists.

Therefore: never persist a busid as identity. It is valid for addressing
within a session (`attach 6-2` typed now) and invalid across a reboot.

**Physical sockets do have a stable identifier**, if one is ever needed:
`DEVPKEY_Device_LocationPaths` via `Get-PnpDeviceProperty`, readable
unelevated, e.g. `PCIROOT(0)#PCI(1400)#USBROOT(0)#USB(11)#USB(1)#USB(4)`.
Measured across the reboot above: **nine busids moved, zero location paths
did.** Note `DEVPKEY_Device_LocationInfo` (`Port_#0001.Hub_#0006`) is *not*
stable — its hub number moves with the renumbering.

Reading them is expensive and the fast path is a trap: a per-device
`Get-PnpDeviceProperty` loop over ~50 nodes took **31.5 s**; one bulk call
took 1.9 s but **silently dropped 7 of 46 devices**, two of which had live
busids. A quietly incomplete map is worse than a slow one. Bulk-plus-retry
measured 4.75 s cold.

## Guest side

- Binary is `/usr/sbin/usbip` (`usbip-utils` 2.0); needs `vhci-hcd` loaded.
- **`usbip port` is unreliable** — it under-reports and over-reports. Track
  the port↔busid mapping yourself rather than parsing it as truth.
- Two sysfs shapes for serial devices:
  - usb-serial: `<interface>/ttyUSB0/tty/ttyUSB0`
  - cdc_acm: `<interface>/tty/ttyACM0`, off the **control** interface only
- `/dev/serial/by-id/` is the stable node path; `/dev/ttyUSB0` numbering is not.
- A guest reboot severs the USB/IP link cleanly: the host does **not** keep a
  stale `Attached` state with a dead `ClientIPAddress`. A fresh attach after
  the guest returns succeeds with no host-side `detach` first.
- A Hyper-V *save* (as opposed to a reboot) leaves zombie imports whose `/dev`
  nodes hang. Guest-reported import counts can exceed the host's.

## Host suspend

A short (~1–2 minute) S3 suspend with a device attached is a **non-event**:
busids unchanged, attachment intact, TCP to :3240 still established, the guest
`/dev` node never re-created, boot time unchanged.

**Do not generalise this.** Long suspends and S4 hibernate are untested, and
there the USB/IP TCP connection may time out while the host's boot time stays
unchanged — leaving a record that looks valid over a device that is gone. Any
component that trusts a stored record should verify it against actual
attachment state rather than believing it.

## Host boot identity

`(Get-CimInstance Win32_OperatingSystem).LastBootUpTime` is readable
**unelevated** (unlike `Get-VM`). Normalise it with
`.ToUniversalTime().ToString("o")` so the value is locale-independent and
identical whether PowerShell was launched from Windows or through WSL interop.

Treat it as an opaque stable string, never parse it as a time — the only
operation is equality against a previously recorded value.

A host reboot severs every USB/IP link at once. Anything that decides "this
device went away" must distinguish that from "the host restarted", or a reboot
will look like every device being unplugged simultaneously.

## Runtime contexts

The same code runs in three places and must detect which: Windows native, WSL,
and the Linux guest. Configuration is shared between the first two through
`%APPDATA%` ↔ `/mnt/c/Users/<user>/AppData/Roaming/`, which means paths and
SSH key locations differ per context for the same logical config entry.

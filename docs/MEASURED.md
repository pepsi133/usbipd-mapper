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

## Throughput (measured 2026-09-22)

WSL2 uses mirrored networking; the guest is Kali on kernel 7.1.x with
`usbip-utils` 2.0. "WSL" rows use a raw `usbipd attach --wsl`; "guest" rows
use this tool's attach over SSH.

The adb transfer is one 256 MiB file from `/dev/urandom` pushed to
`/data/local/tmp` with `adb push`, three runs, median reported, md5 verified
on the phone. The UART transfer is a pyserial loopback with TX wired to RX.
4 MiB is sent and read back at every rate, except the 115200 baud step of the
FT2232 rows and of the guest TTL cable row, which used 512 KiB. The rate is
B/s over the wall time. Byte errors are mismatches plus missing bytes. Rates
were stepped 115200, 921600, 3000000 and stopped at the first rate with byte
errors. The hub rows ran 32 MiB at 3000000 baud and 8 MiB at 921600 baud,
with the adapter behind a 4-port isolated USB hub.

| Vantage point | Device | Rate | Errors |
|---|---|---|---|
| Windows native | adb target 2a70:4ee7, 256 MiB | 21.58 MiB/s (runs 19.89, 21.84, 21.58) | none, md5 match |
| WSL | adb target 2a70:4ee7, 256 MiB | 29.07 MiB/s (runs 29.07, 28.96, 29.09) | none, md5 match |
| Guest | adb target 2a70:4ee7, 256 MiB | not measured: the push stalls after about 72 MiB and the host closes the USB/IP socket about 10 minutes later, in three attempts on two cables | link drop |
| Guest | adb target 2a70:4ee7, 32 MiB | 33.6 and 34.2 MiB/s in two samples, a third sample hung | md5 match on the two samples |
| Windows native | UART, all three adapters | not measured on Windows (no Python with pyserial on the host) | - |
| WSL | UART, FTDI FT232R 0403:6001 (adapter with flow-control pins) | 115200: 11524 B/s; 921600: 92116 B/s; 3000000: 297421 B/s | 0 at every rate |
| Guest | same device | 115200: 11523 B/s; 921600: 92099 B/s; 3000000: 297605 B/s | 0 at every rate |
| WSL | UART, FTDI FT232R 0403:6001 (TTL cable) | 115200: 11540 B/s; 921600: 92285 B/s; 3000000: 296110 B/s | 0 at every rate |
| Guest | same device | 115200: 11538 B/s; 921600: 91508 B/s | 0 at 115200; 2204677 byte errors and 330 bytes missing at 921600; 3000000 not run |
| WSL | UART, FTDI FT2232 0403:6010 channel B | 115200: 11523 B/s; 921600: 92277 B/s; 3000000: 299656 B/s | 0 at every rate |
| Guest | same device | 115200: 11523 B/s; 921600: 92283 B/s; 3000000: 299663 B/s | 0 at every rate |
| Guest, through a 4-port isolated hub | UART, FTDI FT232R 0403:6001 (adapter with flow-control pins), 32 MiB per run | 3000000: 296340 and 296415 B/s; 921600 (8 MiB): 92250 B/s | 0 in all three runs |
| WSL, through the same hub | same device, 32 MiB per run | 3000000: 295422, 293762 and 295826 B/s; 921600 (8 MiB): 92260 B/s | 0 in three runs; one 3000000 run lost 126 bytes while the cable was moved at the hub, and its repeat was clean |

- The theoretical line rate at 10 bits per byte is 11520, 92160 and 300000
  B/s. Every clean UART row sits within 1.5 percent of it on both paths, so
  neither the WSL path nor the guest path adds a measurable UART cost at these
  rates.
- During the stall the network was healthy: 0.46 ms round trip, 260 MiB/s
  TCP each way over ssh, and the USB/IP socket fully acknowledged with an
  empty send queue. The socket carried no bytes in either direction for 611 s
  while the guest still listed the device; then the host closed the socket.
  The same phone pushes 256 MiB three times from WSL and from Windows without
  a stall. See docs/BACKLOG.md D18 for the mechanism and the workaround.
  One of the two cables additionally slowed the guest push to under
  1 MiB/s. Cause unknown; not diagnosed here.
- The TTL cable's byte errors at 921600 baud occurred on the guest only, in
  one run. A retry on the guest passed 921600 baud twice and 3000000 baud
  once with 0 errors, 4 MiB each. The one failure was not reproduced.
- `usbipd attach --wsl` works against a force-bound device under mirrored
  networking (answers the open question in
  `docs/defect-wsl-mirrored-attach.md`, section 6). The attach reported
  "Using IP address 127.0.0.1 to reach the host". Under mirrored networking
  the WSL adb server failed to bind TCP localhost;
  `ADB_SERVER_SOCKET=localabstract:<name>` worked.

## Guest compatibility (measured 2026-09-22)

One device per class, attached with this tool, checked from inside the guest
as an unprivileged user, called the user below, without sudo. Criterion 1:
the `/dev` node appears within 5 s of the attach returning (polled every
0.2 s, loop started before the attach). Criterion 2: the user opens the node
without sudo. Criterion 3: the userland tool for that class, named in the
cell, works. Criterion 4: `detach`, `attach`, criterion 3 again.

| Class | Device | 1 | 2 | 3 | 4 | Note |
|---|---|---|---|---|---|---|
| adb target | 2a70:4ee7 | pass (1.5 s) | pass | pass (`adb devices` lists it) | pass | see the throughput stall |
| UART, FTDI | 0403:6001 | pass (1.8 s) | pass | pass (pyserial opens the port) | pass | node under `/dev/serial/by-id` |
| UART, CH340 | 1a86:7523 | pass (1.4 s) | pass | pass (pyserial opens the port) | pass | model-level match, no serial |
| UART, CDC-ACM | 0416:5011 | pass (1.8 s) | pass | pass (pyserial opens the port) | pass | node `ttyACM0` |
| JTAG/SWD probe | 1d50:6018 | pass (1.6 s) | pass | pass (gdb `monitor version` reports the firmware) | pass | ModemManager holds both ACM ports for 20 to 50 s after the attach and gdb gets "Device or resource busy" until then; criteria 2 and 3 were checked after the release |
| Logic analyzer | 0925:3881 | pass (1.3 s) | pass | pass (`sigrok-cli --scan` lists it) | pass | the fx2lafw firmware upload re-enumerates the device, the USB/IP link drops, and Windows sees a new device instance; re-enroll by busid, then attach again; until the old instance record is released, the tool lists the device twice and a name selector exits 6 (ambiguous) |
| Relay, HID | 0a07:00da | pass (1.6 s, `/dev/adutux0`, no hidraw node) | fail | fail | detach and attach pass, 3 fails again | the guest kernel binds the `adutux` driver, not usbhid, so there is no hidraw node; `/dev/adutux0` has mode 0600 root:root and the user cannot open it; needs a udev rule on the guest |
| Camera, UVC | a168:0711 | pass (1.6 s) | pass | pass (`v4l2-ctl --list-devices`) | pass | model-level match, no serial |
| Programmer | a466:1a86 | pass (1.3 s) | pass | pass (`minipro -k` and `-t` report the T76) | pass | minipro flags T76 support as experimental |
| Multi-interface FTDI | 0403:6010 | pass (1.8 s) | pass | pass (both ttyUSB nodes appear) | pass | interface 00 and 01 map to two nodes |

- Attach through the tool returned in 2.0 to 3.1 s in every row; the node
  followed within 1.3 to 1.8 s of the return.
- Every host-driven attach shows on the guest as `unknown (adopted)` with no
  host busid. The next guest `status` after a host detach clears the stale
  entry (backlog D15).
- Two devices, 0a07:00da and 1d50:6018, sat in sockets whose policy was
  created for another device. `attach` refused both with the
  enrollment-identity message. `enroll <name>` adopted each policy with a
  warning and no UAC prompt. That is the enrollment-identity refusal
  README.md describes: no override, and `enroll` adopts.
- No class tool was absent on the guest.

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

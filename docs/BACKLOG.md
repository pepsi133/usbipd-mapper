# Backlog

What v1 leaves out on purpose, why each item waits, and what unblocks it.
Entries are in priority order.

## `monitor` and `serve`

What: an interactive hot-plug watcher (`monitor`) and a background daemon
(`serve`) that re-attaches a lease when its device reappears.
Why it waits: the predecessor's open findings live almost entirely in that
layer (a `permanent` mapping not surviving a guest reboot, a protected
device printing a removal line, the poll loop stalling behind a prompt).
v1 ships the CLI core that has nothing outstanding against it.
What unblocks it: those findings closed, then a clean port of the poll and
diff engine on top of the v1 command surface.

Under it, D7, hardware id changes mid-workflow: two bench devices change
their `vid:pid` by design (the nRF dongle in DFU mode and the Black Magic
Probe), and the phone does during rooting. The tool sees a different device
and refuses. A higher layer that knows both identities of one physical
device handles that. It is `monitor`'s job, not v1's.

## D12: a host process holds the device and blocks the bind

What: a Windows process such as the `adb` server keeps the device open, so
`bind` fails or the guest attach never lands.
Why it waits: v1 reports the failure and, for a plain `Shared` device,
points at `enroll --force`. It does not name the holder.
What unblocks it, v1 note: detect the holder and name it in the error.
What unblocks it, v2 design: offer to stop a known holder (`adb kill-server`
is the first case) before the bind, on the operator's word.
Related open case: a COM port held open by a terminal program blocks the
same way and has no single well-known holder to stop.

## D13: a history prune for orphaned records

What: `state.json` keeps a record for every device this tool ever saw.
A record with no live device and no policy is orphaned.
Why it waits: `sweep` clears leases only, and no remover exists today.
`doctor` reports the orphan and says it will age out or can be removed by
hand.
What unblocks it: a `history --prune` (or a `sweep --history`) that removes
records `doctor` classifies as orphaned, with a `--dry-run`.

## D15: a host-driven attach leaves no record on the guest

What: a host `attach` runs a raw `usbip attach` on the guest over SSH, by
design. The guest's `attached.json` never learns the device name or the
host busid, so guest `status` reports the import as adopted with an
unknown busid. After a successful host attach, record name, busid and port
in the guest's `attached.json`, through the guest client when it is
installed.
Why it waits: the host side must work with no guest client present, and
the record write is a second SSH round trip per attach.
What unblocks it: a decision on whether the guest client becomes required,
and a test of the reconcile path when the record write fails.

## D18: guest `adb push` over USB/IP stalls after a 512-multiple payload, the zero-length-packet chain

What: Linux adb sends a zero-length bulk-OUT packet after any payload that
is a multiple of 512 bytes. When that payload is not also a multiple of the
phone's 16384-byte read block, the phone's last block stays partly filled
and waits for the terminator. On the USB/IP host path that zero-length URB
completes with success and never reaches the phone's read, so the push
stalls. Workaround, empirical: a guest adb server on an abstract unix socket
pushed 256 MiB 3 of 3 clean, md5 match. docs/MEASURED.md holds the numbers.
Why it waits: the fault sits below the tool. The attribution stays open
between the stub driver, the Windows USB stack and the phone gadget.
What unblocks it: the direct-plug probe on a plain Linux host, which settles
the attribution. A v2 idea, not scheduled: guest `doctor` warns when the adb
server listens on a TCP socket, because that path is the one that stalls.

## D19: the Relay HID class fails criteria 2 and 3 on the guest

What: The adutux driver creates /dev/adutux0 root-only, mode 0600, so
criteria 2 and 3 of the guest access test fail.
Why it waits: resolved. SUBSYSTEM=="usbmisc" verified 2026-09-26. The relay
attached to the guest by name, /dev/adutux0 came up mode 0660 group
plugdev, and the lab user opened it read-write. Criteria 2 and 3 pass.
What unblocks it: a udev rule in the guest rebuild script, file
`/etc/udev/rules.d/70-adutux.rules`. The rule ships with
`SUBSYSTEM=="usbmisc"`. That subsystem stays unverified until the relay
retest.

## D20: three guest install-script gaps found in session 2

Session 2 found three guest install-script gaps (adutux udev rule,
ModemManager, abstract-socket adb server). Applied on 2026-09-22 in the
operator's private platform repository by the closure's last chat. Kept
here as the record of the finding.

## D21: state diagram and privilege table docs

What: BUILD.md promised both. Neither exists. docs/MEASURED.md
'Privilege boundary' is the seed for the table.
Why it waits: v0.1.0 shipped without them and the README covers the
same ground in prose.
What unblocks it: a docs pass after v0.1.0.

## D22: the forced flag reads false while a device is Attached

What: `list` reads `forced` from the `usbipd list` text. While a device is
Attached, that text shows the Attached state and not `Shared (forced)`, so
`forced` reads false for a device that was force-bound. Observed on
2026-09-26 with the phone.

Why it waits: display only. The bind is still forced. No command
misbehaves.

What unblocks it: carry the last observed `forced` value in `state.json`
across the Attached state, or read the bind mode from `usbipd state` if a
future usbipd-win exposes it.

## Serial-only matching, by design

What: a `match` table carries `vid_pid`, and optionally a real `serial`.
There is no serial-only match.
Why it waits: every match starts by comparing `vid:pid` (this is the real
fix behind D2, which now rejects a match with no `vid_pid`). A serial is
only unique within a model, so a serial-only match could fire on a
different device that happens to reuse the string.
What unblocks it: nothing planned. This entry records the decision so the
question is not reopened by accident.

## Physical-socket naming

What: a `port` subcommand keyed on `DEVPKEY_Device_LocationPaths`, which
survives a reboot that renumbers busids.
Why it waits: surface area. On the bench that motivated it, most devices
already carried a usable serial, and it served none of the ones that did
not.
What unblocks it: a bench device with no serial that has to be told apart
from a same-model neighbour, and a `[[port]]` schema that the strict
validator can hold to the same standard as `[[device]]`.

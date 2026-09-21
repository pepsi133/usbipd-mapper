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

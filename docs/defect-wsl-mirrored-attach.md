# Defect — `usbipd attach` reports success while attaching nothing

Status: **root cause found and fixed on 2026-09-16.** One earlier conclusion in
this file was wrong and is corrected below.

Observed while forwarding the OnePlus 6T (`2a70:4ee7`, serial `<serial>`,
busid `3-4`) from the lab workstation, first into WSL and then into the
Hyper-V guest.

This file records a host-environment defect. It changes no code in this
repository, but it affects every workflow that shells out to `usbipd attach`,
and it is the kind of failure this tool should detect and report.

## 1. Summary

`usbipd attach` **exits 0 and prints no error** while the device is never
attached. The client claims the device on the Windows side, the guest kernel
binds it to `vhci`, and the host closes the connection about 60 ms later.

A caller that checks only the exit code concludes the attach worked. It did not.

**The cause is a device shared with `usbipd bind` but not `--force`.** A plain
bind leaves the Windows driver attached to the device. The server accepts the
import request, returns a well-formed device description, then fails to claim
the device away from that driver and closes the connection cleanly.

The fix is one command:

```powershell
usbipd bind --busid 3-4 --force
```

## 2. Environment

| Item | Value |
|---|---|
| `usbipd-win` | 5.3.0 |
| Workstation WSL | the WSL distribution, kernel 6.18 (microsoft-standard-WSL2) |
| `.wslconfig` | `networkingMode=Mirrored`, `firewall=true`, `hostAddressLoopback=true` |
| Guest | the guest, Kali, Hyper-V, `192.0.2.11` |
| Host address from the guest | `192.0.2.10`, TCP 3240 reachable |
| Device | OnePlus 6T, `2a70:4ee7`, busid `3-4` |
| Guest packages | `usbip`, `hwdata`, `vhci-hcd` loaded |

## 3. Evidence

### 3a. The command lies

```
$ usbipd attach --wsl --busid 3-4
usbipd: info: Using WSL distribution '<distro>' to attach; the device will be available in all WSL 2 distributions.
usbipd: info: Detected networking mode 'mirrored'.
usbipd: info: Using IP address 127.0.0.1 to reach the host.
$ echo $?
0
$ usbipd list | grep -i oneplus
3-4    2a70:4ee7  OnePlus    Shared        <- never reaches "Attached"
$ adb devices
List of devices attached                   <- empty
```

### 3b. Guest kernel log, every attempt

```
vhci_hcd vhci_hcd.0: pdev(0) rhport(0) sockfd(3)
vhci_hcd vhci_hcd.0: devid(196612) speed(3) speed_str(high-speed)
vhci_hcd vhci_hcd.0: Device attached
vhci_hcd: connection closed          <- about 60 ms later
vhci_hcd: stop threads
vhci_hcd: release socket
vhci_hcd: disconnect device
```

### 3c. Packet capture from the guest — this is what settled it

```
guest -> host   len 8     OP_REQ_IMPORT header
guest -> host   len 32    busid "3-4"
host  -> guest  len 8     OP_REP_IMPORT, status OK
host  -> guest  len 312   the device struct
      ... 57 ms pass, device binds to vhci ...
host  -> guest  FIN       host closes the connection cleanly
```

The TCP conversation is perfect. The handshake completes, the host returns a
full well-formed import reply with the device description, and 57 ms later it
sends a graceful FIN. **No firewall behaves this way.** A firewall does not
deliver a complete application-level reply and then hang up politely. No reset
and no dropped packet appears anywhere in the trace.

So the failure is the server deciding, after it has already answered, that it
cannot serve the device.

### 3d. Windows application event log

Two `Usbipd.ConnectedClient` entries, 88 ms apart:

```
EventId 1: Client 127.0.0.1 claimed device at 3-4 (USB\VID_2A70&PID_4EE7\<serial>).
EventId 2: Client 127.0.0.1 released device at 3-4 (USB\VID_2A70&PID_4EE7\<serial>).
```

Note that these live in the **Application** log. The `usbipd` provider log
holds only `Service started successfully` lines and is useless for this.

### 3e. The driver, before and after

Before, with a plain `usbipd bind`:

```
Get-PnpDevice -InstanceId 'USB\VID_2A70&PID_4EE7\<serial>'
Status : OK
Class  : USB
FriendlyName : <the OnePlus device>     <- a Windows driver still owns it
usbipd list ->  3-4  2a70:4ee7  OnePlus  Shared
```

After `usbipd bind --busid 3-4 --force`:

```
Status : OK
Class  : USB
FriendlyName : USBIP Shared Device      <- the stub driver owns it
usbipd list ->  3-4  2a70:4ee7  OnePlus  Shared (forced)
```

The attach from the guest succeeds from this point.

## 4. Correction — the mirrored-networking conclusion was wrong

An earlier revision of this file named **WSL mirrored networking** as the root
cause, on the strength of upstream issues
<https://github.com/dorssel/usbipd-win/issues/882> and
<https://github.com/dorssel/usbipd-win/issues/714>, which describe real
problems in that mode.

That conclusion does not survive the evidence. The **Hyper-V guest** failed in
exactly the same way, with the same 60 ms graceful close, and the Hyper-V path
never touches the WSL virtual switch or mirrored networking at all. One cause
explains both failures, and mirrored networking is not it.

**The WSL path was not retested after the force-bind.** It may well work now.
That is the open question in section 6.

**Update, 2026-12-22:** retested. It works. See the update in section 6.

The lesson is the one this lab already writes down: reason from captured
device state, not from a plausible upstream report that matches the symptom.

## 5. Hypotheses tested and rejected

Recorded so that nobody repeats them.

| Hypothesis | Test | Result |
|---|---|---|
| Hyper-V firewall blocks TCP 3240 into the WSL VM | Added a Hyper-V firewall rule allowing inbound TCP 3240 for VMCreatorId `{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}`, then re-attached | **Rejected.** Identical failure. Rule reverted. |
| A firewall anywhere in the path | Packet capture, section 3c | **Rejected.** The full application reply arrives, then a graceful FIN. |
| The host is unreachable at `127.0.0.1` in mirrored mode | Re-attached with `--host-ip 198.51.100.10` (the host's other interface, on a different segment) | **Rejected.** The event log shows the claim and release from that address too. |
| WSL mirrored networking | The Hyper-V guest, which does not use it, failed identically | **Rejected.** See section 4. |
| The guest lacks `usbip`, `hwdata` or `vhci-hcd` | Installed all three, confirmed `vhci_hcd` in `lsmod` | **Rejected.** The module binds the device, so it works. |
| udev denies access to the device node | Wrote `51-android.rules` for vendor `2a70`, confirmed `udevd` running and the user in `plugdev` | **Rejected.** No device node is ever created, so udev never runs. |
| A Windows `adb.exe` server holds the device | `Get-Process adb` and `taskkill /IM adb.exe /F` | **Rejected.** No `adb.exe` was running. |
| The device is not shared | `usbipd list` showed `Shared` throughout | **Rejected**, and this is the near miss. `Shared` is not `Shared (forced)`, and the difference is the whole defect. |

## 6. Open question

Does `usbipd attach --wsl` work on this workstation now that the device is
force-bound? The test is one command, and it would confirm or clear the
mirrored-networking suspicion for good:

```
usbipd attach --wsl --busid 3-4 ; adb devices
```

It was not run, because the phone was in use by the Hyper-V guest at the time.

**Closed, 2026-12-22:** yes. With a forced bind, `usbipd attach --wsl` works under
mirrored networking. It was measured with usbipd-win 5.3.0 and two phones, the
OnePlus 6T and a Galaxy S21 FE: `usbipd list` showed `Attached` and an adb shell
worked. This clears mirrored networking as the cause. See [WSL-ADB.md](WSL-ADB.md).

## 7. What this means for usbipd-mapper

Three items, none of them implemented yet.

1. **Exit code 0 is not proof of an attach.** Any code path that shells out to
   `usbipd attach` and trusts the exit code reports a false success. The check
   that means something is whether the device reaches state `Attached` in
   `usbipd list`, or whether it appears on the guest USB bus. A poll with a
   timeout is the correct form.

2. **`Shared` and `Shared (forced)` are different states, and the tool must
   say so.** A device in plain `Shared` state can fail every attach while
   looking correctly configured in `usbipd list`. Any readiness check that
   treats `Shared` as sufficient will pass a device that cannot be attached.
   Reporting the distinction, and suggesting `--force` when an attach fails
   against a plain `Shared` device, turns a 40-minute investigation into one
   line of output.

3. **The `usbipd` provider event log is the wrong log.** The entries that
   matter, `Usbipd.ConnectedClient` `claimed` and `released`, are in the
   **Application** log. A diagnostic that reads the provider log finds nothing
   but service-start lines and reports a false all-clear.

## 8. The route that works today

From a Hyper-V guest, with the device force-bound on the host:

```powershell
# Windows host, admin
usbipd bind --busid 3-4 --force
```

```bash
# guest
sudo usbip attach -r 192.0.2.10 -b 3-4
```

The workstation carries per-VM firewall rules for this, named
`[bbb-lab] bbb-labNN -> Host: usbipd TCP 3240`, one rule per guest.

The in-guest client has no equivalent of `--auto-attach`. A device that
re-enumerates, which any phone does when it switches USB mode, needs the
attach repeated. A retry loop in the guest is the substitute.

### The fastboot-mode gap

A force-bind cannot be prepared in advance for the phone's other USB identity.
The OnePlus presents `2a70:4ee7` in adb mode and `18d1:d00d` in fastboot mode,
which Windows treats as two different device instances on the same busid.

Binding the absent identity is refused:

```
PS> usbipd bind --hardware-id 18d1:d00d
usbipd: error: No devices found with hardware-id '18d1:d00d'.
exit=1
```

`usbipd policy list` is also empty and offers nothing here, because policy
rules govern who may attach, not what is bound.

**Update, 2026-12-22:** the existing force-bind does not carry over to the new
instance. With the phone in fastboot mode on the same busid, an attach from the
guest failed with `Device not found`. Check and bind at that moment:

```powershell
usbipd list                          # look at the OnePlus row
usbipd bind --busid 3-4 --force      # if it is not "Shared (forced)"
```

This is a fourth thing for usbipd-mapper to handle: a device that changes
hardware id mid-workflow loses whatever binding was keyed to the old identity,
and no amount of preparation avoids it. A watcher that re-applies a forced
bind on arrival at a known busid would.

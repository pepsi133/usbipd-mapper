# ADB to Android phones over USB, usbipd-win and WSL

usbipd-mapper attaches devices to Hyper-V guests over SSH. It has no WSL target. For WSL, use
`usbipd.exe attach --wsl` directly, as below.

How to read the claims:

- **[M]** Measured on one PC, 2026-11-27 to 2026-12-23: Windows 11, usbipd-win 5.3.0, WSL2 with
  `networkingMode=Mirrored`, Kali, kernel 6.18. Phones: Galaxy S21 FE (Android 16, One UI 8.0)
  and OnePlus 6T (Android 11).
- **[S]** From a source, with a link. Android source code (AOSP) can differ from the vendor's version.

## Quick procedure

In WSL, always type `usbipd.exe`. A bare `usbipd` is the Linux `usbip-utils` daemon. It fails with
`bind: 0.0.0.0:3240: Address already in use`. If `usbipd.exe` is not found, use the full path in
quotes: `"/mnt/c/Program Files/usbipd-win/usbipd.exe" list`.

1. List the devices: `usbipd.exe list`. Note the busid of the phone.
2. If the state is not `Shared (forced)` or `Attached`, bind it once, in an elevated PowerShell:
   `usbipd bind --busid <busid> --force`. Without `--force`, `attach --wsl` can exit 0 and
   attach nothing (see [the defect record](defect-wsl-mirrored-attach.md)).
3. Attach, not elevated: `usbipd.exe attach --wsl --busid <busid>`.
4. Make sure that `usbipd.exe list` shows `Attached`. Do not trust the exit code.
5. Select the adb socket: `export ADB_SERVER_SOCKET=localabstract:adb-wsl`, or install the
   [wrapper](#one-adb-server-only) once.
6. Run `adb devices`. If it shows `unauthorized`, unlock the phone and accept the prompt. Select
   "Always allow from this computer".

After a PC restart or a replug, do steps 3 to 6 again, or use the [timer](#attach-automatically).

## Four separate states

| State | Where it is stored | What ends it |
|---|---|---|
| Debugging is on | Phone | A person, or a reset of the phone |
| The key of this PC is accepted | Phone | Revoke, authorization timeout, factory reset |
| Forced bind | Windows, per phone and USB ID | `usbipd unbind` |
| Attached to WSL | Nowhere | PC restart, WSL restart, replug, phone restart, USB mode change |

adb works only when all four are true. Only the last one is lost often. Then `adb devices` is
empty [M]. This looks like "debugging is broken". It is not. Attach the phone again.

### Why a debugging toggle seems to help

A toggle resets the USB connection of the phone, like a replug
([AOSP](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/android16-release/services/usb/java/com/android/server/usb/UsbDeviceManager.java)) [S].
This can repair a USB fault, but it does not attach the phone to WSL. It ends an attach that exists.
On 2026-12-22, debugging was already on before each of three toggles, and no toggle gave a
connection. The next attach did [M].

## Symptoms

Look at `usbipd.exe list` first, then at `adb devices`. Do not toggle debugging first.

| You see | Do this |
|---|---|
| Phone not listed | Unlock the phone and replug it. Use a data cable |
| `Not shared`, `Allowed` or `Shared` | Bind it with `--force`, elevated |
| `Shared (forced)` | Attach it |
| `Attached`, adb list is empty | Restart the adb server: `pkill -x adb`, then `adb devices` with `ADB_SERVER_SOCKET` set |
| `no permissions` | Add the [udev rule](#permissions) |
| `unauthorized` | Unlock the phone and accept the prompt |
| `offline` | Restart the adb server. If it stays offline, detach and attach |

## Busid or hardware ID

- `--busid` selects a port. It is exact, but a busid can change after a PC restart
  ([MEASURED.md](MEASURED.md)) or in a different port. Read it again each time.
- `--hardware-id <VID:PID>` selects a model and a USB mode. It is easy to type. Do not use it with two
  phones of the same model.
- For a script, find the phone by its serial in `usbipd.exe state`, then attach by busid. The example
  below does this.

### The USB ID changes with the USB mode

A forced bind is stored for one phone and one USB ID
([issue 1097](https://github.com/dorssel/usbipd-win/issues/1097)) [S].

| Phone and mode | USB ID |
|---|---|
| OnePlus 6T, adb only | `2a70:4ee7` |
| OnePlus 6T, File transfer | `2a70:9012` |
| OnePlus 6T, fastboot | `18d1:d00d` |
| Galaxy S21 FE, charging only or File transfer | `04e8:6860` |

The OnePlus lost its forced bind when it changed to File transfer, on the same busid [M]. Each ID
needs its own forced bind. Bind it while the phone is in that mode: usbipd refuses an ID that is
absent [M]. In fastboot, an attach from a Hyper-V guest failed with `Device not found`, although the busid
was the same. The new ID had no bind [M, an earlier run].

## Phone settings

| Setting | Value | Reason |
|---|---|---|
| Developer options > Disable adb authorization timeout | On | Else the key expires if it is not used ([AOSP](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/android16-release/services/core/java/com/android/server/adb/AdbDebuggingManager.java)) [S] |
| Developer options > Default USB configuration | Charging only ("No data transfer") | See below |
| Samsung: Block USB connections while locked | Off | On by default from One UI 7. USB data is then blocked until you unlock the phone, if you connect it locked after a phone restart or more than 1 hour after the lock. A PC has access for 1 hour after the lock ([Samsung](https://www.samsung.com/us/support/troubleshoot/TSG10013048/)) [S] |

With File transfer as the default, the first unlock after a phone restart changes the USB mode and
drops the attach: 3 of 3 on the S21 FE. With charging only, the attach stayed: 2 of 2 [M].

The first and the third setting reduce security. A stolen PC key works with no time limit, and a
locked phone accepts USB data. Use them on test phones.

A firmware update can remove the key or reset these settings. This comes from third-party guides
and was not measured. After an update, check the settings and accept the prompt again if it appears.

### Security

- **While the phone is detached:** a forced bind stays shared. Each host that the `usbipd` firewall rule
  permits can attach the phone on TCP 3240. The default rule permits all local subnets
  ([usbipd-win README](https://github.com/dorssel/usbipd-win/blob/v5.3.0/README.md)) [S]. Restrict
  that rule to the hosts that need it.
- **While the phone is attached:** each process that can reach the adb server has a shell on the phone,
  also when the phone is locked.

## One adb server only

- Under mirrored networking, the adb server did not start on its default TCP port [M]. Use an
  abstract socket: `ADB_SERVER_SOCKET=localabstract:adb-wsl`. To set it for each
  caller that finds adb through PATH, save this as `/usr/local/bin/adb` and make it executable. Arguments,
  exit code and a value that the caller sets pass through [M]. If the real adb is not at `/usr/bin/adb`,
  write its path in the last line. That path must not be the wrapper itself, or it starts itself forever:

  ```sh
  #!/bin/sh
  export ADB_SERVER_SOCKET="${ADB_SERVER_SOCKET:-localabstract:adb-wsl}"
  exec /usr/bin/adb "$@"
  ```
- Without the wrapper, a shell without the variable starts a second server. That server cannot open a phone that the first
  one holds: `LIBUSB_ERROR_BUSY` [M].
- Use the same socket name in each shell, script and IDE.

## Permissions

The default udev rules give USB device nodes `root:root 0664`, so adb reports `no permissions`.

1. As root, save this as `/etc/udev/rules.d/99-wsl-usb.rules`:

```
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", MODE="0664", GROUP="plugdev"
```

2. Load it and add your user to the group:

```bash
sudo udevadm control --reload
sudo udevadm trigger --subsystem-match=usb
sudo usermod -aG plugdev "$USER"
```

3. In Windows, run `wsl --shutdown`. This stops all distributions. Start WSL and attach the phone again.

The rule is acceptable in WSL because WSL sees only devices that you attach.

## Attach automatically

A systemd user timer checks the phones 1 minute after WSL starts, then every 10 minutes. It needs
`jq`, systemd in WSL, and a forced bind for each phone.

1. Save this as `~/.local/bin/phone-attach`. Replace the serials. Then run
   `chmod +x ~/.local/bin/phone-attach`.

```bash
#!/bin/bash
# One pass: attach each phone below if Windows sees it and nobody holds it.
# Exit code 1: the state is not readable, or an attach was not confirmed.
SERIALS="PHONE1SERIAL PHONE2SERIAL"
USBIPD=${USBIPD:-/mnt/c/Program Files/usbipd-win/usbipd.exe}
set -o pipefail

# Prints "<busid> <client> <forced>", or nothing if the phone is absent.
find_phone() {
  timeout 15 "$USBIPD" state | tr -d '\r' | jq -r --arg s "$1" '.Devices[]
    | select(.BusId != null and (.InstanceId // "" | ascii_upcase | endswith("\\" + ($s | ascii_upcase))))
    | "\(.BusId) \(.ClientIPAddress) \(.IsForced)"'
}

rc=0
for serial in $SERIALS; do
  found=$(find_phone "$serial") || { echo "cannot read the usbipd state"; exit 1; }
  read -r busid client forced <<<"$found"
  [ -z "$busid" ] && continue             # not on USB
  [ "$client" != null ] && continue       # attached to WSL or to a VM
  if [ "$forced" != true ]; then
    echo "$serial: no forced bind for the current USB ID, skipped"
    continue
  fi
  timeout 30 "$USBIPD" attach --wsl --busid "$busid"
  # Read the state again: the exit code of attach is not proof.
  read -r _ client _ <<<"$(find_phone "$serial")"
  if [ -n "$client" ] && [ "$client" != null ]; then
    echo "$serial: attached"
  else
    echo "$serial: attach not confirmed"; rc=1
  fi
done
exit $rc
```

2. Save this as `~/.config/systemd/user/phone-attach.service`:

```ini
[Unit]
Description=Attach the Android phones to WSL (one pass)

[Service]
Type=oneshot
ExecStart=%h/.local/bin/phone-attach
# Allow 60 s for each phone, plus a margin.
TimeoutStartSec=150
```

3. Save this as `~/.config/systemd/user/phone-attach.timer`:

```ini
[Unit]
Description=Attach the Android phones to WSL every 10 minutes

[Timer]
OnStartupSec=1min
OnUnitActiveSec=10min
AccuracySec=5s

[Install]
WantedBy=timers.target
```

4. Start it:

```bash
systemctl --user daemon-reload
systemctl --user enable --now phone-attach.timer
```

| Task | Command |
|---|---|
| Attach now | `systemctl --user start phone-attach.service` |
| Read the log | `journalctl --user -u phone-attach.service` |
| Keep a phone detached | `systemctl --user disable --now phone-attach.timer` |
| Resume | `systemctl --user enable --now phone-attach.timer` |
| Remove the timer | `systemctl --user disable --now phone-attach.timer`, delete the three files, then `systemctl --user daemon-reload` |

- The timer runs only while WSL runs. Windows does not start WSL by itself. Start WSL at logon if you
  need this.
- User units start without an open shell only if lingering is on: `loginctl enable-linger`.
- Do not add `After=` with a service of `default.target` to the timer. This made an ordering cycle [M].

### Results

A longer version of this script, with the same logic, was measured on 2026-12-22 with both phones. The
short version above was tested only against a simulated `usbipd.exe`.

| Test | Result |
|---|---|
| Real cable pull, then the service started by hand | 3 of 3. adb shell after 1.9 to 3.2 s. One of them with the S21 FE locked |
| Phone restart, then the service started by hand | adb shell after 2.1 to 3.1 s, 6 of 6 |
| Both phones restarted, one start by hand | adb shell after 4.1 and 4.2 s |
| Both phones restarted and locked, timer only | Both attached in one run. S21 FE: 9 min 35 s after USB came back |

### Limits of --auto-attach

`usbipd attach --wsl --auto-attach` attaches again in seconds, but:

- It is a Windows process that must stay open, one for each phone. It ends with WSL or with the PC
  ([source](https://github.com/dorssel/usbipd-win/blob/v5.3.0/Usbipd/Wsl.cs)) [S].
- `--hardware-id` becomes a busid once, at the start. A phone in a different port is not followed. A
  different shared device in the old port is attached
  ([issue 619](https://github.com/dorssel/usbipd-win/issues/619)) [S].

## Windows adb and VMs

A phone has one owner at a time: Windows, WSL or one VM.

- **Windows adb cannot use a phone with a forced bind**, also when the phone is detached. The usbipd
  driver replaces the Windows driver.
- **To give the phone back to Windows** (not tested):
  1. Stop the timer: `systemctl --user disable --now phone-attach.timer`.
  2. For each USB ID that you bound, run `usbipd unbind --hardware-id <VID:PID>` in an elevated
     PowerShell. This also unbinds other phones with that ID.
  3. Replug the phone. Restart Windows if usbipd asks for it.
  4. Accept the prompt on the phone if it appears. Windows adb has its own key.
- **To give the phone to a VM:** stop the timer. Detach the phone from WSL. Then attach it from the VM.
  The forced bind can stay. If the timer runs, it can take the phone back when the VM releases it.

## Traps

- A busid-keyed policy stays on the port after a reboot renumbers the bus. Then a different
  device can show `Allowed` through it. `usbipd-mapper doctor` reports this as drift.

## Not proven

- Recovery by the timer after a WSL restart without a PC restart. After one real PC restart, the timer
  attached both phones 67 seconds after WSL started, and one had a new busid (2026-12-23) [M].
- A full day of idle time. The longest measured attach without a person was 88 minutes.
- That a lost attach caused each earlier failure. The logs cover only some days.
- The effect of a firmware update on the key and the settings.
- Fastboot from WSL. It was used only from a Hyper-V guest.
- Other phones, other Android versions and NAT networking.

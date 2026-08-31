# Security

## Threat model, plainly

This tool orchestrates USB passthrough from a Windows host to Hyper-V Linux
guests. It treats **the guest as less trusted than the host** — a guest is
somewhere you might run untrusted or exploratory code, and the host is not.
Everything below follows from that one asymmetry.

## What the protected denylist actually protects

A built-in list of `vid_pid`s — a mouse/keyboard receiver, a UPS, the NIC
carrying guest network traffic — can never be enrolled or attached by this
tool. **There is no command-line flag, environment variable, or config-free
way to bypass it.** The only way to change it is an explicit edit to
`config.toml`'s `[[protect]]` table. It's enforced at both mutation entry
points that could expose a device — `enroll` and `attach` — not just one,
because an already-`Allowed` device skips `enroll`'s own check on the way
through `attach`, and a denylist checked only at `enroll` is one a stale
policy or a bus renumber walks straight around.

**This is a host-side control, full stop.** It governs whether *this tool*,
run *on the host*, will hand a device to a guest. It is not, and cannot be,
a guest-side control:

- The guest client (`usbipd-mapper` run inside the guest) does **not**
  enforce the denylist. It may report an action on a protected device as
  unavailable, using its own synced copy of the config — a fast, friendly
  refusal for a script or an agent running there — but that's UX, not
  security. A guest that skips this tool entirely and runs raw `usbip
  attach -r <host> -b <busid>` itself is not stopped by anything this
  project ships.
- **Any host on the guest's network with reach to `usbipd`'s TCP `3240`
  can attach any device that is already `Shared`.** That's `usbipd-win`'s
  own behaviour, unrelated to this tool, and this tool changes nothing
  about it. The denylist's actual teeth are entirely upstream of that: it
  decides whether a device becomes `Shared`/`Allowed` in the first place.
  Once a device is `Shared`, this tool's own protections have already done
  everything they're going to do.

**Practical implication:** if a device must never be reachable from a guest
under any circumstance, the answer is to never `usbipd bind`/`enroll` it at
all — not to trust a config file the guest itself might, in some future
version, be able to influence. Nothing in this build gives the guest any
write path to the host's `config.toml`; `sync` is one-directional,
host→guest, and the guest side of it only ever reads.

## The enrollment-identity check is a security control, not just drift reporting

AutoBind policies are keyed on a socket (busid), not a device, and a reboot
can renumber the bus underneath one (`docs/MEASURED.md`). Left unchecked,
that means a device nobody explicitly chose can become guest-reachable with
no elevation prompt at all, the moment it happens to land on a socket an old
policy still covers. `attach` refuses this outright, with no override —
see the README for the full story. `doctor` surfaces the same drift
proactively, before `attach` is ever run.

## What an attacker who already has code execution on the guest can and cannot do

**Can:**

- Attach any device the host has already made `Shared` (via `usbipd
  bind`/`policy add`, by this tool or otherwise), by talking directly to
  the host's `usbipd` on TCP `3240` — with or without this tool.
- See the device names and `vid_pid`/`serial` matches this tool has synced
  to the guest's read-only `cache.json` (`sync`) — names and device
  identifiers, deliberately never anything from `LOCAL.md` and never an SSH
  private key (`sync`'s payload is built only from `config.toml` and
  `vm.host_ip` — see `commands/sync.py`).
- Run the guest-side `usbipd-mapper` client's own commands, which never
  need elevation on the guest and never touch the host's `config.toml`.

**Cannot, as a result of anything this tool does:**

- Bind a device the host has not already made `Shared`/`Allowed`. That
  decision is made on the host, by an elevated `enroll`, gated by the
  protected denylist and the enrollment-identity check — nothing on the
  guest can trigger it.
- Modify the host's `config.toml`, `state.json`, or its protected-device
  list. The host→guest direction is fixed (`docs/MEASURED.md` "The
  constraint the whole design rests on") and `sync` never reads anything
  back from the guest.
- Obtain the SSH private key this tool uses to reach the guest — it lives
  only on the host and is never transmitted anywhere, including in `sync`'s
  payload.

## Guest-side privilege

The guest-side `usbip attach`/`detach`/`port` calls need root, granted via a
narrow `sudoers.d` rule pinned to the literal path `/usr/sbin/usbip` (not
whatever `PATH` resolves), provisioned out of band — this repo doesn't ship
or manage it. `usbipd-mapper doctor`, run in the guest, checks that the
grant exists and is usable, and reports plainly if it isn't. This grant is
scoped to exactly those three subcommands; anyone who can already run
arbitrary code as the guest user could presumably attach devices that are
already `Shared` regardless of whether this specific `sudoers.d` rule
exists, per the point above.

## Reporting a vulnerability

Open an issue in this repository describing the problem. If it's something
that shouldn't be public before a fix lands, say so in the issue and a
maintainer will follow up privately. There is no bug bounty; this is a
personal-scale tool, not a service with an SLA — but a real report will get
a real look.

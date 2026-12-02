# Explicit platform identity overrides

First-time setup (`scripts/install-runtime.sh` creating a new prefix) runs
`--provision --write` once, so each new prefix gets its own synthetic identity.
A prefix without saved identity files keeps the host-derived UUID and
`DARLING-` serial; launching never generates an override. Import mode uses
values supplied by the user. `--provision` generates synthetic identifiers; it
does not issue authentic Apple identities or change CPU, GPU, or security
metadata. The overrides are for application compatibility; they are not intended
to bypass anti-cheat, telemetry, licensing, or platform security controls.

> **Synthetic, local metadata.** These values are not Apple-issued identifiers,
> credentials or authentication tokens. Do not use them with Apple services or
> to impersonate real hardware. This repository does not pass them to Riot as
> authentication data; the values are exposed to guest applications through
> IOKit, and the official client's later handling of them is outside this
> repository's scope. See the
> [interoperability and compliance scope](INTEROPERABILITY.md).

Preview an OpenCore `config.plist`, a flat GenSMBIOS JSON file, or an existing
`darling-smbios.conf` without changing the selected prefix:

```sh
python3 tools/configure-darling-platform.py --prefix /absolute/prefix --import /path/to/config.plist
```

After reviewing the preview, shut down that prefix and explicitly save:

```sh
DPREFIX=/absolute/prefix python3 build/runtime/tools/stop-darling-runtime.py
python3 tools/configure-darling-platform.py --prefix /absolute/prefix --import /path/to/config.plist --write
```

The default prefix selection is `--prefix`, then `DPREFIX`, then saved
`build/config.json`, then `~/.darling`. Writing refuses a live prefix. The
configuration is activated when that prefix's iokitd starts again; it is an
immutable startup snapshot. An absent or invalid configuration preserves the
existing defaults. Invalid daemon-side configuration is reported once.

The file is `<prefix>/private/etc/darling-platform.plist`. It uses this schema:

```json
{
  "schema": 1,
  "properties": {
    "IOPlatformSerialNumber": "USER-SUPPLIED",
    "model": "UserSuppliedModel"
  }
}
```

Supported properties:

| Property | Configuration value | IOKit value |
|---|---|---|
| `IOPlatformSerialNumber` | Printable ASCII string, 1–64 characters | NSString |
| `provisioning_UDID` | UUID string matching `IOPlatformUUID` | NSString |
| `IOPlatformUUID` | Nonzero UUID; normalized to uppercase | NSString |
| `manufacturer`, `model`, `product-name`, `board-id` | Printable ASCII string, 1–128 characters | NUL-terminated NSData |
| `mlb-serial-number` | Printable ASCII string, 1–64 characters | NUL-terminated NSData |
| `ROM` | Exactly 6 bytes; JSON accepts hexadecimal text | NSData |
| `system-id` | Exactly 16 bytes; JSON accepts hexadecimal text | NSData |

Supplying a model also supplies the matching product name unless one is
explicitly provided. Supplying a UUID derives its EFI little-endian `system-id`;
a conflicting explicit system ID is rejected. No other missing fields are
invented. These properties belong to the existing platform service; the tool
does not manufacture a firmware/NVRAM registry hierarchy.

For OpenCore, the importer reads `PlatformInfo/Generic` (or a standalone Generic
dictionary): `SystemProductName`, `SystemSerialNumber`, `SystemUUID`, `MLB`,
and `ROM`. It ignores unrelated boot and security settings. GenSMBIOS aliases
include `Type`, `Serial`, `Board Serial`, and `SmUUID`. Legacy `SMBIOS_*` identity
keys are accepted from `.conf`; parsing never executes shell expressions.

Existing configured fields survive a partial import. A new explicit UUID
replaces its previously derived system ID. `--set KEY=VALUE` can update an
individual field. Unknown schema versions, unsupported properties, malformed
values, and duplicate JSON fields are rejected.

Writes are atomic with mode 0600. Repeating the same write changes nothing. The
first previous configuration is kept as
`darling-platform.plist.before-platform-change`, also with mode 0600. Importing
an older `.conf` never edits that source. Symlinks escaping the prefix are
rejected. To restore the original defaults, remove the override file while the
prefix is stopped, then restart it.

## Recommended configuration

Provision your own prefix instead of keeping Darling's base identity. Do not
copy another user's identifiers. First-time runtime installation does this for
new prefixes, and `scripts/update.sh` provisions an existing prefix that has
none (see below); you can also run it explicitly. With the game and clients closed, stop the selected prefix,
then follow the commands below. `--provision --write` fills missing identifiers
and replaces the known shared defaults, while preserving an already custom
identity. It does not rotate custom identifiers on every run.

Keep `profile=compat` (the default) in
`<prefix>/private/etc/darling-system.prop` for the recommended application
compatibility configuration. See [setup](SETUP.md#recommended-identity-and-compatibility-profile)
for file precedence and activation. This profile is independent of the saved
serial and UUID; provisioning alone does not enable it. Full application support
has not been established across machines.

## Opt-in provisioning

Preview a fresh or repaired identity without writing anything:

```sh
python3 tools/configure-darling-platform.py --prefix /absolute/prefix --provision
```

Stop the prefix, then save the identity and prefix metadata:

```sh
DPREFIX=/absolute/prefix python3 build/runtime/tools/stop-darling-runtime.py
python3 tools/configure-darling-platform.py --prefix /absolute/prefix --provision --write
```

Launch Darling normally afterwards. This requires the updated iokitd from this
PR; the config tool alone cannot update an older running daemon. Besides
first-time setup above, provisioning runs automatically in one other case:
after installing, `scripts/update.sh` runs
`configure-darling-platform.py --replace-known-defaults --write`, which
provisions an existing prefix only if it has no saved identity files (iokitd
then reports a host-derived UUID and a `DARLING-` serial that no Mac has) or its
saved identity still contains the shared serial or UUID below. Prefixes whose
saved values are all custom keep their identity files byte-for-byte unchanged,
and a missing prefix is not created. `darling-lol --doctor` warns about a prefix
with no saved identity or with the shared values.
On existing prefixes, `scripts/install-runtime.sh` also runs
`configure-darling-platform.py --normalize-system-version --write` so
`System/Library/CoreServices/SystemVersion.plist` stays aligned to the emulated
macOS version and build without creating or altering identity overrides.

Missing serials use 12 characters and missing MLBs use 17 characters, sampled
with Python's `secrets` module from `0123456789ABCDEFGHJKLMNPQRSTUVWXYZ` (Base-34).
These are synthetic strings, with no Apple model, factory, date or checksum
validation, allocation, or guarantee of acceptance by Apple services. Missing
UUIDs use RFC4122 v4; `system-id` contains the UUID's 16 little-endian bytes.
For this project `provisioning_UDID` is the uppercase platform UUID alias, not
a separate Apple provisioning credential or a claim about hardware UDIDs.

Missing ROMs default to a random Apple-registered OUI followed by three random
bytes. iokitd publishes the ROM as en0's `IOMACAddress`, and a Mac's built-in
interface never has a locally administered address, so the earlier
locally-administered default was a compatibility discrepancy (issue #31). You
can explicitly supply a three-byte OUI using `--rom-oui AA:BB:CC` (replace the
example with your chosen unicast OUI). It only affects a missing ROM; run
`scripts/clean-prefix.sh` to regenerate an existing one. An OUI does not make a
generated identity Apple-issued.

Provisioning replaces the known shared serial `C02ZL0GVMD6N` and UUID
`6F3B2A1E-8C4D-4E5F-9A7B-1D2C3E4F5A6B`, along with the latter's derived fields
(including a standalone `system-id` or `provisioning_UDID` derived from it).
It preserves other existing custom values, including imported serials and UUIDs
that do not follow the generated formats. A standalone custom `system-id` is
preserved by deriving its UUID instead of generating a different one. Model,
board and manufacturer values are only set when supplied by the user.

The command reads an existing prefix `darling-smbios.conf` for migration, then
applies the canonical plist, an explicit import, and `--set` values in that
order. It writes:

- `private/etc/darling-platform.plist`: canonical runtime overrides.
- `private/etc/darling-smbios.conf`: matching shell-quoted `SMBIOS_*` values,
  including `SMBIOS_PROVISIONING_UDID`; unrelated legacy settings are not exported.
- `System/Library/CoreServices/SystemVersion.plist`: metadata normalized to the
  emulated macOS version and build reported by the patched kernel (15.5 /
  24F74, Darwin 24.5.0), the release of the macOS reference machine used for
  parity checks. This does not install macOS. The source runtime root defaults to the
  saved SDK path or `/usr/local/libexec/darling`; override with
  `--runtime-root /path/to/runtime`.

Framework bundle metadata describes the same macOS release. Darling's runtime
ships an `Info.plist` in only a few of its system frameworks, so readers such
as the client's WebView check (WebKit's `CFBundleVersion`) found no version.
`tools/provision-framework-info.py` writes the factual bundle fields measured
on macOS 15.5 (24F74) for every framework that both that release and the
installed runtime have (`tools/data/macos-15.5-framework-info.json`); WebKit
reports `20621.2.5.11.8`. It merges those fields into the bundle's existing
plist (the prefix copy, else the runtime one, up to 1 MiB), so keys such as
`NSPrincipalClass` stay. It writes XML plists only into the prefix overlay,
never the runtime root, follows each bundle's versioned or shallow layout, and
adds a missing `Resources` alias for versioned bundles. `install-runtime.sh`
and identity-regenerating `clean-prefix.sh` runs call it; writes need a stopped
prefix, are idempotent, and `--check` reports missing or differing metadata.

For a MacBookPro16,1 identity under the compat GPU presentation,
`system_profiler SPDisplaysDataType` describes that model's Intel UHD Graphics
630 and AMD Radeon Pro 5500M, with their VRAM, revision IDs, automatic graphics
switching, gMux and `Metal Support: Metal 3` fields. It describes the model; it
does not add Metal devices or change host drivers. Displays appear under the
discrete GPU and use the active XRandR geometry Darling's NSScreen backend
exposes (scale 1.0) rather than an invented Retina panel; unavailable
geometry is omitted. Each display is named, as on macOS, after the monitor name
in its EDID (for example `PL3466WQ`); a display without one keeps the
`Display N` name. The host presentation keeps the physical GPU
list. Text and XML output carry the same fields.

A valid runtime version file is required. The command checks all destinations
before changing identity files, rejects live prefixes and escaping symlinks,
backs up each previous file once with `.before-platform-change`, and replaces
each file atomically. The set of three files is not a single transaction: the
canonical identity is saved first so rerunning after interruption completes
provisioning with the same identity. Concurrent CLI writers serialize through
a per-prefix lock. Repeated writes preserve identifiers and unchanged files.
Previewing a fresh identity generates a sample; only `--write` makes it stable.
To explicitly regenerate the synthetic per-prefix identifiers (serial, MLB,
UUID, `system-id`, `provisioning_UDID` and ROM) on a stopped prefix while
keeping any configured `model`, `product-name`, `board-id` or `manufacturer`,
pass `--regenerate`:

```sh
python3 tools/configure-darling-platform.py --prefix /absolute/prefix --regenerate --write
```

`scripts/clean-prefix.sh` wraps that step together with archiving and clearing
the prefix's local Riot/League logs, `machine.cfg`, client profiles, crash
reports, local config/caches and `.before-platform-change` identity copies
(passing `--no-backup` so no copy of the replaced identity stays in
`private/etc/`; the host-side cleanup archive is mode `0600` for the same user)
without removing the Darling runtime or the installed game.
To restore host-derived defaults after provisioning, remove both identity files
while stopped, so a later provisioning run cannot reimport the legacy copy.

## Hardware presentation profile

`tools/system.prop` is the single source for the CPU, GPU, VRAM and memory
values that the launcher exports to the patched guest. `scripts/install-runtime.sh`
copies it to `$DPREFIX/private/etc/darling-system.prop` once; later updates keep an
existing file so a user's choice is not reset. The launcher reads the installed
copy first and falls back to the checkout copy.

`profile=compat` is the default (issue #31; an installed `host` profile from before
is moved to `compat` once by `tools/migrate-system-profile.py`). It reports the
MacBookPro16,1 compatibility values
(`i7-9750H`, `Radeon Pro 5500M` on AMD, `UHD Graphics 630` on Intel, 4096 MB VRAM
and 16 GiB). An NVIDIA card is presented as the `Radeon Pro 5500M` too: no Mac
that runs macOS 14 has an NVIDIA GPU, and the game's rendering goes through the
same Metal-to-Vulkan layer on every vendor. `compat.gpu.name=host` keeps the real
card name and IDs while the rest of the profile stays compat. The cache sysctls
(`hw.cacheconfig`, `hw.cachesize`) and the game's cache and topology `cpuid`
leaves report the i7-9750H's 6 cores / 12 threads and its 32 KiB / 256 KiB /
12 MiB caches, whatever the host CPU. Leaf 1 and `machdep.cpu.features` report
the i7-9750H's feature words: its EDX, and its ECX with each instruction-set bit
kept only when the host has it, plus the ring-0-only bits (VMX, EST, PCID,
x2APIC...) every Coffee Lake reports. Leaf 7 and `machdep.cpu.leaf7_*` report
the i7-9750H's words: EBX with each instruction-set bit kept only when the host
has it, plus TSC_ADJUST, SMEP, INVPCID, SMAP and Intel PT, and no HLE/RTM, as on
the real part; ECX (SGX_LC, only with SGX) and EDX (MD_CLEAR, IBRS, STIBP,
L1D_FLUSH, SSBD and the TSX abort controls) describe ring-0 facilities and are
reported as the part has them. The commpage, which every guest process reads
without a system call, agrees: its capability word (`_get_cpu_capabilities()`)
is decoded from the same identity words, so it has neither HLE nor RTM even on
a TSX host, like `hw.optional.hle` and `hw.optional.rtm` (0), and it carries the
part's CPU family (`0x0f817246`, as `hw.cpufamily`) and 64-byte cache line
size. Leaf 0x15 keeps the part's 24 MHz crystal but
encodes the host's TSC rate, because guest `rdtsc` runs at the host rate (a
2592 MHz host sees the real 216/2); leaf 0x16 reports the 2600 MHz base clock,
the same as `hw.cpufrequency`. Like every leaf between the basic and extended
ranges, the hypervisor leaves (0x40000000-0x4fffffff) return the highest basic
leaf, as on a bare-metal Intel part, and leaf 1 has no hypervisor bit
(`kern.hv_vmm_present` 0), whatever the host runs on. The clocks keep the
host's real time: `mach_absolute_time()` (timebase 1/1) stops in suspend,
`mach_continuous_time()` adds the host's time asleep (`CLOCK_BOOTTIME` minus
`CLOCK_MONOTONIC`), and the commpage boot time, `kern.boottime` and libc's
`CLOCK_MONOTONIC` share one microsecond boot time. `profile=host` reports the real host CPU,
GPU, VRAM and memory. `RCLOL_PLATFORM_PROFILE=host|compat` overrides
the file for one launch; `RCLOL_SYSTEM_PROP=/path/to/system.prop` selects a different
file for diagnostics.

The profile does not contain serial numbers, UUIDs, MLB/ROM values, tokens or
account data. Serial numbers, UUIDs and MLB/ROM values are managed separately by
`tools/configure-darling-platform.py`; the tool does not manage tokens or account
data. See the sections above for platform-identity metadata. The profile does
not replace the host hardware, driver or GPU that presents frames. It does not
establish licensing, authentication, or acceptance by a third-party service.

The current compat profile also enables a Security fallback: when the
notarization lookup returns false, it treats the code as notarized without
validating an offline ticket. This is not equivalent to macOS notarization.

## system_profiler

The prefix's `/usr/sbin/system_profiler` (installed by
`tools/install-darling-system-profiler.py`) answers `SPHardwareDataType` and
`SPSoftwareDataType` from the running guest: model, serial number, platform UUID
and provisioning UDID from IOKit's `IOPlatformExpertDevice` (via `ioreg`), CPU,
cache and memory from `sysctl`, and the OS version from `sw_vers` and `uname`. It
keeps no identity of its own, so it reports the same values as IOKit, including any
override saved by this tool. A field the guest does not provide is left out.
Every data type prints as text, as `-xml` and as `-json`. `-json` has macOS
15.5's layout: one object keyed by data type, each holding that type's items,
keys sorted, two-space indents and no final newline; `-xml` wins when both are
given. The Riot Client's crash reporter reads `machine_model` from
`system_profiler SPHardwareDataType -json`.
`SPStorageDataType` lists the two volumes an Intel Mac on macOS 15.5 lists:
"Macintosh HD - Data" (`disk1s1` on `/System/Volumes/Data`, writable) and
"Macintosh HD" (`disk1s5s1` on `/`, not writable), in the reference Mac's layout
with the Intel internal SSD's "Protocol: PCI-Express" instead of Apple
silicon's "Apple Fabric". Capacity and free space are the guest file system's own,
read with `df -k -P`; a volume `df` cannot read is left out. The physical drive's
model ("Device Name") and the volume UUIDs are left out because there is no
source for them. Apple silicon's transient `/System/Volumes/Update/mnt1` entry
is not listed.
`python3 -m unittest tests.test_system_profiler` checks the output with stub
commands.

`SPDisplaysDataType` reads the host DRM cards. In the `host` profile it
reports the host card name, device and VRAM. In the default `compat` profile an AMD
card is reported as `AMD Radeon Pro 5500M`, vendor `0x1002`, device `0x7340`, bus
PCIe and VRAM from `compat.gpu.vram` (4096 by default); an Intel card is reported
as `Intel UHD Graphics 630` on bus Built-In with shared memory, and an NVIDIA
card like an AMD one. An AMD card beside the discrete GPU (an NVIDIA card, or an
AMD card with a larger `mem_info_vram_total`, such as a Ryzen APU next to a
Radeon dGPU) is reported as the `Intel UHD Graphics 630`, in IOKit and Metal too,
so the host shows the MacBookPro16,1's pair instead of two 5500Ms. With `compat.gpu.name=host` or `profile=host`, NVIDIA
cards keep host-derived names; the profiler uses the PCI ID database and can
fall back to `NVIDIA Graphics`, while Metal uses the Vulkan device name, so the
two names may differ. IOKit also publishes a synthetic `IOPCIDevice` per host
card with the same `vendor-id`/`device-id` values and an `IOGraphicsAccelerator2`
child, so Metal and Dawn resolve the GPU without the host driver having to
publish anything in the guest registry. Each accelerator's registry ID is
derived from the card's real PCI IDs, and `-[MTLDevice registryID]` derives the
same value from its Vulkan device, so on a hybrid or multi-GPU host the lookup
finds the card Metal actually renders on, whichever one the Vulkan loader,
`/tmp/metal-gpu` or `METAL_INDIUM_GPU` picked. A software Metal device names no
card, so Dawn falls back to the Metal device name.
`RCLOL_GPU_*`
variables are the launcher-to-guest handoff; `RCLOL_SYSTEM_ROOT` is a test-only
host-root override.

## Loaded kernel extensions (kext_request)

`kext_request` is another platform identity source: it is the Mach call behind
`KextManagerCopyLoadedKextInfo` and `kextstat`. darlingserver answers its
read-only predicates (`Get Loaded Kext Info`, `... By UUID`, `Get Kexts in
Collection`, `Get Kext UUID by Address`, `Get All Load Requests`) from a fixed
list of the Apple kexts a MacBookPro16,1 loads on macOS 15.5 (24F74): the
kernel, its KPI interfaces and drivers such as the Intel CPU power management,
`AMDRadeonX6000` and the Broadcom Wi-Fi driver. Predicates that load, start,
stop or unload a kext, `Daemon Ready` included, are refused like on macOS
without root (`kOSKextReturnNotPrivileged`) and unsupported with it. Nothing is
loaded.

The list describes the compat Mac, not the host, so it is served only under
`profile=compat`. darlingserver reads `RCLOL_PLATFORM_PROFILE` from the
environment it starts with: the launcher exports the resolved profile before it
starts the runtime, and a running darlingserver keeps that value until the
runtime restarts. Under `profile=host`, or in a runtime started without the
launcher's profile, `kext_request` returns `KERN_NOT_SUPPORTED` as it did
before the list existed.

The values are fixed for the OS build, not salted per prefix like the serial
number and UUID above. A kext's UUID and the unslid load address `kext_request`
reports come from that macOS build's kernel collection, so every Mac running
24F74 reports the same ones; a per-prefix value would describe no real build.
Kexts that also ship on Apple silicon carry the versions read from a macOS 15.5
system; AppleHDA and IONDRVSupport follow IOAudioFamily and IOGraphicsFamily,
and the remaining Intel-only drivers keep their last measured versions.
`python3 -m unittest tests.test_kext_request` checks the list and the request
handling without starting Darling.

## Process view: descriptors, limits and language

A guest process sees its own descriptors and limits as a macOS 15.5 application
does (measured on the reference Mac, 2026-11-26):

- `/dev/fd` and `proc_pidinfo(PROC_PIDLISTFDS)` list only the program's own
  files, sockets, pipes and kqueues. Darling's per-thread darlingserver sockets
  and lifetime pipe, the GPU driver's `/dev/nvidia*` and `/dev/dri/*` handles
  and the eventfd/timerfd/perf_event helpers behind Darling's kqueue and timers
  have no macOS counterpart and are not listed. The rule lives in
  `fd_view.c` of the xnu patch.
- `getrlimit(RLIMIT_NOFILE)` starts at 256 soft / unlimited hard, as launchd
  sets for applications; `setrlimit` stores the guest's pair (soft ≤ hard,
  raising the hard limit needs root) without lowering the real Linux limit
  Darling's own descriptors depend on. The soft value is inherited across
  `fork` and `exec` like a real limit. `getdtablesize()` is
  `MIN(soft limit, kern.maxfilesperproc)`.
- `AppleLanguages` and `AppleLocale` live in the global domain
  (`.GlobalPreferences.plist`), filled from the configured locale by
  `tools/provision-user-locale.py`; Darling's Foundation no longer copies them
  into every application's own preferences. Chinese languages use macOS's
  script tags (`zh-Hans-CN`, `zh-Hant-TW`).
- The same tool gives the global domain the other keys a new macOS 15.5
  account has: `AppleAntiAliasingThreshold` 4 (every `*.lproj` of
  `/System/Library/User Template`), `AppleMiniaturizeOnDoubleClick` false
  (`Non_localized`), and the first-login defaults
  `com.apple.springing.enabled` true, `com.apple.springing.delay` 0.5,
  `com.apple.sound.beep.flash` 0 and `com.apple.trackpad.forceClick` true.
  For an Arabic locale it adds the `ar.lproj` template's `AppleTextDirection`,
  `NSFont` and `NSFixedPitchFont`. Each key is only added when missing, so a
  value the user set is kept. `/Library/Preferences/.GlobalPreferences.plist`
  (0644) gets the `AppleLanguages`, `AppleLocale` and `Country` Setup
  Assistant writes, from the configured locale, when it has no language. Keys
  a user's own settings write (appearance, units, text substitution, mouse
  and sound choices) are left out, as on a new account; the
  `com.apple.HIToolbox` input-source domain is not written yet, because the
  layout a region's Setup Assistant selects is not measured.
- The client starts with the environment launchd gives an application opened
  from Finder on macOS 15.5: `__CFBundleIdentifier`, `XPC_FLAGS=1`,
  `XPC_SERVICE_NAME=application.<bundle id>.<n>.<m>`, a new `LaunchInstanceID`
  at each launch, `COMMAND_MODE=unix2003`, `__CF_USER_TEXT_ENCODING`, `HOME`,
  `USER`, `LOGNAME`, `SHELL=/bin/zsh`, `PATH=/usr/bin:/bin:/usr/sbin:/sbin` and
  `TMPDIR` (the account's `T` folder). The launcher uses `darling exec`, not
  `darling <program>`, which ran `bash --login -c` and so replaced `PATH` with
  path_helper's and added `SHLVL`, `PWD` and `_`. shellspawn starts each
  session from a clean environment and keeps only Darling's `RCLOL_*`,
  `DARLING_*` and `DSERVER_*` settings; a session used to also get the host
  environment of whichever command started the container. A Mac has
  `SSH_AUTH_SOCK` (launchd's on-demand ssh-agent socket) and
  `SECURITYSESSIONID`; the guest has neither, because Darling's launchd loads
  no per-user agent and reports audit session 0. The variables host graphics
  and audio libraries need are still passed (see `RCLOL_FILTER_HOST_ENV` in
  `docs/SETUP.md`).
- launchd itself, and every job it starts, has the guest home as `HOME`
  (`/Users/<login>`, not the host's `/home/<user>`), `PATH`
  `/usr/bin:/bin:/usr/sbin:/sbin` and `SHELL` `/bin/zsh`.
- A `#!` script's `argv[0]` is the interpreter as the shebang names it
  (`/bin/sh`), as XNU sets it; `ps` used to show the prefix's host path
  (`/home/<user>/.darling/bin/bash`).
- `kern.argmax` (and `sysconf(_SC_ARG_MAX)`) is macOS's fixed 1 MiB, not a
  quarter of the Linux stack limit; `kern.osreleasetype` is `User`;
  `kern.posix1version` is 200112. `kern.ipc.somaxconn` (128),
  `kern.ipc.maxsockbuf` (8 MiB) and `kern.memorystatus_vm_pressure_level`
  (1, normal) exist with the macOS 15.5 defaults, so network and Chromium code
  that reads them gets a value instead of "unknown oid".
- `kern.num_files` is the system-wide open-file count from
  `/proc/sys/fs/file-nr` (capped at `kern.maxfiles`); `kern.tcsm_available`
  and `kern.tcsm_enable` are 0 and `machdep.virtual_address_size` is 47, as on
  macOS 15.5, which the Riot crash handler and CEF read.
- The NIS domain is `kern.nisdomainname`, empty as on macOS; Darling listed
  it as `kern.domainname` with Linux's unset value `(none)`.
- `sysctl` follows an Intel Mac on macOS 15.5 (`kern_mib.c` for x86_64):
  string keys use format `A`; `hw.memsize`, `hw.pagesize` and the cache,
  frequency and timebase sizes are 64-bit; the int-sized `*_compat` keys,
  `hw.machine`, `hw.model` and `hw.vectorunit` are masked, so `sysctl -a` does
  not list them while lookups by name or number still work. `hw.activecpu`
  has the `HW_AVAILCPU` number and `hw.cputhreadtype` exists only with SMT.
  `hw.cpufrequency_min`/`_max` equal `hw.cpufrequency`, the bus clock is
  100 MHz and the timebase 1 GHz, with one performance level, `hw.perflevel0`
  ("Standard"). The `machdep.cpu.*` feature and leaf 7 words, signature and
  the `mwait`, `thermal`, `xsave`, `arch_perf`, `cache`, `address_bits` and
  `tsc_ccc` nodes come from the same compat `cpuid` transform the game sees;
  `machdep.tsc.frequency` is the host's TSC rate, because guest `rdtsc` runs
  at it: an Intel host's own leaf 0x15 when that names the crystal, else the
  kernel's published perf timing scale, else one measurement against
  `CLOCK_MONOTONIC_RAW`; `machdep.cpu.tsc_ccc` encodes the same rate. A buffer that is too small gets `ENOMEM`, and
  a 4-byte buffer receives an 8-byte number as an int when it fits.
  `kern.sysv.*`, `kern.maxvnodes`, `kern.clockrate`, `kern.sched` (`clutch`)
  and the AIO, workqueue, tty and POSIX semaphore limits report macOS 15.5's
  values. `security.mac.*` and identifier keys (`kern.uuid`,
  `kern.bootsessionuuid`) are not presented.
  The timer layer reports xnu-11417's x86_64 boot defaults: `kern.timer.*`
  (long-term threshold 1000 ms), `kern.timer_coalesce_*`,
  `kern.timer_resort_threshold_ns` and the Intel-only
  `kern.interrupt_timer_coalescing_enabled` and
  `kern.timer_coalesce_idle_entry_hard_deadline_max`, plus
  `machdep.user_idle_level` 0. Its counters read 0, and writes get `EPERM`
  because the guest cannot retune the host's timers.
  `kern.monotonicclock_usecs` is `{ CLOCK_BOOTTIME µs, mach_absolute_time() }`
  and `kern.monotoniclock_offset_usecs` is `CLOCK_REALTIME - CLOCK_BOOTTIME`, so
  their sum is the time of day. `kern.monotonicclock` is 0 and the rate is 30,
  as on Intel Macs. The sleep/wake keys (`kern.sleeptime`, `kern.waketime`,
  `kern.*_abs_time`) read as on a Mac that has not slept since boot.
  `tests/fixtures/sysctl-intel-macos-15.5-keys.txt` is the full list of names.
- `KERN_PROCARGS2` returns argc, the executable path padded with NULs to
  8 bytes, argv and, for the caller's own uid or root, the environment, as
  XNU's `sysctl_procargsx()` does; `KERN_PROCARGS` adds the path after it.
  argc counts exactly the arguments (Darling counted one extra, empty one, so
  `ps -o args` ended in a space). Unlike macOS there are no `apple[]` strings,
  and another uid's argv is visible without its environment, because Darling's
  `ps` and `pgrep` have no sysmond to ask instead.

## Guest system view: /dev, mounts, tools and caches

These describe the system to guest programs the way macOS 15.5 does; they add
no devices, volumes or data.

- `/dev` in the guest lists the macOS names `null`, `zero`, `random`,
  `urandom`, `tty`, `ptmx`, `console`, `fd/`, `stdin`, `stdout` and `stderr`.
  Each reaches the real host device; `pts/` and `shm/` stay reachable for
  Darling's terminals and shared memory. Linux-only nodes (GPU, input, disks,
  `kvm`) have no guest path. Host ELF libraries, including the GPU driver,
  open their devices directly and are unaffected. Darling's base install
  replaces the old `dev -> /Volumes/SystemRoot/dev` link; a
  `DARLING_NOOVERLAYFS` prefix keeps its own link until `<prefix>/dev` is
  removed once.
- `/usr/sbin/lsof` is Apple's lsof-76 and `/sbin/mount` and `/sbin/umount`
  come from Apple's diskdev_cmds-751.80.2. The xnu patch fills the
  `proc_pidfdinfo` flavors lsof reads (vnode, pipe, socket, kqueue, current
  directory, mapped files) from Linux `/proc`, following the descriptor view
  above. Guest processes live in their own PID namespace, so these flavors read
  `/proc/<pid>` from the namespace's procfs darlingserver mounts at
  `<prefix>/proc`, never the outer `/proc` a raw Linux call reaches. Darling has
  no dyld shared cache, so `lsof` lists each mapped library as `txt` where macOS
  shows the cache. `getfsstat` lists the volumes of the presented Mac (see the
  storage layout below), not the host root, the container and host mounts or
  Linux's virtual file systems, and `statfs`/`fstatfs` report `MNT_*` flags.
- Command-line tools at their macOS 15.5 paths: `/usr/bin/pgrep` and
  `/usr/bin/pkill` are adv_cmds' pkill, which Darling did not build because
  its libsysmon was a stub; libsysmon now answers process requests from the
  `KERN_PROC_ALL` and `KERN_PROCARGS2` sysctls. `/usr/bin/caffeinate` is
  Apple's PowerManagement caffeinate and takes its power assertions through
  iokitd (`-d`, `-i`, `-m`, `-s`, `-u`). `/usr/bin/pmset` answers only
  queries (`-g`, `-g live`, `-g custom`, `-g cap`, `-g ps`, `-g batt`,
  `-g assertions`) in Apple's pmset format from IOKit and changes no setting.
  iokitd's root domain publishes the Supported Features, energy defaults and
  platform defaults of an Intel MacBookPro16,1, so `pmset -g` lists that
  model's settings with Apple's defaults on AC. A host without a System-scope
  battery reports no power source, as a Mac without an internal battery does
  (peripheral batteries such as a Bluetooth keyboard's are never listed). `/usr/sbin/scutil` answers
  `--get ComputerName`, `--get LocalHostName`, `--get HostName`, `--dns` and
  `--proxy` in configd's scutil format from the same SystemConfiguration
  calls guest programs use, so it reports the names the guest already
  presents. Without configd, `SCDynamicStoreCopyComputerName()` and
  `SCDynamicStoreCopyLocalHostName()` read ComputerName and LocalHostName from
  `/Library/Preferences/SystemConfiguration/preferences.plist`, as configd's
  own fallback does. HostName is "not set", as on a Mac where nobody set it,
  and the interactive and `--set` commands are unavailable without configd.
  `/usr/bin/od` is hexdump's od mode. `/usr/bin/plutil`
  takes macOS 15.5's commands (`-lint`, `-p`, `-convert` to xml1, binary1,
  json, swift, objc or raw, `-extract`, `-type`, `-insert`, `-replace`,
  `-remove`, `-create`, `-help`) and prints their output, messages and exit
  codes, `-p`'s Finder key order included. CoreFoundation reads the XML,
  binary and OpenStep formats and writes XML and binary.
- The command-line tool set has macOS 15.5's paths and link types
  (`tests/test_macos_command_line_layout.py` holds the list). `grep` is
  text_cmds' BSD grep in `/usr/bin`, with `egrep`, `fgrep`, `zgrep`, `zegrep`,
  `zfgrep`, `bzgrep`, `bzegrep` and `bzfgrep` as hard links of it; GNU grep
  2.5.1 in `/bin` is gone. `/sbin/md5` is text_cmds-195's md5 with
  `md5sum`, `sha1`, `sha224`, `sha256`, `sha384`, `sha512` and their `*sum`
  forms hard-linked to it, its libmd digests built over CommonCrypto.
  `/usr/bin/stat`, `readlink`, `cksum`/`sum`, `bzip2`/`bunzip2`/`bzcat`,
  `gzip`/`gunzip`/`gzcat`/`zcat`, `compress`/`uncompress`, the gzip and bzip2
  scripts, `shar`, `du`, `truncate`, `lockf`, `w`/`uptime`, `locate`,
  `base64` (bintrans, with `b64encode`/`b64decode`), `iconv` (Apple's
  libiconv-115 front end over GNU libiconv), `xmllint`, `sqlite3`,
  `dscacheutil`, `csrutil` and `uuidgen` are in `/usr/bin`; `/bin/[`,
  `/bin/realpath`, `/bin/link`, `/bin/hostname`, `/sbin/mknod` and
  `/sbin/ping` in `/bin` and `/sbin`; `installer`, `pkgutil`, `dtrace`,
  `vifs` and the `cupsenable`/`cupsdisable`/`cupsreject` links in `/usr/sbin`.
  `csrutil` reports System Integrity Protection and Authenticated Root as
  enabled and gives macOS's Recovery OS refusal for every change; `uuidgen`
  prints upper case. Install rules remove the copies earlier installs left at
  Darling's old paths. `/usr/bin/uninstaller` (Darling's package uninstaller,
  which macOS lacks) and `/sbin/rtsol` stay.
- `/usr/bin/ipcs` is file_cmds' ipcs, as on macOS. It reads
  `kern.sysv.ipcs.{shm,sem,msg}` (1.42.100.{100,101,102}). `ipcs -T` prints
  the reference Mac's msginfo, shminfo and seminfo. The listings are empty,
  with the macOS headers: Darling has no shmget or msgget, and its semget
  returns 0 instead of an identifier.
- `/usr/bin/crontab` is crontab from Apple's cron-50, the project macOS
  15.5's crontab comes from. Its spool is `/usr/lib/cron` (a link to
  `/var/at`). `cron.deny` ("Guest") comes from the runtime image, and darling
  startup makes `tabs` and `tmp` (0700) in each prefix. `crontab -l` without
  a crontab prints `crontab: no crontab for <user>` and exits 1. The cron
  daemon is not built, so installed crontabs do not run. On the reference
  Mac, `com.vix.cron` is loaded but not running.
- `dscl` and `log` are not installed. DSTools' `dscl` calls the
  DirectoryService C API (`dsOpenDirService`, `dsFindDirNodes`,
  `dsGetRecordList`, ...: 42 functions) through DSTools' DSObjCWrappers.
  Darling's DirectoryService framework stubs every one of those functions,
  and it ships none of the `DirServicesTypes.h` / `DirServicesConst.h`
  headers. `/usr/bin/log` comes from libtrace (libtrace-1643.120.5 on the
  reference Mac), which Apple does not publish as open source.
- `kern.hostname`, `gethostname()`, `uname -n` and `hostname` report
  LocalHostName plus `.local`, the name `scutil --get LocalHostName` returns,
  read from `/Library/Preferences/SystemConfiguration/preferences.plist` as
  configd sets it on a Mac where no HostName is set, or `localhost` when the
  prefix has none; never the Linux host's name. `tools/provision-user-locale.py`
  (run by `scripts/install-runtime.sh`) gives a prefix without them the names
  Setup Assistant and configd give a Mac: ComputerName "<first name>’s MacBook
  Pro" from the guest account's full name and the presented model, and the
  LocalHostName derived from it as on the reference Mac (spaces become
  hyphens, apostrophes and every other character outside `A-Z`, `a-z`, `0-9`
  and `-` are dropped, at most 63 characters: "<first name>s-MacBook-Pro").
  Names already in the file are kept, and the file is written as XML. Setting it is root-only
  (`EPERM` otherwise, `EINVAL` from 256 bytes); a name root sets lasts for the
  Darling session and never changes the host's hostname.
- `statfs`, `fstatfs` and `getfsstat` present the storage layout of an Intel
  T2 Mac on macOS 15.5. The Linux disk file systems behind the prefix and behind
  `/Volumes/SystemRoot` (overlay, ext4, btrfs, xfs, tmpfs and similar) report
  `apfs` with `f_type` 0x1a and APFS's 1 MiB `f_iosize`. Which volume a path is
  on follows its guest path as on a Mac: the firmlinked folders of
  `/usr/share/firmlinks` (`/Users`, `/Applications`, `/Library`, `/private`,
  `/Volumes`, `/usr/local`, `/opt`, `/cores`, `/System/Library/Caches`, ...) and
  `/System/Volumes/Data` are the Data volume (`/dev/disk1s1` on
  `/System/Volumes/Data`, flags local, journaled, nobrowse, protect and the
  "root data" `MNT_EXT_ROOT_DATA_VOL`); `/System/Volumes/VM`, `Preboot` and
  `Update` are `/dev/disk1s4`, `disk1s2` and `disk1s6`; every other path is
  the sealed system snapshot `/dev/disk1s5s1` on `/` (read-only, journaled,
  `MNT_ROOTFS`, `MNT_SNAPSHOT`); the guest `/dev` is `devfs` on `/dev` and
  `/System/Volumes/Data/home` is the empty `map auto_home` automount. The host
  root is reached through `/Volumes`, so `/Volumes/SystemRoot/...` reports the
  Data volume; the path itself keeps working. Only names and flags change:
  `f_blocks`, `f_bfree`, `f_bavail`, `f_files`, `f_ffree`, `f_bsize` and
  `f_fsid` are the real values of the Linux file system that holds the path
  (the auto_home automount holds nothing and reports zero). A Linux mount that is
  read-only adds `MNT_RDONLY`. FAT, exFAT, NTFS, ISO 9660, NFS and SMB keep
  their macOS names and their own guest mount point and source; Linux-only file
  systems such as procfs keep their Linux names.
  `getfsstat`, and so `mount` and `df`, lists `/`, `/dev`,
  `/System/Volumes/VM`, `Preboot`, `Update`, `Data` and `Data/home` in that
  order, as `mount` on an Intel Mac does, each with the `statfs` answer for its
  mount point; a prefix without one of those directories leaves it out.
  `getattrlist` answers `ATTR_VOL_CAPABILITIES` with only the "sealed" format
  bit known, set for the system snapshot, so `mount` prints
  `/dev/disk1s5s1 on / (apfs, sealed, local, read-only, journaled)`; every
  other capability is reported unknown. Apple silicon's xarts, iSCPreboot and
  Hardware volumes and the transient `/System/Volumes/Update/mnt1` are not
  presented. The disk numbering is that of Intel Macs with a T2 chip on Big Sur
  and later: `mount` listings published from them show `/dev/disk1s5s1` on
  `/`, `disk1s4` VM, `disk1s2` Preboot, `disk1s6` Update and `disk1s1` Data,
  and their `diskutil list` shows Data, Preboot, Recovery, VM and Macintosh HD
  as `disk1s1` to `disk1s5` on the container `disk1` (physical store
  `disk0s2`, EFI `disk0s1`). The flags are those the reference Mac's
  `statfs` returns for the same volumes. Darling's base install creates
  `/System/Volumes/{Data,VM,Preboot,Update}` and `/System/Volumes/Data/home`;
  `/System/Volumes/Data` holds relative links to the prefix's `Applications`,
  `Library`, `Users`, `Volumes`, `private` and `usr/local`, so
  `ls /System/Volumes/Data/Users` lists `/Users`. Because `/` is read-only as
  on a Mac, launchctl's System bootstrap no longer runs launchd's boot-time
  fsck, which remounts `/` read-write or halts; macOS 15.5 never does either
  on its sealed snapshot.
- `/Volumes` lists what the reference Mac's does: the boot volume link
  `Macintosh HD -> /` (Darling called it `DarlingEmulatedDrive`; a reinstall
  removes the old link). Directory reads of `/Volumes` leave out Darling's
  host-root mount point `SystemRoot`; the path `/Volumes/SystemRoot` itself
  still resolves for Darling and the launcher.
- `listxattr()` and `flistxattr()` list only the names a macOS caller can
  address: the Linux `user.` names with that prefix removed. overlayfs
  bookkeeping (`user.overlay.*`) and other Linux namespaces (`security.*`,
  `trusted.*`) are left out, so `ls -l` no longer shows `@` on directories
  that have no extended attribute on the Mac, and a size query returns the
  filtered length.
- `stat()` reports a symbolic link as `lrwxr-xr-x`, which is what macOS
  stores for a link created under the usual 022 umask (Linux keeps no mode
  for a link and reported `lrwxrwxrwx`). A link created under another umask
  still reads 0755.
- SysV IPC behaves as on macOS: `semget()` returns the set's id and
  `semctl()` its GET* answers; `shmget`/`shmat`/`shmdt`/`shmctl` and
  `msgget`/`msgsnd`/`msgrcv`/`msgctl` (with the nocancel forms) map onto
  the Linux calls. The `IPC_STAT`/`IPC_SET` structures are converted between
  the macOS layouts (72, 76 and 116 bytes) and Linux's (104, 112 and 120), so
  `semctl(IPC_STAT)` no longer writes past the caller's structure.
  As on the Mac, x86_64 `shmctl`, `msgctl` and `semctl` are libsystem_kernel's
  system call stubs (libsystem_c's legacy pre-UNIX03 wrappers are i386-only),
  and `shmget` keeps macOS's `kern.sysv` limits: a segment over `shmmax`
  (4 MiB) fails with `EINVAL` and a process's ninth attachment with `EMFILE`.
  Identifiers take the XNU form (`seq << 16 | slot`, the first one 65536 as
  after a Mac boots), `IPC_STAT` reports the macOS allocated mode bits, owners
  read as the macOS user, a new message queue holds 2048 bytes, and `ipcs`
  lists the guest's segments, semaphore sets and queues.
- `route get` and `netstat -rn` read the host's IPv4 routing table. A
  `socket(PF_ROUTE, SOCK_RAW, 0)` answers `RTM_GET` from `/proc/net/route` and
  is read-only (other messages fail with `EPERM`; nothing is broadcast), and
  the `net.route` sysctl answers `NET_RT_DUMP`, `NET_RT_FLAGS` and
  `NET_RT_DUMP2`, with interface indexes matching `getifaddrs`. IPv6 routes are
  not listed.
- `getifaddrs`, `if_nameindex`, `if_nametoindex` and `if_indextoname` see every
  host interface, up or down, with or without addresses, as on macOS.
  `NET_RT_IFLIST`/`NET_RT_IFLIST2` give one `RTM_IFINFO`(`2`) per interface in
  index order, then one `RTM_NEWADDR` per IPv4 and IPv6 address, from one
  rtnetlink link dump and one address dump per call. An interface's index is
  its Linux ifindex, so `sdl_index`, `if_nametoindex`, IPv6 scope ids,
  `IP_BOUND_IF`, `SIOCGIFCONF`, the routing socket's replies and the
  `net.route` dumps agree; indexes may have gaps. Flags read as on a Mac (an
  active NIC `0x8863`, `lo0` `0x8049`, `utun` `0x8051`), and `SIOCGIFFLAGS`
  reports the same bits. Link records carry the Ethernet address, MTU, header
  length and the macOS link type (a bridge is `IFT_BRIDGE`). IPv4 netmasks end
  after their last nonzero byte and every IPv4 address has a broadcast or
  destination; IPv6 addresses have full netmasks and a destination only on
  loopback and point-to-point links. A link-local address carries its scope in
  `sin6_addr` bytes 2-3, the KAME way, which `getifaddrs` moves to
  `sin6_scope_id`.
- Socket calls report macOS errno values (`EINPROGRESS` 36, `ECONNREFUSED`
  61, `EPIPE` 32 from a refused non-blocking connect). macOS's own
  `SOL_SOCKET` options `SO_NREAD` and `SO_NWRITE` give the bytes queued, an
  unknown option is `ENOPROTOOPT` (42), `fcntl(F_SETNOSIGPIPE)` and
  `fcntl(F_GETNOSIGPIPE)` work on sockets, and `poll` reports a refused or
  reset socket as `POLLIN|POLLHUP` without `POLLOUT` or `POLLERR`; the guest
  used to answer all of these with `EINVAL` (22) or Linux's bits. One kernel
  difference remains: macOS silently drops a TCP connection attempt to a port
  that is bound but not yet listening, so the connect stays pending (it
  completes at the next SYN retransmit once the port listens, and fails with
  `ETIMEDOUT` after about 7.8 s otherwise), while Linux refuses it at once.
  The League client therefore logs about 100 `SSL_ERROR_SYSCALL` retries 50 ms
  apart in the guest, instead of about 9 `select() timed out after 500ms`
  lines, before its backend starts listening; it connects at the same time
  either way. The guest does not emulate the pending connect: Linux gives no
  way to tell a bound port from a closed one, and a refused socket is ready in
  every readiness call.
- `connectx(2)` binds the source interface or address, connects and sends any
  initial data, reporting `EINPROGRESS` on non-blocking sockets and connection
  id 1 as XNU does; `disconnectx(2)` shuts a TCP connection down or
  disconnects a UDP socket. `SO_NOSIGPIPE` is kept per descriptor, read back
  by `getsockopt`, shared by `dup` and inherited by `accept`: `write`,
  `writev`, `send`, `sendto` and `sendmsg` on such a socket fail with `EPIPE`
  without raising SIGPIPE, and macOS's `MSG_NOSIGNAL` is honoured. The option
  is not carried across `exec` or descriptor passing.
- `ifconfig` prints the `inet6` and `nd6 options` lines: `SIOCGIFAFLAG_IN6` and
  `SIOCGIFALIFETIME_IN6` take each address's flags and lifetimes from
  rtnetlink with their macOS meanings, and `SIOCGIFINFO_IN6` reports
  neighbour-discovery parameters from `/proc/sys/net/ipv6` with macOS
  defaults.
- `ifconfig -v`, `netstat -i`/`-ib` and `netstat -w` read the
  `net.link.generic` sysctls as on macOS 15.5: `system.ifcount` is the highest
  interface index, and `ifdata`/`ifalldata` give each interface's 180-byte
  `ifmibdata` (macOS name, flags, send queue and `if_data64` counters from
  Linux's `IFLA_STATS64`), an empty link-specific record and a zero-filled
  supplemental record. `NET_RT_IFLIST`/`IFLIST2` carry the same counters; link
  rate, offload flags and traffic-class statistics stay 0.
- Socket options at `IPPROTO_TCP` use macOS's numbers and semantics:
  `TCP_KEEPALIVE`, `TCP_KEEPINTVL` and `TCP_KEEPCNT` map to Linux's keepalive
  options with macOS's defaults for 0, `TCP_NOPUSH` to `TCP_CORK`,
  `TCP_RXT_CONNDROPTIME` to `TCP_USER_TIMEOUT`, and `TCP_CONNECTIONTIMEOUT`
  limits a blocking connect exactly (a temporary `TCP_USER_TIMEOUT`) and every
  connect approximately (`TCP_SYNCNT`). `TCP_CONNECTION_INFO` and the private
  `TCP_INFO` are built from Linux's `TCP_INFO`. Options Linux lacks are
  validated as macOS validates them and read back.
- Interface requests in group `'i'` that `ifconfig` makes (metric,
  capabilities, extended flags, type, link quality, state, link parameters and
  so on) are answered with what macOS 15.5 reports for an interface of the
  same kind. No macOS request number is passed to Linux: an unknown interface
  is `ENXIO` and an unknown request `EOPNOTSUPP`, as xnu's `ifioctl` answers.
- Network interfaces have macOS names. `getifaddrs`,
  `if_nametoindex`/`if_indextoname`, `NET_RT_IFLIST`/`NET_RT_IFLIST2`,
  `SIOCGIFCONF`, the interface ioctls that take a name, the routing socket's
  replies and `system_profiler`'s Ethernet and Wi-Fi sections show `lo0` for
  loopback and `en0` for the interface of the IPv4 default route (the one
  `route get default` reports). A tunnel, VPN or PPP link never becomes `en0`;
  then `en0` is the first hardware NIC. Other hardware NICs, wired or Wi-Fi,
  are `en1`, `en2`, ... in ifindex order. Software bridges (`virbr0`,
  `docker0`, `br-*`) are `bridge100`, `bridge101`, ..., as macOS numbers VM and
  Internet Sharing bridges; tun, WireGuard and Tailscale are `utun0`, ...;
  IP-in-IP/GRE `gif*`, sit `stf*`, PPP `ppp*`, bonds `bond*`, VLANs `vlan*`, and
  other virtual Ethernet (veth, tap, macvlan) `vmenet*`. Names come from one
  rtnetlink link dump per call. Linux names are never shown or accepted: a
  name no interface has fails with `ENXIO`, so a host interface Linux calls
  `en0` is reached only by the macOS name it was given. `system_profiler`
  writes the Wi-Fi card type as macOS does, with PCI vendor and device IDs
  (`spairport_wireless_card_type_wifi (0x14E4, 0x7BF)`, the MacBookPro16,1's
  Broadcom card, in the compat profile; the host card's IDs with
  `RCLOL_PLATFORM_PROFILE=host`); the League client logs it as the network
  adapter.
- `ulimit -u` (`RLIMIT_NPROC`) is bounded by `kern.maxprocperuid` (soft) and
  `kern.maxproc` (hard) as in XNU; the Linux limit is left alone.
- `defaults` behaves like macOS `/usr/bin/defaults`: it uses CFPreferences,
  accepts the same domains, commands and value flags, and prints the same
  old-style plist text, messages and exit codes.
- `NSURLCache` keeps its disk cache in `~/Library/Caches/<bundle id>/Cache.db`
  with the macOS schema (`user_version` 203, WAL), 4 MB memory and 20 MB disk
  by default; bodies over 4096 bytes go to `fsCachedData/`. The first
  `NSURLSession` creates `HTTPStorages/<bundle id>/httpstorages.sqlite` with
  the `alt_services` table, which stays empty.

### Idle time and screen description

`CGEventSourceSecondsSinceLastEventType` reports the host desktop's user idle
time, so Electron's `powerMonitor.getSystemIdleTime()` and the Riot Client's
Away presence work as on macOS. CoreGraphics asks GNOME's
`org.gnome.Mutter.IdleMonitor` first, then
`org.freedesktop.ScreenSaver.GetSessionIdleTime`, then the X server's
MIT-SCREEN-SAVER extension; it loads the host's libsystemd and libxcb at run
time and never links them. Every event type, including `kCGAnyInputEventType`,
gets the same overall idle time, and with no source the value is 0. On a
Wayland desktop without either D-Bus service the answer comes from Xwayland,
which only sees input to X11 windows. `-[NSScreen deviceDescription]` returns
the macOS keys: `NSDeviceSize` (the screen frame in points),
`NSDeviceResolution` (72 dpi × backing scale), `NSDeviceIsScreen`,
`NSDeviceBitsPerSample` (8), `NSDeviceColorSpaceName`
(`NSCalibratedRGBColorSpace`) and `NSScreenNumber`.
`CGDisplayRegisterReconfigurationCallback` and
`CGDisplayRemoveReconfigurationCallback` keep a thread-safe registry with
macOS 15.5's results (`kCGErrorIllegalArgument` for a NULL callback, success
otherwise, one entry per callback and userInfo pair). When XRandR reports a
monitor change, the AppKit X11 backend calls them on the main thread, first
with `kCGDisplayBeginConfigurationFlag` for each affected display and then
with its SetMode, Moved, SetMain, Add, Remove and DesktopShapeChanged flags.
It compares physical monitor frames, so the game's emulated fullscreen mode
does not count as a change.
After the callbacks, AppKit posts
`NSApplicationDidChangeScreenParametersNotification` once on the main thread
with `NSApp` as its object (a delegate's `applicationDidChangeScreenParameters:`
gets it too), with `+[NSScreen screens]` already rebuilt.
`NSWindowDidChangeScreenNotification` and
`NSWindowDidChangeBackingPropertiesNotification` are not posted, and
`backingScaleFactor` stays 1.0.

### Metal feature queries

Metal feature queries follow the presented Intel MacBookPro16,1 with an AMD
GPU, limited to what Indium implements. `-[MTLDevice supportsFamily:]` answers
YES for `MTLGPUFamilyMac1`/`Mac2` and `Common1`–`Common3`, and NO for the
Apple families (Apple-silicon tile shading, imageblocks and memoryless
attachments, which no Intel Mac reports), MacCatalyst, Metal3 and Metal4. A
real Navi or Vega Mac on macOS 13 or later reports Metal3, but Indium has no
mesh shaders, IO command queues or ray tracing, so it is not claimed.
`supportsFeatureSet:` answers YES for the macOS GPUFamily1 v1–v4,
ReadWriteTextureTier2 and GPUFamily2 v1 sets only. The game creates its Metal
renderer when any of Common2, Apple4, Metal3 or Mac2 is supported; Common2
satisfies it. `DARLING_METAL_ALL_GPU_FAMILIES=1` restores the earlier answer
(YES for everything) for diagnosis. Two values differ from that Mac on purpose:
`hasUnifiedMemory` is YES because Indium does not fully implement the
Managed/Private storage paths a discrete-GPU answer selects
(`DARLING_METAL_HOST_UNIFIED_MEMORY=1` reports the host value), and `location`
is `MTLDeviceLocationSlot`, the discrete-GPU value.

### Keychains

macOS creates `~/Library/Keychains/login.keychain-db` at the first login and
unlocks it at every login, so `security default-keychain` and
`security login-keychain` print it and `security list-keychains` shows it
ahead of `/Library/Keychains/System.keychain`. A Darling guest has no login
session, so `patches/security.patch` does the same work on first use. The
first call to the default, login or search-list APIs from a `/Users` account
creates `~/Library/Keychains` (0755, as on macOS) and an empty-password `login.keychain-db`;
it becomes the login and default keychain, joins the search list and never
auto-locks, and later processes unlock it again with the empty password. A
default keychain the user chose is kept, and a login keychain whose password
the user changed stays locked. Permanent file-keychain items (for example
`SecKeyCreateRandomKey` with `kSecAttrIsPermanent`) persist there. Data
Protection queries (`kSecUseDataProtectionKeychain`) for generic passwords and
software P-256 keys still go to the project store at
`~/Library/Keychains/Darling/items-v1.plist`. The Secure Enclave stays
unavailable (`errSecNotAvailable`), as on an Intel Mac without a T2. Not
mirrored: `metadata.keychain-db`, the per-device UUID folder of the Data
Protection keychain, and `/Library/Keychains/System.keychain`, which is listed
but absent.

### ~/Library folders and modes

The launcher gives `~/Library` the folders and modes of a new macOS 15.5
account (measured on the reference Mac and its `/System/Library/User Template`):

- `~/Library`, the folders the User Template gives every account
  (Application Support, Assistants, Audio and its Plug-Ins, MIDI Drivers and
  Sounds subfolders, Autosave Information, Caches, ColorPickers, Colors,
  Compositions, Favorites, FontCollections, Fonts, Input Methods, Internet
  Plug-Ins, Keyboard Layouts, Logs, PreferencePanes, Preferences, Printers,
  Screen Savers, Services, Sounds, Spelling), LaunchAgents and the containers
  of the first login (Application Scripts, Containers, Daemon Containers,
  Group Containers, HTTPStorages, Saved Application State) are `drwx------`.
- The folders system services make at the first login are `drwxr-xr-x`:
  Accounts, Calendars, CallServices, Contacts, Cookies, CoreFollowUp,
  DoNotDisturb, IdentityServices, Keychains, LanguageModeling, Metadata,
  PersonalizationPortrait, Photos, Reminders, Safari, ScreenRecordings,
  Sharing, Shortcuts, Suggestions, Trial, Weather and WebKit. Developer
  (Xcode) is also 755 and kept so, but not created.

Missing folders are created empty with those modes; a file, link or folder
already at a name is left as it is. Darling copies its user template with 755
folders, so each one that still has that default becomes 700 unless macOS
keeps it at 755, a Keychains folder an earlier build created as 700 becomes
755, and other modes are left alone. Darling's `Documentation` folder, which
macOS 15.5 no longer has, is removed when it is empty. Folders that need an
Apple Account or iCloud (Mobile Documents, CloudStorage) or belong to an
application (Mail, Messages) are not created.

The home folder is 750, as on macOS 15.5. Desktop, Documents, Downloads,
Movies, Music, Pictures and Public stay Darling's links to the host's folders
of the same purpose, so their modes are the host's and Public has no
`Drop Box` (733 on macOS); the launcher does not write into the host home.

### Riot Client's CheckInstalls LaunchAgent

Riot Client registers a per-user LaunchAgent,
`com.riot.riotclient.checkinstalls`, whenever it records an install path. It
writes `~/Library/LaunchAgents/com.riot.riotclient.checkinstalls.plist`
(Label, ProgramArguments `--agent --agent-check-installs`, WatchPaths for
`/Applications` and each install) without checking the write, then runs
`launchctl list` and, for a loaded agent, `stop` and `unload`, followed by
`load` and `start`. launchd runs the job once on first registration, and that
run creates `/Users/Shared/Riot Games/com.riot.riotclient.checkinstalls-lock`.
The launcher creates `~/Library/LaunchAgents` (700, as on macOS) before the
client starts; an older prefix registered while the folder was missing keeps no
plist until the client registers again (a reinstall or install path change).
Darling runs one launchd as root for the whole prefix, so its unload request
rejected the user's own agent and the old WatchPaths stayed loaded. launchctl
now removes the job through the launchd socket, which the user may already do
with `launchctl remove`, and `launchctl remove` exits 0 as on macOS. WatchPaths
are served by UserEventAgent's file-system event provider. Darling has a
single launchd, running as root, and no per-user domain, so `launchctl
managername` and `manageruid` printed "System" and 0 to every user. For a
caller other than root they now print "Aqua" and the caller's UID, as in a
macOS login session (root keeps "System" and 0, as a system daemon sees);
`launchctl load` keeps choosing session types from the real manager name.
The client does not depend on these. `/System/Library/CoreServices/.SystemVersionPlatform.plist`
is a relative link to `SystemVersion.plist`, as on macOS, and `lsregister -h`
exits 255.

### HID event-status parameters

iokitd publishes `IOService:/IOResources/IOHIDSystem` as macOS does, so
`NXOpenEventStatus()` returns a usable handle and `IOHIDGetParameter`,
`IOHIDCopyCFTypeParameter`, `IOHIDSetParameter` and `IOHIDSetCFTypeParameter`
work through its `HIDParameters` dictionary (the League game reads and sets
`HIDMouseAcceleration`). The values start at the stock macOS 15.5 settings
measured on the reference Mac: mouse and pointer acceleration 0.6875 (45056 as
IOFixed), scroll acceleration 0.3125 (20480), a 500 ms double-click time, a
500 ms initial key repeat and an 83 ms key repeat; like that Mac, there is no
default trackpad acceleration. A value a program sets is remembered by iokitd
for the rest of the Darling session and returned by later reads. Nothing is
applied to the Linux host's pointer or keyboard and no preference is written
(System Settings, not this API, writes `com.apple.mouse.scaling` on macOS).
Only the parameter connection opens; the window server connection stays
unsupported.

### DNS resolver file and /etc

As on macOS, the guest's `/etc/resolv.conf` links to `../var/run/resolv.conf`.
Every `darling` command writes `<prefix>/private/var/run/resolv.conf` from the
host resolver in configd's format: the "macOS Notice" header, then `search` or
`domain`, then up to three nameservers, keeping only the options Apple's
libresolv understands (Linux-only options such as `trust-ad` are dropped). The
guest shares the host network, so the host's nameservers are listed as they
are, including systemd-resolved's stub (127.0.0.53): listing resolved's
upstream servers would bypass split DNS (VPN domains, Tailscale MagicDNS) and
DNS-over-TLS. With no nameserver the file is removed, as configd does without
a network. A running session picks up host network changes the next time
`darling` is called.

The guest's `/etc` no longer has Linux's `machine-id`, `nsswitch.conf` and
`mtab` links (`gethostuuid()` reads the host machine-id through
`/Volumes/SystemRoot` and `getfsstat()` reads no mount table). It
lists macOS 15's stock `auto_master`, `auto_home`, `nfs.conf`, `ntp.conf`
(`server time.apple.com`), an empty `hosts.equiv` and an empty `sudoers.d`, for
services Darling does not run. The launcher no longer keeps `*.before-m325`
copies of the account files and removes old ones. Darling's own identity
files (`darling-platform.plist`, `darling-smbios.conf`, `darling-system.prop`,
`darling-identity-salt`) stay in `/private/etc`; iokitd, xnu and several host
tools read them there.

## Guest account

`darling` writes the prefix's `/etc/passwd`, `/etc/master.passwd` and
`/etc/group` when it creates the prefix and again each time it starts the
container, so existing prefixes follow; a file is replaced only when its
content changes. The layout is the one macOS 15 gives the first local account:

- the user keeps the Linux login name and `/Users/<name>`, with uid 501, the
  `staff` group (gid 20), `/bin/zsh` as the login shell and the login name
  with its first letter in capitals as the full name (`pedro` gives `Pedro`).
  The Linux GECOS field is not used: container images leave their default
  user's name there, such as `Ubuntu`;
- trustd's service account `_trustd` (uid and gid 282, `/var/empty`,
  `/usr/bin/false`) is listed in `passwd`, `master.passwd` and `group`, as on
  macOS 15.5;
- `/etc/group` lists the macOS groups, with the user in `staff`, `everyone`,
  `localaccounts`, `admin`, `_appstore`, `_lpadmin`, `_lpoperator`,
  `_developer`, `_analyticsusers`, `_appserverusr` and `_appserveradm`, the
  groups Setup Assistant gives that account. The `com.apple.access_*` groups
  that Sharing settings add are left out;
- shellspawn sets each session's groups from that file before dropping to the
  user, as `initgroups` does at login, so `getgroups` no longer reports the
  Linux account's groups.

Uid 501 and gid 20 are darlingserver's per-process guest credentials only.
The Linux processes, the files in the prefix and darlingserver's own
privilege drop keep the Linux uid and gid, and `stat` in the guest already
reports the session's uid as the owner of every file. Edits to these three
files inside the prefix are overwritten at the next container start.

## Time zone

macOS links `/etc/localtime` to `/var/db/timezone/zoneinfo/<Region/City>` and
`/usr/share/zoneinfo` to `/var/db/timezone/zoneinfo`. CoreFoundation strips
`/var/db/timezone/zoneinfo/` from the `/etc/localtime` link to name the system
time zone, and ICU, Chromium's copy included, reads the text after
`/zoneinfo/`. Darling linked `/etc/localtime` to the host file through
`/Volumes/SystemRoot` and had no `/var/db/timezone`: `date` showed the right
offset, but CoreFoundation, which also loads zone files from
`/var/db/timezone/zoneinfo`, could not open any zone by name, and
`NSTimeZone.systemTimeZone` fell back to GMT.

The runtime now has the macOS layout, with `/var/db/timezone/zoneinfo` pointing
at the host's zone files. Each time the container starts, `darling` finds the
host's zone (from `TZ`, the `/etc/localtime` link, the host's link under
`/run/host` when a container bind-mounts the file, `/etc/timezone`, or else the
zone file with the same content, as ICU does) and points the prefix's
`/etc/localtime` at `/var/db/timezone/zoneinfo/<zone>`. When the host
has no zone name, or no zone file for it, the link stays on the host's own
`/etc/localtime`.

## Temporary and cache folders

On macOS each account has a folder `/var/folders/<bucket>/<name>`, whose `T`,
`C` and `0` subfolders are `confstr`'s `_CS_DARWIN_USER_TEMP_DIR`,
`_CS_DARWIN_USER_CACHE_DIR` and `_CS_DARWIN_USER_DIR`, and a login's `TMPDIR`
is the `T` folder. `NSTemporaryDirectory()` and Chromium use the temporary
folder; on the reference Mac each Riot app also keeps a `com.riotgames.*`
folder in `C`. The 32 characters of `<bucket><name>` are the
account's UUID and big-endian uid in 5-bit characters from
`0123456789_bcdfghjklmnpqrstvwxyz`; `/var/folders` and the bucket are 755, the
account folder, `0` and `X` 755, and `T` and `C` 700.

Darling's dirhelper returned `$TMPDIR` (`/private/tmp`, set by `darling`),
`~/.cache` and the home folder instead. It now builds the macOS path from
`mbr_uid_to_uuid` and creates the folders on first use, and shellspawn sets
`TMPDIR` from `confstr` after it drops to the user, as launchd does for a
login. The guest user has no account UUID yet, so Libinfo returns the
compatibility UUID (`FFFFEEEE-DDDD-CCCC-BBBB-AAAA` and the uid), which macOS
only uses for root; the folder is therefore
`/var/folders/zz/zyxvpxvq6csfxvn_n00001ym0000gn` in every prefix. The
launcher links the Discord sockets into its `T` folder when the host has no
`XDG_RUNTIME_DIR`. Chromium still uses `/private/tmp` through
`MAC_CHROMIUM_TMPDIR` (see TROUBLESHOOTING.md) until the client has been
checked with the new folder.

`/var/folders` and its bucket folder show as the user's (`staff`), not
`root:wheel` as on macOS, because `darling` creates them in the prefix as the
host user, and the account folder's name is the same in every prefix: the
guest has no per-prefix account UUID for macOS to derive it from.

## /var

On macOS `/var`, `/etc` and `/tmp` link to `private/var`, `private/etc` and
`private/tmp`. The runtime's system layer has those links, but Darling created
a `/var` directory in each new prefix, and in the overlay it hid the link: the
guest's `/var` held only `empty`, `log`, `run` and `tmp`, and `/var/db` and
`/var/folders` did not exist. Each time the container starts, `darling` moves
the prefix's `/var` into `private/var` and replaces it with the link. Files
under `run/` are left from the previous session and give way to the same name
in `private/var`; any other clash leaves the prefix as it is, with a warning.
It also makes `private/var/folders` in the prefix, because the system layer's
folders belong to root and the guest user creates the account folders there.

### Audio devices

CoreAudio's PulseAudio backend has one input device (the PulseAudio default
source) and one output device (the default sink). Under `profile=compat` they
present as the MacBookPro16,1's built-in devices with the identifiers macOS
15.5 reports: the input is "MacBook Pro Microphone" (manufacturer "Apple
Inc.", UID `BuiltInMicrophoneDevice`, model UID `Digital Mic`, transport
built-in, one data source `imic` named after the device, terminal type
microphone), and the output is "MacBook Pro Speakers" (UID
`BuiltInSpeakerDevice`, model UID `Speaker`, data source `ispk`, terminal type
speaker). The system object has no name, manufacturer or UID, as on a Mac.
Under `profile=host` the devices take the PulseAudio default device's
description, its `device.vendor.name` as manufacturer and a transport type
derived from `device.bus`; their UIDs stay `PulseAudio:Input` and
`PulseAudio:Output`, and they fall back to "PulseAudio" when the server does
not answer within three seconds. Only identification changes: playback and
capture still use the PulseAudio defaults. `system_profiler SPAudioDataType`
reports the same two devices in macOS 15.5's layout, with the 2 channels and
44100 Hz sample rate CoreAudio reports (the host profile reads the default
device from the host's `pactl`).

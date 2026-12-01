# Lidar boot-chain backup set

Date: 2026-11-24. Host-only. No device read, write or reboot was performed for
this note; the sizes and offsets come from the existing lab evidence below.
The design record is historical: the private preparation command that was
planned here (`lidar_prepare.py` and `tools/mt8167-arm64/prepare/`) has been
removed. The current public lab route is `tools/lab-install.py`, which runs the
gates in `tools/lidar_lab.py` and then hands off to the one-shot installer.

## The set

`LibreEcho-Platform tools/mt8167-arm64/install/lidar_backup_set.py` holds the
set as data. Names match the Phase 3 restore-drill manifest so a backup can be
verified now and used by the same repair path later.

| Entry | Kind | Absolute offset | Bytes | Source |
| --- | --- | --- | --- | --- |
| `boot0` | eMMC boot area 1 (`boot1` in mtkclient) | 0 | 0x200000 | `private/lab/phase-03/manifests/drill.json:68-78`; `private/lab/phase-01/manifest.json:3-7` |
| `boot1` | eMMC boot area 2 (`boot2`) | 0 | 0x200000 | `drill.json:57-66`; `phase-01/manifest.json:8-12`; `brom-printgpt.log:123-142` (each boot area 0x200000) |
| `gpt` | primary GPT, not a GPT entry | 0 | 0x16000 | `phase-01/manifest.json:30-34`: mtkclient `r gpt`, LBA0, header at 512, entries LBA 2 |
| `gpt_backup` | backup GPT, not a GPT entry | 0x1C7FFBE00 | 0x4200 | `phase-01/manifest.json:35-40`; `phase-03/notes.md` "Addresses" (LBA 0xE3FFDF-0xE3FFFF) |
| `lk_a` | GPT `lk_a` | 0x300000 | 0x100000 | `brom-printgpt.log:127` |
| `lk_b` | GPT `lk_b` | 0x900000 | 0x100000 | `brom-printgpt.log:129` |
| `tee1` | GPT `tee1` | 0x400000 | 0x500000 | `brom-printgpt.log:128`; drill `...:46-55` |
| `tee2` | GPT `tee2` | 0xA00000 | 0x500000 | `brom-printgpt.log:130` |
| `expdb` | GPT `expdb` | 0xF00000 | 0xA00000 | `brom-printgpt.log:131`; drill `...:35-44`; `PLAN.md` "Boot-chain safety" |
| `misc` | GPT `misc` | 0x1900000 | 0x80000 | `brom-printgpt.log:132`; Kaeru marker is `misc[0:16]`, `PLAN.md` "Boot-chain safety" |
| `persist` | GPT `persist` | 0x1980000 | 0x1000000 | `brom-printgpt.log:133`; `private/dumps/stock/persist.bin` (16 MiB) |

The board has **no `nvram` partition** in its GPT (`brom-printgpt.log:123-142`),
so none is in the set; `persist` is the device-specific store that exists.

Excluded on purpose: `boot_a`/`boot_b` (the normal installer rewrites and
hashes them back), `kb`, `dkb`, `swdl`, `system_a`, `system_b`, `cache`,
`userdata`. The primary GPT read is 0x16000 bytes, not the stock dump's 0x4200
bytes, because that is the read the Phase 1 backup and the restore drill used;
the backup GPT is 33 sectors.

## What the module verifies

`verify_backup_set(backup_dir, manifest)` checks, per entry: presence, exact
byte size, and a freshly computed sha256 against the manifest pin. It returns
findings (`missing`, `size`, `sha256`) in set order; `require_complete_backup`
raises. Manifest validation refuses a missing/unknown entry, a size that
differs from the measured area, wrong device geometry, and unsafe file names.
There is no device I/O in the module or its tests.

Tests: `python3 -m unittest discover -s tools/mt8167-arm64/install -p
'test_lidar_backup_set.py'` (15 tests).

## What current tooling does

The private preparation command this note originally specified does not exist
any more. The public tools implement the same gates:

- `tools/lidar_lab.py backup` enters BROM (`0e8d:0003`, hwcode `0x8167`), reads
  exactly these areas twice, writes one file per entry plus a manifest in this
  schema, and requires the second read to hash identically.
- `tools/lidar_lab.py check` verifies the pinned BOOT0 preloader and the
  reviewed `lk_a`/`tee1` donors before the drill writes. `tools/lab-install.py`
  runs identify, backup, check, drill and stock-boot, then hands off to the
  one-shot installer.
- The Phase 2 rule applies: use an immutable backup copy as a restore source,
  never the live partition file.
- The drill rewrites the boot-chain areas with their own bytes, BOOT0 sector 0
  last. `boot1` (boot area 2) is read for verification only: it is in
  `NEVER_WRITE`, absent from `DRILL_ORDER`, and the tool refuses to write it.
  `full_boot0` is not an allowed fallback in this flow.
- `expdb[0:16]` must carry the MTK magic `88 16 88 58` before any flash write,
  and `expdb` is never written or erased after Kaeru is installed.
- The chain stages must still be reviewed for licensed components and
  source-built Kaeru/Koboreru before the route is called production. No
  hardware run is claimed here.

Historical note: the Phase 2 restore tooling still documents its own
`full_boot0` policy for restoring a saved 4 MiB boot-area pair. That policy is
not part of the install flow and does not permit writing BOOT1 during a lab
install or drill.

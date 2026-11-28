# Installing LibreEcho on a new Echo Plus 2nd Gen (Lidar)

You start with a stock Echo Plus 2nd Gen (codename `lidar`, MediaTek MT8167)
and finish with a running LibreEcho install. The fresh-unit install itself is
the LibreEcho installation guide's
[Echo Plus 2nd Gen section](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#echo-plus-2nd-gen-lidar-experimental):
one `run-one-shot.sh` command takes a stock unit from BROM through the boot
chain to LibreEcho. This page keeps only what that flow does not cover: the
lab-only steps for building and installing your own lab build. The plan for
the flow is [docs/plan.md](plan.md), Phase 7, "Desired final user flow". How
the port itself was built is [BUILDING.md](../BUILDING.md).

> [!WARNING]
> This port is experimental and not released. Nothing here is a support claim.
> The installer path (the product installer writing `boot_a`, `boot_b` and
> `userdata` over Kaeru fastboot) is hardware-proven on one development unit in
> Phases 5 and 6 and by the v0.2.68 install on 2026-11-28 (owner report).
> Everything before it is not: the boot-chain preparation has passed host tests
> only and has never run on a device, and no second unit has gone through the
> fresh-unit flow end to end. Treat every unproven step as a first run, record
> what happened, and stop at any refusal instead of working around it. A
> refusal (exit code 2 from a preparation stage) means the unit state or the
> inputs are not what the reviewed procedure expects.
> [acceptance-test.md](acceptance-test.md) lists the evidence to return from
> such a run.

Safety rules that apply throughout (see [boot-chain-safety.md](boot-chain-safety.md)):
never write BOOT1 (eMMC boot area 2); never write or erase `expdb` except
through the preparation's `install` stage; keep the stock backup, because it
is the only way back to stock. Every hardware write or reboot needs your
approval.

## The fresh-unit flow

Follow the
[Echo Plus 2nd Gen section](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#echo-plus-2nd-gen-lidar-experimental)
of the LibreEcho installation guide. In short: reach the USB pads on the base
board, hold the Action button and apply power to enter the MT8167 BROM, and
run the one command from that section. The installer identifies the unit,
installs the chain from the pinned Amonet ZIP, waits for Kaeru fastboot to
report product `LIDAR`, and flashes LibreEcho. A unit already on the Kaeru
chain skips the chain steps.

The restore drill and the stock-boot power-cycle check are lab gates, not
part of that one-command path. This port's lab flow runs them first, as below.

### The Amonet ZIP

The chain comes from `amonet-lidar-v1.0.0.zip`, passed as `--amonet-zip`. It is
built the way upstream builds `amonet-biscuit-v2.0.0.zip`: the Amonet fork's
`makedist.sh` packs a gitignored `bin/` and the built BROM payload and modules
into the archive. The maintainer fills `bin/` from the private stock donors and
the Kaeru fork's published `lidar-kaeru.bin`, then uploads the archive as a
GitHub release; LibreEcho takes that release as `--amonet-zip`. The zip carries
the Amazon-signed 2019 preloader (the first
2 MiB of BOOT0 area 1), the Kaeru and Koboreru images built from the stock
donors, and the MT8167 payload. The owner confirmed that redistributing the
signed images in this zip is allowed. The installer verifies the archive and
extracts only its members; it never runs the zip's own tools.

`./bootrom-step.sh` in the extracted `amonet/` directory is the Lidar BROM
flow: handshake, MT8167 payload, chip identify, GPT and boot0 checks, clear the
preloader header, write `expdb`, then `tee1`, then BOOT0 area 1 with sector 0
last, verify every readback and reboot. It never writes BOOT1, RPMB or MISC.

## Lab-only notes

The released flow installs a published build. No `lidar-v*` release exists, so
a lab build is the only source today. These notes cover building one and
installing it. They assume the workspace is prepared and the firmware read
back, as in the steps that the upstream guide's flow replaces only for
published builds.

### Host and workspace

You need a Linux host with Python 3, `git`, `curl`, `make`, `dpkg-deb`, `adb`,
`fastboot` and `e2fsprogs` (`mke2fs`, `dumpe2fs`). Check them with
`command -v adb fastboot mke2fs dumpe2fs`.

The Amonet BROM tool talks to the unit through `pyserial` and `pyusb`
(`python3 -m pip install pyserial pyusb`; on Debian the packages are
`python3-serial` and `python3-usb`). The installer also uses `pyusb` for the
Lidar fastboot reads, and it refuses to start the Lidar chain check without it.

The boot-chain images and the lab OTA build in a pinned container image, so
the host needs no cross compiler; it needs `podman`, `python3.11`, `rsync` and
about 20 GB of free disk. See [BUILDING.md, "Host
prerequisites"](../BUILDING.md#host-prerequisites). Prepare the workspace:

```sh
git clone https://github.com/TomGrozev/libreecho-lidar-port && cd libreecho-lidar-port
python3 tools/workspace.py init
```

The integration worktrees under `work/integration/` carry the Lidar code:
`amonet` holds the Lidar BROM tool, `LibreEcho` holds the product installer,
and `LibreEcho-Platform` holds the image builders. The lab gates in this
repository ([tools/lidar_lab.py](../tools/lidar_lab.py)) drive the BROM tool.
Run every command in this guide from the repository root.

### Why the lab build reads firmware from your unit

The lab boot-chain build needs the stock `lk_a` and `tee1`, and the lab OTA
needs the stock `boot_a`. The other LibreEcho targets need nothing read from
the unit. These readbacks are Amazon firmware, not data unique to your unit,
and redistribution is not cleared, so they stay out of git. Keep one session
directory per unit under `private/` (gitignored) and put every readback in it;
the `.bin` and `.img` files are Amazon firmware, so never commit or share
them.

### Lab steps

The lab stages and their checks are in
[tools/lidar_lab.py](../tools/lidar_lab.py). In order:

1. **Enter BROM.** Unplug power, connect USB to the pads, hold the Action
   button and apply power. The host sees `0e8d:0003` (a normal boot
   enumerates `0e8d:2000`).
2. **Read the stock boot image.** `lidar_brom.py read --offset 0x2980000
   --length 0x1000000` saves the 16 MiB `boot_a` to the session directory.
   Do this before any installer run: the installer overwrites `boot_a`.
3. **Build the lab OTA.** `python3 tools/workspace.py keygen`, then `python3
   tools/lab-build.py build --version <X.Y.Z>` with `stock_boot` set to the
   `boot_a` readback in `private/local.json`, builds the signed OTA.
   [BUILDING.md](../BUILDING.md) has the detail.
4. **Run the lab gates and install.** The lab-only extra is the restore drill
   and the stock-boot power-cycle check. `tools/lab-install.py` runs
   `tools/lidar_lab.py identify`, `backup`, `drill` and `stock-boot`, then
   hands off to the one-shot installer:

   ```sh
   python3 tools/lab-install.py private/<session> \
       --release-dir work/builds/v<version> \
       --release-tag <tag> \
       --amonet-zip ~/Downloads/amonet-lidar-v1.0.0.zip \
       --yes
   ```

   Run it once with `--dry-run` first. The session directory holds the backup
   and the reports; it must be under `private/` or outside this checkout. The
   backup writes `boot0`, `boot1`, both GPT tables, `lk_a`, `tee1` and `expdb`
   with a manifest. The drill rewrites `gpt`, `gpt_backup`, `expdb`, `tee1`
   and BOOT0 (sector 0 last) with those bytes, verifies each readback, and
   only reads BOOT1. After the drill the stock-boot stage asks you to remove
   power, apply power without USB, confirm the unit starts its stock firmware,
   then remove power again and return to BROM; it prompts for the confirmation
   token. The handoff then identifies the unit, installs the chain from the
   Amonet ZIP (`expdb`, `tee1`, BOOT0 area 1), waits for Kaeru fastboot with
   product `LIDAR`, and flashes `boot_a`, `boot_b` and `userdata`. `<version>`
   is the lab build from step 3; `<tag>` is the release tag recorded in its
   `provenance.json` (`release`).

   For a published Lidar release, `run-one-shot.sh` is the same handoff after
   the gates: `python3 tools/lab-install.py private/<session> --published
   <tag> --amonet-zip <zip> --yes`.

   `tools/lab-build.py boot-chain` still builds source-built Kaeru and
   Koboreru images from `lk_a.bin` and `tee1.bin` in the session backup for
   the separate chain experiment. The install flow above takes the chain from
   the Amonet ZIP built by the boot-chain forks.

### Validate

```sh
adb devices
adb shell cat /etc/libreecho/target
adb shell cat /data/libreecho/update/boot-health
adb shell dmesg | grep -E 'Oops|BUG:|panic' || echo "no panic lines"
```

`/etc/libreecho/target` reads `target_id=lidar` and `hw_profile=lidar@1`;
`boot-health` reports `state=confirmed` on the expected slot; no panic lines
in `dmesg`. A slot that does not boot falls back automatically after three
failed boots. Check `/data/libreecho/update/boot-history` for what happened.

## What to send back

[acceptance-test.md](acceptance-test.md) maps each acceptance item to the
evidence to return. In short: the session-directory reports (identify output,
backup manifest, the `boot_a` read `PASS` line, image `SHA256SUMS` and
`provenance.json`, drill report, stock-boot report, install readback), the
sha256 digest and source URL of the preloader you extracted (never the file
itself; it is Amazon firmware), the installer log, the boot-state files pulled
over adb, and a short note of what worked and what refused. Do not include the
`.bin` or `.img` files, device serials, MAC addresses or Wi-Fi credentials in
anything you share.

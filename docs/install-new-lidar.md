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
takes the boot-chain backup, performs the restore drill, stops for the
stock-boot check (power-cycle, confirm the unit still boots stock), installs
the chain from the pinned third-party boot-chain kit ZIP, waits for Kaeru
fastboot to report product `LIDAR`, and flashes LibreEcho. A unit already on
the Kaeru chain skips the chain steps.

### The boot-chain kit ZIP

The kit ZIP replaces the raw 2019-preloader download this guide used before.
It is a third-party download that LibreEcho does not redistribute. The
installer verifies the whole archive and extracts only three members (the 2019
preloader, Kaeru and Koboreru); it never runs the kit's own tools.

```sh
curl -fL -o ~/Downloads/echo-plus-2-bootchain-v0.2.1.zip \
  "https://github.com/davidwatters/echo-plus-2-unlock/releases/download/v0.2.1/echo-plus-2-bootchain-v0.2.1.zip"
sha256sum ~/Downloads/echo-plus-2-bootchain-v0.2.1.zip
```

The digest must be
`331c4cf9df4276375a4dfa67ec83be040846ec9e2ff135fcfd2997b17e859dd4`. The
redistribution of the firmware inside is not cleared, so this guide links to
the archive instead of shipping it. For the manual lab path below, extract the
member `lidar_2019_preloader_downgrade_boot0.bin` from the ZIP; it must hash
to `ab0869c0820131920bbbc9a4a74d754ac222e7ca232e76cc21a81b3fe4a70cd1` (the
reviewed 2019 signed image, string `20190926_195940`). A stock unit's backup
holds a 2023 preloader, which is kept for the way back to stock and never
written.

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
`LibreEcho-Platform` holds `lidar_prepare.py`, `amonet` holds the Lidar BROM
tool, and `LibreEcho` holds the product installer. Run every command in this
guide from the repository root.

### Why the lab build reads firmware from your unit

The lab boot-chain build needs the stock `lk_a` and `tee1`, and the lab OTA
needs the stock `boot_a`. The other LibreEcho targets need nothing read from
the unit. These readbacks are Amazon firmware, not data unique to your unit,
and redistribution is not cleared, so they stay out of git. Keep one session
directory per unit under `private/` (gitignored) and put every readback in it;
the `.bin` and `.img` files are Amazon firmware, so never commit or share
them.

### Lab steps

The manual stage commands, their checks and the recovery paths are unchanged
from the previous revision of this guide and are documented in the
preparation tool's
[README](https://github.com/TomGrozev/LibreEcho-Platform/blob/feature/lidar-support/tools/mt8167-arm64/prepare/README.md).
In order:

1. **Enter BROM.** Unplug power, connect USB to the pads, hold the Action
   button and apply power. The host sees `0e8d:0003` (a normal boot
   enumerates `0e8d:2000`).
2. **Identify and back up.** `lidar_prepare.py identify` checks the hwcode,
   sizes and partition layout; `lidar_prepare.py backup` takes the double-read
   backup with a verified manifest into the session directory. The backup is
   the only way back to stock.
3. **Read the stock boot image.** `lidar_brom.py read --offset 0x2980000
   --length 0x1000000` saves the 16 MiB `boot_a` to the session directory.
   Do this before any installer run: the installer overwrites `boot_a`.
4. **Build the boot-chain images and the lab OTA.** `python3
   tools/lab-build.py boot-chain --backup-dir <session>/backup --out
   <session>/images` builds the Kaeru and Koboreru images; `python3
   tools/workspace.py keygen`, then `python3 tools/lab-build.py build
   --version <X.Y.Z>` with `stock_boot` set to the `boot_a` readback in
   `private/local.json`, builds the signed OTA. [BUILDING.md](../BUILDING.md)
   has the detail.
5. **Install the chain with the lab images.** Run the preparation `install`
   stage with `--dry-run` first, then for real, passing the drill report, the
   stock-boot report, the two built images with their digests, and the 2019
   preloader extracted from the kit ZIP (digest above) as `--preloader`. The
   stage writes `expdb`, `tee1` and BOOT0 area 1, in that order, and never
   writes BOOT1.
6. **Install LibreEcho from the lab build.** Put the unit in Kaeru fastboot
   (hold the Action button at power-on) and run:

   ```sh
   python3 work/integration/LibreEcho/tools/libreecho-install.py one-shot \
       --execute-hardware \
       --target lidar \
       --release-dir work/builds/v<version> \
       --release-tag <tag>
   ```

   `<version>` is the lab build from step 4; `<tag>` is the release tag
   recorded in the build's `provenance.json` (`release`). The `one-shot`
   action refuses without `--execute-hardware`.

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

# Installing LibreEcho on an Echo Plus 2nd Gen (Lidar)

This page takes a stock Echo Plus 2nd Gen (codename `lidar`, MediaTek MT8167) to a
running LibreEcho install. There are two ways to do it:

|You want to|Follow|
|---|---|
|Install a published LibreEcho release|[Install a published release](#install-a-published-release). It is the LibreEcho installation guide's flow; this page only points at the right sections.|
|Install your own lab build from this repository, with the backup and restore drill first|[Install a lab build](#install-a-lab-build).|

Both paths install the same owner-built boot chain, and both end
at [Check the install](#check-the-install).

Lidar is experimental. The target descriptor sets `hardware_accepted: false`, and the web
installer hides the board. No upstream release carries Lidar until
aslater3/LibreEcho#394 merges and [acceptance-test.md](acceptance-test.md) passes on the
owner-built chain. Until then the lab-build path is the install path, and the
published-release path applies once a release carries Lidar.

> [!WARNING]
> The boot-chain step writes the eMMC boot area. Read
> [boot-chain-safety.md](boot-chain-safety.md) first. In short: the install never writes
> BOOT1 (eMMC boot area 2), and the backup saves it; only `lidar-restore` writes it back,
> for the same unit whose recorded digest matches, then reads it back. `expdb` is written
> only by the installer's chain step,
> which runs `modules/lidar_chain.py` from BROM; keep any stock backup you take, because
> it is the only way back
> to stock. Once the chain is written, `expdb` holds the Kaeru stage: never write or
> erase it again, and never restore the stock `expdb` alone. The port's tools refuse
> an `expdb` that starts with the Kaeru magic `88 16 88 58`. Stop at any refusal
> instead of working around it.

LibreEcho guide links below point at the `feature/lidar-support` branch of the
LibreEcho fork, which holds the Lidar sections until it merges upstream.

## What you need

- A Linux host with Python 3, `adb`, `fastboot` and `pyusb`
  (`python3 -m pip install pyserial pyusb`; on Debian `python3-serial` and
  `python3-usb`). The installer refuses to start the Lidar chain step without
  `pyusb`.
- For `--build-lidar-chain`, the host also needs the Arm GNU Toolchain 15.2.Rel1 with
  both the `arm-none-linux-gnueabihf-` and `arm-none-eabi-` programs on `PATH`, plus
  `git`, `make` and `python3` with venv and pip. The installer refuses before cloning
  anything when one is missing.
- A way to reach the USB pads on the base board: see the LibreEcho guide's
  [Equipment](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#equipment)
  section.
- The boot-chain inputs, which you build or read on your own machine. Nothing here
  is downloaded as a binary release:
  - **Kaeru and Koboreru** are built from source at pinned commits from the unit's
    own `lk_a` and `tee1`, which the lab backup reads over BROM. The product
    installer's `--build-lidar-chain` route does this after its own backup;
    [tools/lab-build.py](../tools/lab-build.py) `boot-chain` builds the same images
    separately for lab inspection and records.
  - **The 2019 preloader** (`preloader.img`, BOOT0 area 1) comes from the unit's own
    BOOT0, or from a file the owner supplies with `--lidar-preloader`. Both routes refuse
    anything that does not match the pinned sha256
    `fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45`; the installer
    then runs `modules/lidar_chain.py` to write it. Converting a unit that holds the 2023
    build changes a preloader that enforces RPMB anti-rollback, so the installer warns
    and requires the full boot-area backup first. Writing any other preloader generation
    can brick the chain.
  - No unit has yet been confirmed to pass both gates: the pinned 2019 preloader in
    its own BOOT0 and `lk_a`/`tee1` matching a reviewed donor, or an owner-supplied
    preloader that matches the pin.

`tools/lab-build.py boot-chain` and the product installer refuse a stock `lk_a` or `tee1`
whose sha256 is not in the reviewed donor table `release/lidar-donors.json` (the product
fork carries the table, and the product installer embeds the same digests as
`LIDAR_DONORS`).
To have a new firmware version reviewed, open an issue at
[aslater3/LibreEcho#394](https://github.com/aslater3/LibreEcho/issues/394) with the
firmware version and the two digests only; never attach the dump, a path or a serial
number.

### Enter BROM

A stock Lidar has no fastboot, so every install starts in the MT8167 boot ROM (BROM):

1. Unplug the power adapter.
2. Connect the USB pads to the host.
3. Hold the **Action** button and plug the power in while still holding it.
4. Run `lsusb`. BROM shows as `0e8d:0003`; a normal boot shows `0e8d:2000`. If
   nothing shows, unplug the power, re-seat the connection and repeat.

The LibreEcho guide's
[Echo Plus 2nd Gen connection section](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#echo-plus-2nd-gen-lidar)
has the same steps with more detail.

## What the installer does to the boot chain

The installer's Lidar route is `--build-lidar-chain`; the prepared-directory
`--lidar-chain` route has been removed. On a stock unit the installer runs the lab gate
order with its own tools: `identify` over BROM, a full boot-chain `backup`, a `check` that
the backup's BOOT0 holds the pinned 2019 preloader or that a supplied `--lidar-preloader`
matches it, and its `lk_a`/`tee1` are reviewed donors, the restore `drill`, and the
`stock-boot` confirmation. Its backup goes to
`--lidar-backup-dir`, or by default
`~/.local/state/libreecho-installer/lidar-backup/<install-id>`, outside any git checkout;
it refuses a directory inside one. When that directory already holds a verified backup
manifest the installer verifies and reuses it, then still runs the check, the drill and
the stock-boot gate.

After the gates it builds the chain from that backup. It copies BOOT0 area 1 as
`preloader.img`, or takes the file given with `--lidar-preloader`, only when it matches
the pinned 2019 digest, and builds Kaeru and
Koboreru from the backup's own `lk_a` and `tee1` at pinned commits, refusing a donor
outside the reviewed table. It then runs `modules/lidar_chain.py` from BROM, which writes
Kaeru (the fastboot bootloader) into `expdb`, Koboreru (the TEE payload) into `tee1`, and
the signed 2019 preloader into BOOT0 area 1 with sector 0 last, verifying each readback.
It must end with the line `AMONET LIDAR CHAIN WRITTEN`. The installer then waits for Kaeru
fastboot to report product `LIDAR` and flashes LibreEcho into `boot_a`, `boot_b` and
`userdata`.

A unit already on the Kaeru chain starts in fastboot (hold **Action** at power-on)
and skips the chain step.

## Install a published release

Follow the LibreEcho installation guide in order:

1. [Download and verify the release](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#1-download-and-verify-the-release).
   The tag must be a product-wide `radar-puffin-*` tag, and the assets it carries are named `libreecho-lidar-*`.
2. [Enter BROM](#enter-brom).
3. [Run the installer](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#3-run-the-installer)
   with the Lidar command:

   ```sh
   ./run-one-shot.sh "$TAG" --target lidar \
     --build-lidar-chain \
     --fastboot-serial auto --slots both --execute-hardware \
     --accept-unaccepted-target
   ```

   `--target lidar` is needed only because a stock Lidar has no fastboot identity
   yet. `--accept-unaccepted-target` is needed because the Lidar descriptor keeps
   `hardware_accepted: false`; the installer otherwise refuses the target before any
   device operation. `--build-lidar-chain` makes the installer run its own identify,
   backup, check, restore drill and stock-boot gate, then build the chain from that backup,
   as described in
   [What the installer does to the boot chain](#what-the-installer-does-to-the-boot-chain).
4. Continue with the guide's
   [first boot and setup](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#5-first-boot-and-setup),
   then [Check the install](#check-the-install).

If the installer refuses the archive or the unit, see the guide's
[troubleshooting](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/README.md#troubleshooting)
section. Where Lidar differs from the other targets,
[lidar.md](https://github.com/TomGrozev/LibreEcho/blob/feature/lidar-support/docs/install/lidar.md)
has the detail.

## Install a lab build

This path builds LibreEcho from this repository's integration worktrees and runs
extra safety gates before the installer: a full stock backup, a restore drill that
rewrites the stock bytes and checks them, and a check that the unit still boots
stock firmware. [tools/lab-install.py](../tools/lab-install.py) runs the gates
(from [tools/lidar_lab.py](../tools/lidar_lab.py)) and then the same one-shot
installer as above.

### 1. Prepare the workspace

The lab OTA builds in a pinned container. The install handoff builds the boot chain on
the host with `--build-lidar-chain`, so the Arm GNU Toolchain from
[What you need](#what-you-need) must be on `PATH`. The workspace also needs `podman`,
`python3.11`, `rsync` and about 20 GB of free disk (see
[BUILDING.md, "Host prerequisites"](../BUILDING.md#host-prerequisites)).

```sh
git clone https://github.com/TomGrozev/libreecho-lidar-port && cd libreecho-lidar-port
python3 tools/workspace.py init
```

Run every command below from the repository root. Keep one session directory per
unit under `private/` (gitignored), for example `private/unit1`; it holds the
reports and log.
[tools/lab-install.py](../tools/lab-install.py) accepts a session directory only
under `private/`; it refuses any other path, because the session holds Amazon
firmware read from the unit and never publishes. The stock backup is taken
outside the checkout instead, under
`~/.local/state/libreecho-lab/<session>/backup` (`LIBREECHO_LAB_BACKUP_ROOT`
overrides it), because the product installer refuses a backup directory inside a
git checkout. The files read from the unit are Amazon firmware: never commit or
share the `.bin` and `.img` files.

### 2. Build the lab OTA

```sh
python3 tools/workspace.py keygen
python3 tools/lab-build.py build --version <X.Y.Z>
```

The signed build lands in `work/builds/v<X.Y.Z>/`; `release/` inside it is the
complete installable asset set. The `provenance.json` field `release` is the release tag
you pass in the next step. [BUILDING.md](../BUILDING.md)
has the detail.

### 3. Run the gates and install

[Enter BROM](#enter-brom) again, then do a dry run, and then the real run:

```sh
python3 tools/lab-install.py private/unit1 \
    --release-dir work/builds/v<X.Y.Z>/release --release-tag <tag> --dry-run

python3 tools/lab-install.py private/unit1 \
    --release-dir work/builds/v<X.Y.Z>/release --release-tag <tag> --yes
```

The handoff builds the chain with `--build-lidar-chain` and passes
`--lidar-backup-dir ~/.local/state/libreecho-lab/unit1/backup` (or the
`LIBREECHO_LAB_BACKUP_ROOT` location), so the product installer verifies and
reuses the lab backup instead of taking a second one. There is no `--preloader`
option: the preloader comes only from that backup's BOOT0, and a unit whose
BOOT0 does not hold the pinned 2019 image is unsupported.

To install a published release with the same gates, replace `--release-dir` and
`--release-tag` with `--published <tag>`.

The run goes through these stages and stops at the first refusal:

1. `identify` checks the chip (`0x8167`), the eMMC and boot-area geometry, and the
   GPT layout.
2. `backup` saves `boot0`, `boot1`, both GPT tables, `lk_a`, `tee1` and `expdb` to
   the external backup directory with a manifest, reading each twice. The reports
   stay in the session directory.
3. `check` refuses a unit whose own BOOT0 is not the pinned 2019 preloader or whose
   `lk_a`/`tee1` is not a reviewed donor, before the drill writes.
4. `drill` writes those same bytes back to `gpt`, `gpt_backup`, `expdb`, `tee1` and
   BOOT0 (sector 0 last) and checks each readback. BOOT1 is only read.
5. `stock-boot` asks you to remove power, power on without USB, confirm the unit
   boots its stock firmware, then return it to BROM. It asks you to type a
   confirmation token.
6. The handoff runs the one-shot installer with `--build-lidar-chain` and
   `--lidar-backup-dir <external backup>`. The installer verifies and reuses the
   backup, copies its BOOT0 area 1 as the preloader only when it matches the
   pinned 2019 digest, builds Kaeru and Koboreru from the backup's `lk_a` and `tee1` at
   pinned source commits, runs `modules/lidar_chain.py` from BROM, and flashes
   LibreEcho, as in
   [What the installer does](#what-the-installer-does-to-the-boot-chain).

### Reruns and recovery

- The gates assume a stock unit: `backup`, `drill` and `stock-boot` read and
  rewrite stock boot-chain contents. Rerun the lab path only on a unit that
  still boots stock firmware. A unit already on the Kaeru chain starts in
  fastboot (hold **Action** at power-on) and skips the chain step, so a
  reinstall there runs the installer alone.
- If a stage refuses or fails, keep the session directory, fix the cause, and
  rerun with the same session path so the reports stay together. Every write
  stage verifies its readback before the next stage starts.
- To reinstall LibreEcho over an existing install, rerun the installer step
  (`--reinstall` on the one-shot installer); the boot-chain step does not run
  again. The LibreEcho guide's troubleshooting section lists the recovery
  routes for each failure.
- Each real run writes the device, so approve each one separately, as
  [boot-chain-safety.md](boot-chain-safety.md) requires.

## Check the install

```sh
adb devices
adb shell cat /etc/libreecho/target
adb shell cat /data/libreecho/update/boot-health
adb shell dmesg | grep -E 'Oops|BUG:|panic' || echo "no panic lines"
```

`/etc/libreecho/target` reads `target_id=lidar` and `hw_profile=lidar@1`;
`boot-health` reports `state=confirmed` on the expected slot; `dmesg` has no panic
lines. A slot that fails to boot three times falls back to the other slot; check
`/data/libreecho/update/boot-history` for what happened.

## What to send back

[acceptance-test.md](acceptance-test.md) maps each acceptance item to the evidence
to return. In short: the session-directory reports (identify output, backup
manifest, drill report, stock-boot report, install readback), the build's
`SHA256SUMS` and `provenance.json` for a lab build, the installer log, the
boot-state files pulled over adb, and a short note of what worked and what
refused. Do not include `.bin` or `.img` files, device serials, MAC addresses or
Wi-Fi credentials.

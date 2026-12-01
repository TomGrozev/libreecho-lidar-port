# Acceptance test on a second unit

This page is for an external tester with a second Echo Plus 2nd Gen. It maps
the final acceptance checklist in [plan.md](plan.md) to the two install paths
in [install-new-lidar.md](install-new-lidar.md) and names the evidence to send
back. The port has run on one development unit; this is the first end-to-end
run on another unit.

> **Hold.** The upstream owner has told the second-unit tester to keep both units stock
> and write nothing to either unit until the install steps are settled. **Do not run
> either install path** (published release or lab build) until the owner lifts this
> hold. Reading the guide and preparing your environment is fine; no write and no install.

Read the install guide first. It carries the warnings, the safety rules and
the exact commands. Stop at any refusal or any nonzero exit and report it. Do not
work around a refusal.

## Which path

When the owner lifts the hold, both paths end at
[Check the install](install-new-lidar.md#check-the-install)
and return the same evidence. Pick one:

- **Published release**: the guide's
  [Install a published release](install-new-lidar.md#install-a-published-release)
  path. You still run the installer with `--build-lidar-chain` from this unit's backup
  as in [What you need](install-new-lidar.md#what-you-need), but you do not build a
  lab OTA.
- **Lab build**: the guide's
  [Install a lab build](install-new-lidar.md#install-a-lab-build) path. You
  build the OTA from a fresh clone and the lab gates (backup, `check`, restore drill,
  stock boot) run before the installer. `check` refuses a unit unless its BOOT0 holds the
  pinned 2019 preloader and its `lk_a`/`tee1` are reviewed donors. This is the path the
  development unit is intended to use; `--build-lidar-chain` has not run on a device yet,
  and the lab path produces the full report set.

If the hold has lifted and you have neither a lab build nor a release tag, build the
lab OTA as in the lab-build path.

## Evidence kinds

Label every result as host, CI, image or hardware. A hardware claim needs a
capture from the unit.

- Host: a command that ran on your workstation, with its output.
- CI: a workflow run URL. The maintainer supplies these.
- Image: a digest or verifier result for a built image or OTA bundle.
- Hardware: a device observation: a log, an API response, a photo or a
  recording.

## What to send back

One directory with:

1. The session directory reports from the install guide: the `identify`
   output, the `check` output, `backup-manifest.json` with its hashes, `drill-report.json`
   and `prepare.jsonl`. Leave out the `.bin` and `.img` files: they are Amazon firmware.
2. The installer log from the install step.
3. The update state pulled over adb: `/data/libreecho/update/boot-health`,
   `boot-history`, `installed` and `state`.
4. For a lab build: `SHA256SUMS` and `provenance.json` from the build that
   was installed. For a published release: the release tag you installed.
5. The API captures, photos and notes named in the table below.
6. A short note of what worked, what refused, and the exact commands.

Remove serials, MAC addresses and Wi-Fi credentials before you share
anything.

## Checklist to evidence

| Checklist item | Where in the install guide | Evidence to send back | Kind |
| --- | --- | --- | --- |
| Installation from BROM through the installer | [Enter BROM](install-new-lidar.md#enter-brom), then the lab path or the published-release path | The `identify` output and the installer log showing `product: LIDAR` | host and hardware |
| Boot-chain backups with a passing restore drill | Lab path install stage (`backup`, `drill`) | `backup-manifest.json`, `drill-report.json`, and a note that the unit booted stock after the drill | host and hardware |
| Recovery and reinstall | [Reruns and recovery](install-new-lidar.md#reruns-and-recovery) | The rerun log and `boot-history` | host and hardware |
| OTA updates | The install step, then [Check the install](install-new-lidar.md#check-the-install) | `boot-health` with `state=confirmed`, `boot-history`, `installed` and `state` | image and hardware |
| Networking | [Check the install](install-new-lidar.md#check-the-install) | The `adb` output and a `GET /api/v1/network` capture; note DHCP, DNS and one access point | hardware |
| UI | The device's web setup page | Photos of the setup page and the Device page; note which views loaded | hardware |
| Audio playback | Use the device | A note that you heard the cues and the validation tones, with the volume steps you used | hardware |
| Microphones | Use the device | One voice capture, a note for each of the 7 lanes, and the `tinycap` output if you have it | hardware |
| Buttons and LEDs, privacy latch | Use the device | Photos of the ring at boot and while latched, and the output of each button test | hardware |
| Evidence separated into kinds | all | Your directory with every result labelled host, CI, image or hardware | host, CI, image, hardware |
| No proprietary data in the return | all | Your confirmation that serials, MACs, keys and credentials are removed | host |
| Licensed components with complete source | the build or release you installed | `provenance.json` and `SHA256SUMS` | image |

## Before you start

- Use a stock unit that has never run this port. Write down its model, region
  and stock build string.
- Have the USB pads, a data cable and a Linux host with the tools in
  [What you need](install-new-lidar.md#what-you-need).
- Keep the stock backup. It is the only way back to stock.
- Reruns follow the guide's
  [Reruns and recovery](install-new-lidar.md#reruns-and-recovery) section:
  rerun the lab gates only on a unit that still boots stock, and keep one
  session directory per unit under `private/`.
- Do not send the unit, the USB adapter or the storage with your data.

## If a step fails

Report the stage, the exit code, the log and the unit state. A failed install
can leave the unit in Kaeru fastboot; the install guide's
[Reruns and recovery](install-new-lidar.md#reruns-and-recovery) section and
the LibreEcho guide's troubleshooting section say what each failure allows.
Do not retry a refused stage with different inputs.

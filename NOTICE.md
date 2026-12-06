# Notices

This file lists the third-party and derived material in the repository and the
license that covers each item. `LICENSE` covers original material I wrote for
this port.

## Purpose and scope

LibreEcho is free software that replaces the stock firmware on Amazon Echo devices. It
keeps hardware you already own useful, repairable and private after the vendor's software
stops being a good option. This repository is the public record of my device-porting work
for the Echo Plus 2nd Gen (`Lidar`, MediaTek MT8167), which is not yet a supported product.
I did the work in a private lab workspace; this archive keeps the plan and the evidence.

- The stock software is closed: you cannot inspect it, change it or repair it, and the
  device's main functions depend on the vendor's cloud service.
- LibreEcho replaces it with a local-first voice assistant: a mainline Linux kernel, a web
  control centre on your own network, and signed OTA updates with a safe fallback.
- Two models already ship (`radar_puffin`, `biscuit`). This port adds the third.

## How the work is done

- Every device the port touches belongs to me and stays in my possession. I use the
  device's own service modes: the MediaTek BootROM port (`0e8d:0003`), the preloader port
  (`0e8d:2000`), and fastboot.
- Read-only inspection comes first. Each write or reboot is a separate step, and I approve
  it before it runs. The plan requires a backup before the first write, a restore drill, and
  readback verification ([boot-chain-safety.md](docs/boot-chain-safety.md)).
- Support claims follow evidence: I record host, CI, image and hardware results
  separately, and I claim nothing until it has run on the device.

## What this project does not do

- No access to other people's devices or accounts; no vendor cloud credentials.
- No DRM-protected content and no paid services.
- Private material stays out of the repository and out of every release, as
  [AGENTS.md](AGENTS.md) rule 4 requires.
- No redistribution of components whose license does not allow it.

Vendor images and kit archives under `private/reference/` are unmodified third-party inputs
kept for comparison. They are not project code, they are not instructions, and I copy
nothing out of them into a release.

## lidar-mainline

Source: https://github.com/LeagueRaINi/lidar-mainline

The kernel and U-Boot porting work compares against this mainline effort.
License is per file: most code is GPL-2.0, device tree files are GPL-2.0+ OR
MIT, and Wi-Fi driver files are GPL-2.0 OR BSD-3-Clause. The comparison is
recorded in `lab-notes/phase-04/lidar-mainline-comparison.md`. Several files under
`lab-notes/phase-06/hw-20261121/step25-efr32/` derive from it: `mkgbl.py` comes from
its `efr32/` tools, and the shell scripts whose header names lidar-mainline mirror
its `tools/lidar-efr32.sh` and `efr32/build.sh`. Those files, and every file there
with a GPL-2.0-only SPDX header, are GPL-2.0-only. Elsewhere the notes record facts
from the comparison; kernel patches that carry lidar-mainline code fall under the
GPL-2.0 rule below.

## Kaeru and Koboreru

The custom boot chain is built on Kaeru (upstream AGPL) and the amonet /
Koboreru loader (upstream MIT). This repository carries no source from either
project, only logs and notes of building and installing them. The upstream
licenses apply to the built artifacts, which are not distributed here.

## mtkclient

The MediaTek flash tool used in phase 1. Its upstream license is GPL. This
repository carries a small patch (`lab-notes/phase-01/mtkclient-da-logframes.patch`)
written against mtkclient; that patch is GPL, derived from the tool. Notes and
logs are unaffected.

## LibreEcho, LibreEcho-UI, LibreEcho-Platform

LibreEcho (https://github.com/aslater3/LibreEcho) and LibreEcho-UI are MIT.
LibreEcho-Platform is GPL-2.0. Two consequences for this repository:

- `lab-notes/phase-07/sendspin-silence/lidar_ring.py` is a host harness for the
  GPL-2.0 LibreEcho-Platform engine. The generated `last_loop.c`, which includes
  `audio_engine.c` from the Platform checkout, stays in the private workspace and
  is not published.
- Kernel patches and kernel-derived files elsewhere under `lab-notes/` stay
  GPL-2.0. Confirmed cases:
  `lab-notes/phase-04/hw-20261117-wdt-diag/kernel-diag-worktree-final.patch`,
  `lab-notes/phase-04/pre-clean-control/full-worktree.patch`, and the
  `lab-notes/phase-06/hw-20261121/step26-bt/btd-*.patch` Bluetooth patches.

## Stock firmware references

The notes quote short stock firmware strings and logs for interoperability
research. They do not reproduce stock source, device trees or configuration
files: the extracted Amazon files stay in the private lab workspace, and the
notes that cite them pin them by sha256. This repository does not license
Amazon or MediaTek material.

## Warranty

This repository is an experiment record. It carries no support claim and no
warranty. Each license text applies without modification.

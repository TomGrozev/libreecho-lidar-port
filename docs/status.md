# Project status

This is the status of the Lidar port on 2026-11-29. "Works" means I demonstrated it on the
one development unit. It is not a support claim and not a release. Lidar is experimental:
the target descriptor keeps `hardware_accepted: false`, so the web installer hides the board
and the stable release route refuses the target.

The phases and their gates are in [the port plan](plan.md). Each phase record under
[lab-notes/](../lab-notes/README.md) holds the commands, logs and outcomes behind the
statements below.

## Phase gates

| Phase | Name | State | Gate evidence |
| --- | --- | --- | --- |
| 0 | Experimental workspace | done, 2026-11-10 | [notes](../lab-notes/phase-00/notes.md) |
| 1 | Read-only boot-chain inventory | done, 2026-11-10 | [notes](../lab-notes/phase-01/notes.md) |
| 2 | Boot-chain construction and restore tooling | done, 2026-11-10 | [notes](../lab-notes/phase-02/notes.md) |
| 3 | Boot chain and fastboot | done, 2026-11-15 | [notes](../lab-notes/phase-03/notes.md) |
| 4 | Kernel and DTB bring-up | done, 2026-11-17 | [README](../lab-notes/phase-04/README.md) |
| 5 | Platform, install, recovery, OTA | done, 2026-11-21 | [README](../lab-notes/phase-05/README.md) |
| 6 | Hardware and core feature bring-up | done, 2026-11-22 | [README](../lab-notes/phase-06/hw-20261121/README.md) |
| 7 | Product integration and production tooling | in progress | [README](../lab-notes/phase-07/README.md) |
| 8 | Validation and PR preparation | in progress | [notes](../lab-notes/phase-08/wifi-slowdown-20261126/notes.md) |

## What works on hardware

| Area | Status | Evidence |
| --- | --- | --- |
| Custom boot chain | I installed the chain from the reference kit's hardware-proven Kaeru and Koboreru stages, after a stock backup, restore drill and readback checks. That reference-kit install wrote the full 4 MiB BOOT0, so the 2019 image's zero-filled area 2 replaced the unit's identity bytes; the original area-2 content survives only in the saved stock backup (phase-02 and phase-03 records). Current tooling writes BOOT1 area 2 only in a stock restore, from a backup of the same unit whose recorded digest matches, followed by a readback. The owner-built chain that now replaces the kit (Kaeru and Koboreru built from the unit's own `lk_a`/`tee1`, preloader from the unit's own BOOT0 or an owner-supplied 2019 image) is not yet hardware-proven. | [phase-03](../lab-notes/phase-03/) |
| Kernel | Source-built ARM64 kernel (6.18 LTS on `upstream/feature/linux-6.18-0.15` plus the Lidar branch) boots from a boot slot. | [step 3-9](../lab-notes/phase-06/hw-20261121/) |
| Wi-Fi | MT7668 SDIO driver ported to 6.18; DHCP, DNS, link flap and supplicant restart pass. Association is pinned to the first BSS, and DHCP is one-shot. | [step11-net](../lab-notes/phase-06/hw-20261121/step11-net/) |
| Bluetooth | Mainline `btmtksdio`; my phone paired, A2DP and AVRCP worked. | [step26-bt](../lab-notes/phase-06/hw-20261121/step26-bt/) |
| Audio playback | Two-way speaker through the TLV320 AIC32x4 with Amazon's crossover biquads; volume cues and music heard on the product path. | [step16-audio](../lab-notes/phase-06/hw-20261121/step16-audio/), [step21-cue](../lab-notes/phase-06/hw-20261121/step21-cue/), [step22-drain](../lab-notes/phase-06/hw-20261121/step22-drain/) |
| Microphones | All 7 microphones capture; each lane verified by a per-mic rub test. | [step17-mics](../lab-notes/phase-06/hw-20261121/step17-mics/) |
| Buttons and LEDs | Volume, mute and Action keys; 36-channel LED ring, volume meter, mute ring, boot animation. | [step18-buttons](../lab-notes/phase-06/hw-20261121/step18-buttons/), [step19-flash](../lab-notes/phase-06/hw-20261121/step19-flash/) |
| Privacy latch | While latched, capture is exactly zero on every lane and the ring shows steady red; capture returns on release. | [step17-mics](../lab-notes/phase-06/hw-20261121/step17-mics/), [step19-flash](../lab-notes/phase-06/hw-20261121/step19-flash/) |
| UI and control API | Web setup page, bootstrap and authenticated API pass; the LibreEcho feature sweep passed with classified gaps. The sweep predates microWakeWord, and Spotify Connect stays absent. microWakeWord ran on the device and works (owner report, 2026-11-29); it ships as a separate topic, not in the Lidar target. | [step13-ui](../lab-notes/phase-06/hw-20261121/step13-ui/), [step29-features](../lab-notes/phase-06/hw-20261121/step29-features/) |
| OTA, A/B updates | True A/B with LK tries fallback; install, health confirm and forced rollback pass, including over Wi-Fi without USB. v0.2.73 was installed and booted on 2026-11-29 (owner report). | [phase-05](../lab-notes/phase-05/), [wifi-dev-updates](../lab-notes/phase-06/wifi-dev-updates/) |
| Voice | Wake word and speech-to-text run on the device. Home Assistant voice commands were confirmed on the device at v0.2.23 (corrected phase record; the 2026-11-21 session note said otherwise). microWakeWord is a separate topic; it ran on the device (separate owner report, 2026-11-29). The two were not tested together. The online assistant reply needs internet and was not tested. | [step24-voice](../lab-notes/phase-06/hw-20261121/step24-voice/), [step29-features](../lab-notes/phase-06/hw-20261121/step29-features/) |
| EFR32 radio (Zigbee/Thread) | Experimental. The Gecko bootloader answered, and the OpenThread RCP and stock Zigbee NCP each ran. The Thread service is packaged in v0.2.68 (image evidence only) and has never run on the device; the radio work stays on the `feat/lidar-radio` branches on the forks as draft pull requests and is not in the integration build. | [step25-efr32](../lab-notes/phase-06/hw-20261121/step25-efr32/) |

## What does not work, or is unproven

- A second unit has not gone through the install guide end to end. An external tester runs
  [acceptance-test.md](acceptance-test.md) on it. The chain write from
  `--build-lidar-chain` has passed host tests only and has never run on a device; the lab
  gates run from [tools/lab_install.py](../tools/lab_install.py) and passed dry runs only
  ([prep-command](../lab-notes/phase-07/prep-command.md)).
- The boot chain built from source is not hardware-proven. The earlier normal-boot failure was
  inconclusive ([phase-03 notes](../lab-notes/phase-03/notes.md), "Limitation").
- The expdb guard has no hardware run: neither its refuse path nor its accept path has
  fired on a device. The 2026-11-26 session read the expdb bytes over ADB only
  ([expdb-guard](../lab-notes/phase-07/expdb-guard.md),
  [hw-2026-11-26 notes](../lab-notes/phase-07/hw-2026-11-26/notes.md)).
- Hosted CI runs on the forks. The Linux `checks.yml` lane passes for the Lidar branch and
  `parity.yml` fails by design (byte-identical comparison with `aslater3`). The LibreEcho
  `release-gate` workflow passes; `build-release` builds only `aslater3` sources from
  `main`/`release/*`. The UI and Platform workflows filter out the topic branches, and
  Actions is disabled on `kaeru`, `LibreEcho-Installer-Web` and `amonet-koboreru`
  ([hosted-ci](../lab-notes/phase-07/hosted-ci.md)).
- A software microphone mute turns the ring red but leaves the mute-button lamp dark; only
  the hardware latch lights it. I decided to keep this behavior
  ([mute-lamp](../lab-notes/phase-07/mute-lamp.md)).
- Internet features (online assistant reply, radio, news, NTP) were not tested because the
  test network had no WAN ([feature sweep](../lab-notes/phase-06/hw-20261121/step29-features/result.md)).
- Spotify Connect is not in the image: no Spotify daemon was packaged
  ([feature sweep](../lab-notes/phase-06/hw-20261121/step29-features/result.md)).
- The board has no RTC. The last valid epoch is persisted across reboots, and NTP is still
  unverified ([feature sweep](../lab-notes/phase-06/hw-20261121/step29-features/result.md)).
- The unit does not roam between access points; a weak BSS made everything 10 to 18 times
  slower ([Wi-Fi slowdown](../lab-notes/phase-08/wifi-slowdown-20261126/notes.md)).
- The image matches upstream for SSH: the dropbear bundle is opt-in and off by default. No
  SSH-enabled build has run on hardware
  ([boot-shape decision](../lab-notes/phase-05/boot-shape-decision.md)).
- The topic branches are pushed to my forks; the generated base branches are not. The
  upstream adoption is tracked in aslater3/LibreEcho#394
  ([phase-07](../lab-notes/phase-07/README.md)). Merging the upstream pull request stack is
  the acceptance gate. The LibreEcho descriptor keeps `hardware_accepted: false` and the web
  installer hides Lidar; a later PR flips the flag after
  [acceptance-test.md](acceptance-test.md) passes on the owner-built chain. A
  second-unit run feeds that gate. The `amonet-koboreru` PR is written by the owner only,
  because upstream forbids AI-written code.

## Evidence kinds

I keep four kinds of evidence apart, and a hardware claim needs the last one:

- Host: a test or build on my workstation.
- CI: a pass in a repository workflow.
- Image: a verifier checking a built image.
- Hardware: a capture or observation on the Echo Plus 2nd Gen itself.

The install path is in [install-new-lidar.md](install-new-lidar.md); the safety rules are in
[boot-chain-safety.md](boot-chain-safety.md).

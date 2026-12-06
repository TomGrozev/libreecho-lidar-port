# PR review: titles and bodies, in open order

---

## 1. aslater3/LibreEcho-Platform: `fix/test-lab-paths` → `release/0.15.0` (ready)
**Title:** test: replace lab archive paths with self-contained references

The source-offer determinism fixture named a build host from the lab's home directory. A test that names one machine cannot run on another, so the fixture now uses a neutral build host and carries its own reference.

One file changes: `tools/mt8163-arm32/test_source_offer_tools.py`.

## Testing

Platform's MT8163 host tests ran to the environment baseline on the branch. The cases that need a host `busybox` or a WLAN interface do not run in this environment. No hardware test applies to a test fixture.

## Dependencies

None. One commit on `release/0.15.0`.

## Risk

This touches one test fixture and nothing else. If the fixture regressed, only the determinism test would fail, and other tests and builds would not notice.

Refs aslater3/LibreEcho#394

---

## 2. aslater3/LibreEcho-Platform: `fix/airplay-sysroot` → `release/0.15.0` (ready)
**Title:** fix(airplay): link the payload against the pinned sysroot

The AirPlay payload build failed in the bridge link step: `ld` could not find the sysroot's `libc.so.6`. The cross driver searched its own library directory before any sysroot, and the toolchain's linker script there names absolute paths that do not resolve under the dependency sysroot. Naming the sysroot's library directory on the link line lets the sysroot's own script win.

Shairport also failed on the ffmpeg pkg-config files. Their `Libs` were absolute archive paths, so `ld` resolved them against the host root and never reached the sysroot. The files now use `-L` and `-l`, which pkg-config prefixes with the sysroot.

The second commit fixes the flush test. Instead of writing a fixed total, it now feeds the scenario until the blocked engine's pipes refuse. This kernel's FIFOs accept 44 KB where `F_GETPIPE_SZ` reports 64 KiB, so a fixed 88 KiB total left the producer thread blocked.

The build contract test now fails when a bridge link drops the sysroot library directory.

## Testing

- The commit message records a full payload build with the real builder and the product build environment: nqptp, shairport-sync, both bridges and the runtime closure.
- Three consecutive runs of the whole bridge suite passed on the branch checkout.
- Platform's MT8163 host tests ran to the environment baseline. The host `busybox` and WLAN cases do not run here.
- No hardware test was run.

## Dependencies

None. The branch is two commits on `release/0.15.0`. `feature/lidar-support` merges it locally as part of `base/lidar-fixes`.

## Risk

The link line is shared by both existing targets, so a wrong sysroot would break the AirPlay payload in both images. The new build contract test catches that before an image ships.

Refs aslater3/LibreEcho#394

---

## 3. aslater3/LibreEcho-Platform: `fix/opus-link-sysroot` → `release/0.15.0` (ready)
**Title:** fix(ui): give the Opus link probe the staged cross as its sysroot

Autoconf's compiler probe links dynamically, and the staged cross compiler's glibc linker scripts name `/usr/arm-linux-gnueabihf` absolutely. The probe therefore only ever resolved inside the staged root. When the compiler sits under `<root>/usr/bin`, `build_opus.sh` now passes `<root>` as `--sysroot`. A system-wide cross under `/usr/bin` keeps its default behaviour.

The hosted runner and host builds both stage the cross under a temporary root, so both take the new path.

## Testing

- Platform's MT8163 host tests ran to the environment baseline on the branch. The host `busybox` and WLAN cases do not run here.
- The Opus configure probe itself was not run in this session.
- No hardware test applies.

## Dependencies

None. One commit on `release/0.15.0`. `feature/lidar-support` merges it locally as part of `base/lidar-fixes`.

## Risk

This only affects the UI Opus build on hosts that stage the cross. A host with a system-wide cross is unchanged.

Refs aslater3/LibreEcho#394

---

## 4. aslater3/LibreEcho-Platform: `fix/kernel-6.18-label` → `release/0.15.0` (ready)
**Title:** fix(emulation): report the 6.18 kernel the releases ship

The emulator profile and the on-image component catalogue still named the 6.1.178 kernel. The 0.15 Linux base is 6.18.65, so both now report the kernel the images are actually built against.

Two files change: `tools/mt8163-arm32/emulation/device-profile.json` and the core `COMPONENTS.json` licence bundle.

## Testing

Platform's MT8163 host tests ran to the environment baseline on the branch. The host `busybox` and WLAN cases do not run here. No hardware test applies to a metadata correction.

## Dependencies

None. One commit on `release/0.15.0`.

## Risk

No build input reads either value. The worst a wrong value could do is show the wrong kernel version in the emulator profile and the component catalogue.

Refs aslater3/LibreEcho#394

---

## 5. aslater3/LibreEcho-Platform: `feat/micro-wake-word` → `release/0.15.0` (ready)
**Title:** feat(wakeword): package microWakeWord models instead of the ONNX runtime

The wake payload now builds the microWakeWord runtime and ships its TFLite models. The reduced ONNX Runtime wake build and its operator list are gone.

What the branch does:

- `build_micro_wake_word.sh` stages pinned TFLM, flatbuffers, kissfft and eyalroz printf sources in a private tree and records the TFLM downloader stamps, so the Makefile never reaches the network. It builds `libtflm-micro.a` and `libmicrowakeword-frontend.a` for armv7-a hard float or the host.
- `micro_wake_word_operators.config` is the single 20-operator list. The generator emits the resolver registration and a C name check that the model validator calls.
- The archives are deterministic: two clean armhf builds produce the same hashes.
- The packager reads a models root of `<name>/<name>.tflite` plus `<name>/<name>.json`, hash-pinned for alexa and vad, installed under `usr/local/share/libreecho/wakeword`.
- The image builder and verifier require that layout and the Apache-2.0 licence bundle, and report the engine as `microwakeword-tflm`.
- The openWakeWord model licence and its CC-BY-NC copy leave with the models they covered.
- The OTA companion init fixture is refreshed from the UI wakeword scripts, so a pinned checkout without them still has the fallback.

## Testing

- The branch's build test builds the runtime twice under a dead proxy, compares the two archive hashes, links `micro_wake_word_smoke.cc` against the installed interface and runs the five v2 models under qemu-arm inside their manifest arenas.
- Platform's MT8163 host tests ran to the environment baseline. The host `busybox` and WLAN cases do not run here.
- The microWakeWord runtime itself ran on the development unit and worked (owner report, 2026-11-29); see docs/status.md. That run used a separately packaged payload, so it exercises the runtime this branch builds, not this branch's packaging end to end.

## Dependencies

None on `release/0.15.0`. The wake payload this branch produces is consumed by LibreEcho `feat/micro-wake-word` and UI `feat/wake-word-selection`; neither is needed to merge this PR.

## Risk

This changes wake word packaging, the wake payload licence set and image verification. A unit with the old payload reports the wake runtime as incomplete until the payload is rebuilt.

Refs aslater3/LibreEcho#394

---

## 6. aslater3/LibreEcho-Platform: `feature/lidar-support` → `release/0.15.0` (draft)
**Title:** feat(lidar): add the Echo Plus 2nd Gen platform target

This adds the platform half of the Lidar port. Lidar is the Echo Plus 2nd Gen, built on the MediaTek MT8167. The branch adds `tools/mt8167-arm64/` (target list, DTB verifier, recovery builder and verifier) and extends the shared MT8163 tools, initramfs scripts, bootctl, OTA manifest handling and audio engine.

What the target covers:

- **Profile and boot**: MT8167 platform profile with A/B boot support.
- **Radio**: MT7668 firmware layout and radio bring-up.
- **Userspace**: static wpa_supplicant and tinyalsa tools in the boot image.
- **Audio**: the Lidar audio profile, the AIC32x4 speaker chain, stock driver gain.
- **Verifier**: every in-image target parser runs, and every builder target id is covered.
- **Recovery**: the image builds without stock bytes; an opt-in SSH bundle like MT8163.
- **Network**: bgscan on new and saved Wi-Fi profiles.
- **Safety**: boot init maps the target, and slot confirm requires the Wi-Fi radio and a mapped target identity.

A unit with a weak access point leaves it through `bgscan="simple:30:-65:300"`; other targets keep the profiles the installer and wpa_supplicant write.

## Testing

- Platform's MT8163 host tests ran to the environment baseline on the branch. The only cases that do not run here need a host `busybox` or a WLAN interface; neither is present.
- The branch's DTB verifier tests and the recovery image tool tests run in that group.
- The v0.2.73 image built from these branches installed and booted on the development unit (owner report, 2026-11-29). docs/status.md lists what works on that unit: boot chain, kernel, Wi-Fi, Bluetooth, audio, microphones, buttons and LEDs, the privacy latch, UI, OTA and voice. The image builder and the new target parser as such have not been exercised against a device through this PR's own tooling.

Lidar stays experimental. The target descriptor keeps `hardware_accepted: false`, and a later PR flips it only after `acceptance-test.md` passes on the pinned v1.0.2 chain.

## Dependencies

Depends on upstream PR aslater3/LibreEcho-Platform#329 and the fork's `fix/test-lab-paths`, `fix/airplay-sysroot` and `fix/opus-link-sysroot`, merged locally as `base/lidar-fixes`. Open as a draft until those land. `feat/lidar-radio` builds on this branch.

## Risk

In code this is reversible, but running the installer or an OTA on a device is not, so that is where care is needed. The changes also touch shared MT8163 tools, initramfs and the audio engine, which the Radar and Biscuit images use; the test group covers those shared paths. The target is experimental and the installer hides it until it is accepted.

Refs aslater3/LibreEcho#394

---

## 7. aslater3/LibreEcho-Platform: `feat/lidar-radio` → `release/0.15.0` (draft)
**Title:** feat(lidar): ship the Thread border router with the EFR32 radio

This adds the radio half of the Lidar platform: the EFR32 tool, the OpenThread Border Router build and service, the boot device nodes the radio needs, and the verifier checks for them.

- `tools/mt8163-arm32/efr32/lidar-efr32.c` is the static ARM32 radio tool.
- `tools/mt8163-arm32/otbr/` carries the OTBR source lock and the two build scripts.
- `tools/mt8167-arm64/thread/libreecho-threadd` is the boot-side service.
- The boot init creates the `ttyS2` and `gpiochip` nodes the radio needs.
- The recovery image builder and verifier stage and check the radio and the Thread service.

The radio is part of the Lidar image only.

## Testing

- Platform's MT8163 host tests ran to the environment baseline on the branch. The host `busybox` and WLAN cases do not run here.
- No hardware test covers this PR. The EFR32 firmware, the OTBR build and the Thread service have never run on a device. On the development unit the Gecko bootloader answered and the OpenThread RCP and stock Zigbee NCP each ran (docs/status.md, experimental); the packaged Thread service has not.

## Dependencies

Depends on `feature/lidar-support` in this fork. Open as a draft until that lands.

## Risk

This only affects the Lidar recovery image and its verifier. The radio firmware and the Thread service enter arm64 Lidar images alone; other targets keep their current image set. If the radio setup were wrong, Lidar images would lose Thread and Zigbee, and nothing else would change.

Refs aslater3/LibreEcho#394

---

## 8. aslater3/LibreEcho-UI: `fix/buttond-privacy-latch` → `release/0.15.0` (ready)
**Title:** fix(buttond): drive KEY_MICMUTE through the privacy latch

buttond handles the hardware mute key, and on this hardware that key reports `KEY_MICMUTE` while also flipping the kernel's privacy latch (`/sys/devices/platform/amz-privacy/privacy_state`). This PR changes how buttond reacts to it. The old code toggled the software mute on the press itself, which raced the poll that watches the latch: the poll re-asserted mute after the press had released it, and the press's last write could land after the latch dropped, leaving capture muted with no way to unmute it from the key.

`KEY_MICMUTE` now behaves like `KEY_MUTE` and `KEY_POWER`: when the latch is readable, buttond follows what the kernel says; when it is not, buttond falls back to toggling the software mute as before.

## What changes

- The mute-key handler reads the privacy latch and follows its state instead of toggling on press.
- Boards without the latch keep the old software toggle, so nothing changes there.

## Testing

- The branch's buttond test covers the latch-following path without a toggle.
- The per-branch test run passes (`tests/run_tests.sh`).
- I have not exercised this branch's path on a device. The latch itself is proven on hardware: while latched, capture is exactly zero on every lane and the ring shows steady red (phase-6 bring-up). What has not run is the key press going through this new follow-the-latch handler.

## Dependencies

None. One commit on `release/0.15.0`.

## Risk

The change touches the hardware mute key on boards that expose the privacy latch. If the latch read fails or reports stale state, mute could be wrong until the next poll. Boards without the latch are unaffected.

Refs aslater3/LibreEcho#394

---

## 9. aslater3/LibreEcho-UI: `fix/timed-epoch` → `release/0.15.0` (ready)
**Title:** fix(timed): persist the last valid epoch on boards without an RTC

The Echo Plus 2nd Gen has no RTC (real-time clock), so a fresh boot starts with no idea of the wall time until NTP answers. This PR makes the timed daemon save the last valid synced time to userdata and restore it at startup. The unit then boots with a plausible clock instead of a very old one.

A missing RTC is no longer reported as an error, and only boards without an RTC write the file, so boards that do have one keep their current path. A fresh boot still never claims an earlier session's NTP sync; the restored clock is reported as "persisted", and `docs/TIMEKEEPING.md` records that distinction.

## Testing

- The epoch test is part of the UI suite, and the per-branch test run passes.
- On the development unit, which has no RTC, the persisted epoch survives reboots; this was checked during the feature sweep. NTP after a restore is still unverified, because the test network had no WAN.

## Dependencies

None. One commit on `release/0.15.0`.

## Risk

The change touches time reporting and the userdata file on boards without an RTC. A corrupt restore file would give the unit a stale clock until NTP fixes it. Boards with an RTC are unaffected.

Refs aslater3/LibreEcho#394

---

## 10. aslater3/LibreEcho-UI: `fix/config-import` → `release/0.15.0` (ready)
**Title:** fix(api): keep running integrations when restoring a configuration

Configuration import rejected every backend except the mock, which meant a device could export its settings and then fail to restore them. This PR makes import run on any backend.

The fix is in how the `integrations` field is treated. That field carries bit 0 for Home Assistant and bits 8, 16, 32 and 64 for Bluetooth, AirPlay, Spotify and Sendspin. Each of those handlers starts its service as well as setting the bit, and import cannot start services. So import now leaves the device's own values for exactly those bits and imports every other bit of the field. A restore can then no longer report an integration whose service it never started. The mock backend still applies the whole field, because it simulates those services.

## Testing

- A new test drives the exporter and importer through a Linux-mode backend and covers both the masked bits and the owner-only file mode. It runs from `tests/run_tests.sh`.
- The per-branch test run passes.
- Not tested on hardware.

## Dependencies

None. One commit on `release/0.15.0`.

## Risk

The change touches configuration restore on every backend. The behaviour difference is intentional: an imported integration bit that belongs to a running service is now preserved instead of overwritten. If a backend ever gains the ability to start services during import, this mask will need revisiting.

Refs aslater3/LibreEcho#394

---

## 11. aslater3/LibreEcho-UI: `feat/wake-word-selection` → `release/0.15.0` (draft)
**Title:** feat(waked): select and run microWakeWord wake words

This PR makes waked (the wake-word daemon) run microWakeWord as its only wake engine, replacing the ONNX engine. The microWakeWord models are much lighter, which is what a device like this needs, and the engine and its models are packaged separately by Platform's `feat/micro-wake-word` PR.

## What changes

- Models are uploaded through the API and the web UI, validated, and stored under the waked data directory. You can then pick one from Home Assistant. Sliding-window decoding follows the microWakeWord rule.
- Classifier uploads accept LayerNorm bodies and If-wrapped outputs, which real exported models use.
- The engine reports one outcome per block against a cutoff locked at load, so a model reload cannot change the threshold mid-stream.
- `init/libreecho-waked.init` builds its argument line instead of rewriting it with `sed`. An `ARGS` pinned in `/etc/default` still gets the stock-model fallback, and the payload model tree and the selected model directory are separate variables.
- Deleting a wake model removes every file in its folder, so a folder left behind by an earlier release's openWakeWord models can be removed. The listing names such folders as openWakeWord models.
- The fake waked daemon test now waits for the daemon to write its argv, so a slower host does not read an empty file.

## Dependencies

The branch sits on upstream PRs aslater3/LibreEcho-UI#577 and #580, merged locally as the wake-word base. At runtime it needs Platform's `feat/micro-wake-word`, which supplies the engine plus the alexa and vad models the init script requires. Open as a draft until #577 and #580 land. A unit without the payload reports an incomplete wakeword runtime and has no wake word.

## Testing

- The per-branch test run passes (`tests/run_tests.sh`), including the waked init and model reload tests.
- microWakeWord itself has run on the device and works (owner report, 2026-11-29). The upload, validation and selection flow in this branch has not been exercised on hardware.

## Risk

The ONNX wake engine is gone from waked, so a payload without the microWakeWord runtime leaves the unit with no wake word instead of falling back. The change also touches model storage, the API and the web UI.

Refs aslater3/LibreEcho#394

---

## 12. aslater3/LibreEcho-UI: `feature/lidar-support` → `release/0.15.0` (draft)
**Title:** feat(lidar): add the Echo Plus 2nd Gen UI

This PR adds the UI and daemon side of the Lidar port (the Echo Plus 2nd Gen, a MediaTek MT8167 board). On its own it does not make the target installable; a full image also needs Platform's and Linux's `feature/lidar-support`. The About page lists the board as experimental, because the hardware acceptance test has not passed yet.

## What changes

Each shared daemon gets a Lidar path, selected by an audio profile read at startup:

```text
audio profile  shared header-only reader; MT8163 layout stays the default
micd           8-channel S32 capture, one mic per ADC, separate AWB reference,
               ADC3101 mixers, 48 kHz reference resample
audiod         card and device from the profile, line-out mixers at startup,
               first-boot volume 35%, cue peak at half scale
privacy        capture mute and gain applied to every codec PGA
ledd           IS31 ring probed before the averaged sysfs backend on Lidar
btd            mainline btmtksdio controller, no MT8163 WMT staging
esphomed       fall back to wlan0's factory MAC when idme has none
networkd       bgscan on new and saved Wi-Fi profiles
```

The profile reader validates every key the image renderer writes, rejects a repeated key, discards keys no daemon consumes, and pins the microphone roles contiguous with a compile-time assertion. Single-codec cards and non-Lidar boards keep their previous behaviour.

## Testing

- The per-branch test run passes (`tests/run_tests.sh`), including the audio profile fixture, the four-PGA mute and gain test, the networkd host harness and the esphomed tests.
- Hardware: the v0.2.73 image built from these branches boots and runs on the development unit. During phase-6 bring-up, audio playback through the AIC32x4, all 7 microphones, the LED ring, Bluetooth pairing and A2DP, and the privacy latch all worked on the device (docs/status.md). The web setup page and the authenticated API also passed. What I cannot attribute to this specific branch: the persisted bgscan on saved Wi-Fi profiles and the esphomed MAC fallback path have no hardware evidence of their own.

## Dependencies

None in this repo. A full Lidar image also needs Platform's `feature/lidar-support` and Linux's `feature/lidar-support`. Open as a draft until those land.

## Risk

This branch touches shared daemons (audiod, micd, ledd, btd, esphomed, networkd) that also run on Radar and Biscuit, the existing targets. Non-Lidar paths keep their current behaviour and the branch tests cover them, but an audio or privacy regression here would reach those targets too. The radio setting is a separate PR.

Refs aslater3/LibreEcho#394

---

## 13. aslater3/LibreEcho-UI: `feat/lidar-radio` → `release/0.15.0` (draft)
**Title:** feat(ui): expose and persist the Lidar radio setting

This PR adds a device setting for the Lidar's second radio: `GET` and `PUT /api/v1/radio` report and change whether the EFR32 (the Zigbee/Thread radio chip) runs Thread, Zigbee, or neither.

## What changes

- The value rides in `web-config.json` and in configuration import and export.
- It is written only on the Lidar target, so Radar and Biscuit configs stay byte-identical.
- The setting takes effect at the next service start, and the Device page says so.
- The Device page shows the selector only when the endpoint answers, which is Lidar only.
- The endpoint is documented in `web/openapi.json` and `docs/API.md`.

## Testing

- The per-branch test run passes (`tests/run_tests.sh`). The route tests cover the 404 off Lidar and the 400 on an unknown value.
- Not tested on hardware. The EFR32 itself has run in both directions during bring-up: the Gecko bootloader answered, and the OpenThread RCP and the stock Zigbee NCP each ran. What has never run on a device is the Thread service switching modes through this endpoint.

## Dependencies

Depends on `feature/lidar-support` in this fork. The radio runtime comes from Platform's `feat/lidar-radio` and LibreEcho's `feat/lidar-radio`. Open as a draft until those land.

## Risk

The change touches the device API and the Device page. Off Lidar the route returns 404 and the config is unchanged, so the exposure is small; the main thing that could break is a saved mode that the radio runtime on the device does not accept.

Refs aslater3/LibreEcho#394

---

## 14. aslater3/LibreEcho-Linux: `fix/8250-mtk-serial` → `feature/linux-6.18-0.15` (ready)
**Title:** serial: 8250_mtk: fix port numbering and power-down sleep

This fixes two problems in the MediaTek 8250 UART driver. Both showed up while bringing up the Lidar board's serial console.

## What changes

**Port numbering.** The driver now takes the port number from the node's `serialN` alias when the board provides one. Before, the `ttyS` number came from platform-device probe order, so a node could end up as a different `ttyS` than the stock firmware names it. The alias describes the board wiring; the probe order does not. Board device trees and userspace expect the stock names. The console is not affected by the renumbering either way, because `stdout-path` names the node, not the `ttyS` number.

**Power-down sleep.** Autoconfig types every MediaTek UART as ST16650V2. On power-down, `serial8250_do_pm()` then set the IER sleep bit for every port that went down, including non-console ports at registration. A port in that state wedged its transmitter on incoming data until the SoC reset. The 16650 sleep mode has never worked on this IP, so the fix drops the sleep write for every SoC the driver covers. The runtime PM calls stay.

One file changes: `drivers/tty/serial/8250/8250_mtk.c`.

## Testing

- Linux contract tests pass at every commit on the branch.
- No hardware test. I have not exercised the serial console or power-down behaviour on a device.

## Risk

Applies to every MediaTek SoC on the 8250 driver. The alias path changes `ttyS` names where a board supplies an alias, and the sleep write removal affects all ports on this IP. Both are reversible if a board regresses.

Refs aslater3/LibreEcho#394

---

## 15. aslater3/LibreEcho-Linux: `fix/iio-ambient-light` → `feature/linux-6.18-0.15` (ready)
**Title:** iio: light: port the LibreEcho ambient light drivers to 6.18

This ports the LibreEcho ambient light drivers (TSL2540, TSL2583, and the AMS glue) from the 6.1 tree to the 6.18 IIO APIs. The API changes are mechanical: const attribute groups, the new registration helpers, and the GPIO descriptor API.

Two behaviour fixes travel with the port:

- `tsl2540_remove()` now undoes every probe registration. Before, a rebind failed with `-EEXIST` or touched a freed input device.
- Probe releases the platform data it allocated for the device-tree path, and powers the ALS on at probe when the device tree asks for it. Without the second part, `als_lux` stayed at zero on a board that boots the chip powered down.

The drivers serve the LibreEcho boards, so they land on the shared kernel branch rather than with one board target.

## Testing

- Linux contract tests pass at every commit on the branch, including the new IIO Kconfig contract test.
- No hardware test. I have not read the ambient light sensor on a device.

## Risk

Confined to the ambient light drivers and their Kconfig on LibreEcho boards. No other target uses them.

Refs aslater3/LibreEcho#394

---

## 16. aslater3/LibreEcho-Linux: `fix/aic32x4-page-selector` → `feature/linux-6.18-0.15` (ready)
**Title:** ASoC: tlv320aic32x4: keep the page selector across page switches

This fixes a volume bug in the TLV320AIC32x4 codec driver: after any write to the DAC biquad controls, the mixer showed the new volume while the DAC stayed at 0 dB.

The page-select register reads back 0 on every page. A regmap without a cache therefore read 0 on the next access, concluded "already on page 0", and skipped the selector write. After the biquad controls left the chip on page 44 or 45, every following page-0 access landed in coefficient memory instead, so volume writes went to the wrong register page.

The driver now caches the register map, so the selector keeps the value that was written. That alone would break status paths: the status registers, the sticky flags, and the GPIO input levels change without a write, so they are marked volatile and still read from the chip every time. Without that, the GAIN_APPLIED poll and the input-level read would return the first cached value forever.

## Testing

- Linux contract tests pass at every commit on the branch, including the new AIC32x4 register-cache contract test.
- The gain-applied poll this builds on is already in the base.
- No hardware test. I have not checked mixer writes or the DAC output on a device.

## Risk

Touches every board with a TLV320AIC32x4 codec, since the cache changes how all registers are read. The volatile list keeps the status paths reaching the chip; if a register that changes on its own is missing from that list, reads of it will be stale. Reversible.

Refs aslater3/LibreEcho#394

---

## 17. aslater3/LibreEcho-Linux: `fix/musb-fixes` → `feature/linux-6.18-0.15` (ready)
**Title:** usb: musb: fix gadget RX and fixed-role probe

This fixes three bugs in the MUSB controller driver. Together they are what made the USB gadget usable at all on the Lidar board.

## What changes

**Dropped RX packets.** When the host shortens an OUT packet, the gadget can queue the next request while RXPKTRDY is already set. The queue path flushed the FIFO there, which threw away the packet the host had just sent; the endpoint then stalled, and the first sizable host-to-device adb transfer hung while the gadget stayed enumerated. The fix defers the RX interrupt instead: a worker re-reads RXCSR and runs `musb_g_rx()` with the controller locked, and RX waits while the endpoint is busy.

**Fixed-role probe.** `musb_init_controller()` calls `musb_platform_set_mode()` with the port's own mode right after setting up a host-only or peripheral-only port. The dual-role rework rejected every `set_mode` call on a non-OTG port, so a device tree with `dr_mode = "peripheral"` failed probe with `-EINVAL` and the board had no USB gadget. A request for the port's current fixed mode is now a no-op.

**Probe failure cleanup.** When `set_mode` failed in probe, the failure path never removed what it had just set up. The gadget stayed registered on the UDC bus while the devm-allocated `musb` was freed, so the next gadget driver registration walked the stale gadget and dereferenced a NULL UDC. That killed init on boot. The failure path now undoes host and gadget setup.

## Testing

- Linux contract tests pass at every commit on the branch.
- No hardware test. I have not exercised USB gadget or adb transfers on a device.

## Risk

Applies to every MUSB host and gadget port. The RX deferral changes the gadget data path on all of them; the fixed-role change only relaxes a probe refusal, and the cleanup change only runs on paths that previously left the hardware half set up.

Refs aslater3/LibreEcho#394

---

## 18. aslater3/LibreEcho-Linux: `feature/lidar-support` → `feature/linux-6.18-0.15` (draft)
**Title:** libreecho: add the Lidar (MT8167) kernel target

This adds the kernel side of the Lidar port: the Echo Plus 2nd Gen on MediaTek MT8167, as a new arm64 target. The large part of the diff is the vendored MT7668 WLAN driver, imported from the 6.1 tree; the rest is the board support. The board builds with the aarch64 cross toolchain the release tools pin.

## What changes

```text
wifi       import the MT7668 gen4 SDIO WLAN driver from the 6.1 tree
audio      MT8516 AFE and sound card, tlv320adc3xxx TDM and BCLK,
           tlv320aic32x4 DAC biquads and mono routing
board      LibreEcho Lidar arm64 DTS and mt8167_arm64_defconfig
drivers    is31fl32xx 3236A attributes, btmtksdio MT7668 LE and WMT,
           rt5739 RT5738 buck, MT8167 INFRA_RST0, GPU domains off
privacy    amz_privacy style fixes and a read-only state line
usb        MUSB isochronous IN on the PIO path
ci         MT8163 CONSYS build contract test and the arm64 build target
```

## How it fits with the fix branches

This branch sits on `base/lidar-fixes`, which merges two of the fix PRs in this fork: `fix/aic32x4-page-selector` and `fix/musb-fixes`. The Platform and UI Lidar PRs build on this kernel. The other fix branches (8250 serial, IIO ambient light) are independent and target the shared kernel branch directly.

## Dependencies

Depends on `fix/aic32x4-page-selector` and `fix/musb-fixes` in this fork, merged locally as `base/lidar-fixes`. Open as a draft until those land. A bootable image also needs Platform's and LibreEcho's Lidar PRs on top of this one.

## Testing

- Linux contract tests pass at every commit on the branch.
- The branch adds the CONSYS build contract test to that run.
- No hardware test. The board has not booted this kernel; Wi-Fi, audio, Bluetooth, LEDs, and privacy have not been exercised on a device. Lidar stays experimental (`hardware_accepted: false`) until the acceptance tests pass on hardware.

## Risk

The shared codec, Bluetooth, LED, regulator, and clock changes touch code the MT8163 boards use; those have their contract tests. The new arm64 target only enters arm64 builds, so it cannot break the existing 6.18 targets. If something in the shared code regresses, reverting the individual commits is possible, but the branch is one unit for review.

Refs aslater3/LibreEcho#394

---

## 19. aslater3/LibreEcho: `feat/micro-wake-word` → `release/0.15.0` (draft)
**Title:** feat(wakeword): build microWakeWord and package its TFLite models

The wake daemon links a TensorFlow Lite Micro runtime instead of ONNX Runtime, so this branch pins those sources and hands the staged model tree to the feature packager.

## What changes

- `public-inputs.json` pins TFLM at `5d5a2e9`, flatbuffers `v25.9.23`, kissfft `v130`, eyalroz printf `f8ed5a9` and esphome micro-wake-word-models at `40ff33f`, with a sha256 for each shipped v2 model.
- `fetch-public-deps.py` verifies every pinned model digest after checkout, so a moved model file fails the fetch instead of the build.
- `build.sh` builds the runtime once per run as a cached wake-tflm component and exports `WAKE_TFLM_*` paths for the waked link.
- The reduced ONNX Runtime relink path for waked and the openWakeWord conversion tooling leave. ONNX Runtime stays for the Sherpa TTS and STT builds.
- The openWakeWord model inputs leave the public input inventory and the release component record.
- `docs/wakeword` describes the per-word folder, the manifest limits the validator enforces, host scoring and the `/data` staging steps.

## Testing

- LibreEcho's suite passes 190 of 191 tests in the cffi environment.
- The branch's `test_wakeword_inputs.py` covers the pins and the model digest check, and runs in that suite.
- Per docs/status.md, microWakeWord ran on the device and works (owner report, 2026-11-29). That predates this branch's pins, so the packaging here has not itself run on hardware, and no acceptance test covers it.

## Depends on

Upstream PR aslater3/LibreEcho#396, whose head is the branch's base. At runtime Platform's `feat/micro-wake-word` and UI's `feat/wake-word-selection` consume the payload. Open as a draft until #396 lands.

## Risk

The change touches the wake payload, the public inputs and the release component record. A build without the new inputs fails at fetch rather than producing a partial payload.

Refs aslater3/LibreEcho#394

---

## 20. aslater3/LibreEcho: `feat/build-container` → `release/0.15.0` (draft)
**Title:** feat(build): add the pinned build container

Local builds need the same host baseline and ARMHF sysroot anchor the release workflow uses. This makes `build/ci/provision-host.sh` the single definition: the workflow runs it on the runner, and `build/container/Containerfile` runs it on a digest-pinned `ubuntu:24.04` image.

## What changes

- The image pins apt to a dated `snapshot.ubuntu.com` archive, trims the archive index to main and restricted, and retries the single snapshot origin before failing.
- CPython 3.11 is hash-pinned, and the resolved package set is written into the image so a rebuild can be diffed instead of trusted.
- The Containerfile installs the shared libraries the pinned cross binutils load, and documents the `--network=host` fallback.
- A second commit publishes the image on push to main and on demand, when the container inputs or the shared provisioning script change. It pushes to `ghcr.io` as `libreecho-build`, tags `sha-<short>` and `latest`, pins actions by commit SHA, and logs in with only `contents: read` and `packages: write`.
- The job prints the pushed digest to the run summary so the port repo can pin it.

## Testing

- LibreEcho's suite passes 190 of 191 tests in the cffi environment.
- I did not build or run the container image or the publish workflow in this session. No hardware test applies.

## Depends on

Upstream PR aslater3/LibreEcho#396, whose head is the branch's base. Open as a draft until #396 lands.

## Risk

The change touches only the new container image and the publish workflow. The image is additive; the provisioning script it shares with the workflow does not change behaviour.

Refs aslater3/LibreEcho#394

---

## 21. aslater3/LibreEcho: `feature/lidar-support` → `release/0.15.0` (draft)
**Title:** feat(lidar): register the Echo Plus 2nd Gen as an experimental target

This registers Lidar (Echo Plus 2nd Gen) end to end in the release tooling, with `hardware_accepted: false` in `release/targets/lidar.json`. Lidar stays experimental until `acceptance-test.md` passes on hardware against the pinned chain; a later PR flips the flag.

## What changes

The target registration touches several layers of the release pipeline:

```text
installer   one-shot installer support; the Lidar run takes no backup;
            expdb chain generation is checked before every flash
boot chain  the pinned Amonet ZIP supplies the stock chain; no separate
            prepare tar; donor-derived boot-chain assets refused
build       Lidar built from source; aarch64 kernel cross pinned for CI;
            opt-in SSH bundle passed through the image path; private
            builds can skip source offers and the userdata tree
safety      images and bundles carrying EFR32 firmware refused
descriptors target registered; release-gate CI checks descriptors and
            multi-target contracts
```

The Amonet pin names `amonet-lidar-v1.0.2.zip` (1386375 bytes, whole-archive sha256 `1e0ed713...`). The installer verifies the archive and every extracted member, rejects path traversal and duplicate entries, writes only the `amonet/` tree, runs `bootrom-step.sh` non-interactively, and requires `AMONET LIDAR CHAIN WRITTEN` before waiting for Kaeru fastboot to report product LIDAR. A unit already on Kaeru keeps its existing path.

The installer reads `expdb[0:16]` through one bounded Kaeru USB fetch and requires the MTK magic before any userdata or boot-slot flash.

## Testing

- LibreEcho's suite passes 190 of 191 tests in the cffi environment.
- The release-tool tests cover the no-backup plan, the descriptor gate and the Amonet pin; they run in that suite.
- The installer, the expdb guard and the pinned boot chain have not run on a device with this branch. Per docs/status.md, the pinned Amonet ZIP and the same chain built from source are not yet hardware-proven; the earlier chain from the reference kit is what was installed on the development unit.

## Depends on

Upstream PRs aslater3/LibreEcho#396 and #399, merged locally as `lidar-base`. A bootable image also needs Platform's and Linux's Lidar PRs. Open as a draft until the upstream PRs land.

## Risk

In code the change is contained: Radar and Biscuit descriptors and digests stay byte-identical, though the target contract generalization is shared by the release pipeline and every target descriptor. Running the one-shot installer is different: on a device it writes the preloader, expdb and TEE chain, and that step cannot be undone.

Refs aslater3/LibreEcho#394

---

## 22. aslater3/LibreEcho: `feat/lidar-radio` → `release/0.15.0` (draft)
**Title:** feat(lidar-radio): add the EFR32 and OpenThread radio inputs

This carries the release-side inputs for the Lidar radio.

## What changes

- `build/build.sh` requires the EFR32 radio source and builds the static ARM32 `lidar-efr32` tool into OTA images only.
- OTA builds require `LIBREECHO_OTBR_SOURCE` (a pinned `ot-br-posix` checkout) and `LIBREECHO_OTBR_DEPS` (the prefix built by Platform's `build_otbr_deps.sh`), then build and verify the border router agent.
- The Thread runtime rides with the OTA image only. The diagnostic image has no responder to register with, which matches the reviewed lab image set.
- `build/README.md` documents the two new inputs beside the existing Lidar inputs.

The radio stays off until the target is accepted; this branch does not change `hardware_accepted`.

## Testing

- LibreEcho's suite passes 190 of 191 tests in the cffi environment.
- I did not run a build with the OTBR inputs in this session.
- No hardware test was run for this branch. Per docs/status.md, the EFR32 chip itself has been exercised on the development unit (the Gecko bootloader answered, and an OpenThread RCP and the stock Zigbee NCP each ran), but the Thread border router packaged here has never run on the device.

## Depends on

`feature/lidar-support` in this repo. The radio runtime also needs Platform's `feat/lidar-radio` and UI's `feat/lidar-radio`. Open as a draft until those land.

## Risk

Lidar OTA builds now refuse to start without the EFR32 and OTBR inputs. Other targets do not enter those checks.

Refs aslater3/LibreEcho#394

---

## 23. aslater3/LibreEcho-Installer-Web: `feature/lidar-support` → `main` (draft)
**Title:** feat(install): add Lidar identity and pin gates

This adds the web installer's Lidar (Echo Plus 2nd Gen) support and keeps the board hidden until hardware acceptance.

## What changes

- Lidar is already Kaeru fastboot, so it declares no Amonet payload and cannot reach `flash:brick`. The identity gate requires a non-empty `kaeru-version`, the 9647071-sector userdata geometry and both boot slots. Converted-target bundle manifests must declare SoC `mt8167` and that geometry. Radar and Biscuit keep their pins and exact `getvars`.
- The Lidar stage plan has no backup, dump or pull stage, and every direct-userdata phase command carries no flash, erase or backup argument. The only partitions named are userdata and the two boot slots.
- The device chooser, release offers and target resolution are gated on the target descriptor's `hardware_accepted` boolean, mirrored per profile. Unaccepted boards are dropped from a release's targets, so download, manual-file and convenience paths cannot resolve one, and a forced selection reports the acceptance refusal.
- A separate commit corrects the profile comment that called the merge itself the acceptance gate.

Six files change: `js/app.js`, `js/profiles.js`, `js/stages.js`, `js/targets.js`, plus `js/test_lidar_gates.mjs` and `js/test_targets.mjs`.

## Testing

- No test run is recorded in this session for this repository. The branch adds `js/test_lidar_gates.mjs` and updates `js/test_targets.mjs`; they were not executed here.
- The installer has not touched a Lidar unit.

## Depends on

LibreEcho's Lidar target descriptor (`release/targets/lidar.json`) with `hardware_accepted: false`, and the Lidar release manifest. Open as a draft until the board is accepted.

## Risk

The change touches the web installer's device chooser and release offers. The acceptance gate also applies to any future unaccepted board, which is the intended behaviour.

Refs aslater3/LibreEcho#394

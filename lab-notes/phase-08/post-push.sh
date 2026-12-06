#!/usr/bin/env bash
# Post-push: refresh open upstream PR bodies, open the new PRs, then comment on #394.
# Run only after private/tools/push.py has pushed. Review pr-bodies/ and issue-394-comment.md first.
# Re-running is safe for the PRs (an open PR for a head is edited, not duplicated), but it posts the #394 comment again.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
COMMENT="$HERE/../../upstream/issue-394-comment.md"
cd "$HERE/pr-bodies"

pr() { # repo base head draft title body
  local repo=$1 base=$2 head=$3 draft=$4 title=$5 body=$6 n
  test -s "$body" || { echo "missing body $body" >&2; exit 1; }
  n=$(gh pr list --repo "aslater3/$repo" --head "$head" --state open --json number --jq ".[0].number // empty")
  if [ -n "$n" ]; then
    gh pr edit "$n" --repo "aslater3/$repo" --body-file "$body"
    echo "edited $repo#$n $head"
  else
    gh pr create --repo "aslater3/$repo" --base "$base" --head "TomGrozev:$head" ${draft:+--draft} --title "$title" --body-file "$body"
  fi
}

# LibreEcho-Platform fix/test-lab-paths (#337)
pr LibreEcho-Platform release/0.15.0 fix/test-lab-paths '' "" LibreEcho-Platform/fix-test-lab-paths.md
# LibreEcho-Platform fix/cross-link-sysroot (new)
pr LibreEcho-Platform release/0.15.0 fix/cross-link-sysroot '' "fix(build): link AirPlay and the Opus probe against the staged sysroot" LibreEcho-Platform/fix-cross-link-sysroot.md
# LibreEcho-Platform fix/ui-bundle-target (new)
pr LibreEcho-Platform release/0.15.0 fix/ui-bundle-target '' "fix(ui): build and verify the UI bundle for the image target" LibreEcho-Platform/fix-ui-bundle-target.md
# LibreEcho-Platform fix/data-cleanup-keep-logs (new)
pr LibreEcho-Platform release/0.15.0 fix/data-cleanup-keep-logs '' "fix(initramfs): keep the preserved failure logs across boots" LibreEcho-Platform/fix-data-cleanup-keep-logs.md
# LibreEcho-Platform fix/kernel-6.18-label (#340)
pr LibreEcho-Platform release/0.15.0 fix/kernel-6.18-label '' "" LibreEcho-Platform/fix-kernel-6.18-label.md
# LibreEcho-Platform fix/airplay-session-marker (new)
pr LibreEcho-Platform release/0.15.0 fix/airplay-session-marker '' "fix(airplay): identify the session marker by its token, not the inode" LibreEcho-Platform/fix-airplay-session-marker.md
# LibreEcho-Platform fix/boot-hostname-fallback (new)
pr LibreEcho-Platform release/0.15.0 fix/boot-hostname-fallback '' "fix(init): fall back to libreecho when the serial is unreadable" LibreEcho-Platform/fix-boot-hostname-fallback.md
# LibreEcho-Platform feat/micro-wake-word (#341)
pr LibreEcho-Platform release/0.15.0 feat/micro-wake-word '' "" LibreEcho-Platform/feat-micro-wake-word.md
# LibreEcho-Platform feat/target-descriptor-fields (new)
pr LibreEcho-Platform release/0.15.0 feat/target-descriptor-fields '' "feat(initramfs): read release_slug, soc and hardware from the target file" LibreEcho-Platform/feat-target-descriptor-fields.md
# LibreEcho-Platform feat/vendor-import-import-profile (new)
pr LibreEcho-Platform release/0.15.0 feat/vendor-import-import-profile '' "feat(vendor-import): select a product spec from an import profile" LibreEcho-Platform/feat-vendor-import-import-profile.md
# LibreEcho-Platform feat/image-control-plane (new)
pr LibreEcho-Platform release/0.15.0 feat/image-control-plane '' "feat(initramfs): source product behaviour from named hooks" LibreEcho-Platform/feat-image-control-plane.md
# LibreEcho-Platform fix/wifi-activate-before-profile-gate (new); stacks on feat/image-control-plane
pr LibreEcho-Platform release/0.15.0 fix/wifi-activate-before-profile-gate 'yes' "fix(initramfs): activate the product radio before the Wi-Fi profile gate" LibreEcho-Platform/fix-wifi-activate-before-profile-gate.md
# LibreEcho-Platform feat/radio-health-gate (new); stacks on fix/wifi-activate-before-profile-gate
pr LibreEcho-Platform release/0.15.0 feat/radio-health-gate 'yes' "feat(initramfs): gate OTA confirmation on a product radio-health hook" LibreEcho-Platform/feat-radio-health-gate.md
# LibreEcho-Platform feat/radio-hooks (new); stacks on feat/radio-health-gate
pr LibreEcho-Platform release/0.15.0 feat/radio-hooks 'yes' "feat(initramfs): call product radio hooks from the shared control plane" LibreEcho-Platform/feat-radio-hooks.md
# LibreEcho-Platform feat/audio-engine-build-flags (new)
pr LibreEcho-Platform release/0.15.0 feat/audio-engine-build-flags '' "build(airplay): let the image build add audio-engine flags" LibreEcho-Platform/feat-audio-engine-build-flags.md
# LibreEcho-Platform feat/wpa-supplicant-build-config (new)
pr LibreEcho-Platform release/0.15.0 feat/wpa-supplicant-build-config '' "build(wpa-supplicant): accept an alternate config file" LibreEcho-Platform/feat-wpa-supplicant-build-config.md
# LibreEcho-Platform feat/audio-profile-harness (new)
pr LibreEcho-Platform release/0.15.0 feat/audio-profile-harness '' "test(airplay): make the audio-profile harness reusable" LibreEcho-Platform/feat-audio-profile-harness.md
# LibreEcho-Platform feature/lidar-support (#342); stacks on base/lidar-fixes
pr LibreEcho-Platform release/0.15.0 feature/lidar-support 'yes' "" LibreEcho-Platform/feature-lidar-support.md
# LibreEcho-Platform feat/lidar-radio (#343); stacks on base/lidar-radio
pr LibreEcho-Platform release/0.15.0 feat/lidar-radio 'yes' "" LibreEcho-Platform/feat-lidar-radio.md
# LibreEcho-UI fix/buttond-privacy-latch (#589)
pr LibreEcho-UI release/0.15.0 fix/buttond-privacy-latch '' "" LibreEcho-UI/fix-buttond-privacy-latch.md
# LibreEcho-UI fix/timed-epoch (#590)
pr LibreEcho-UI release/0.15.0 fix/timed-epoch '' "" LibreEcho-UI/fix-timed-epoch.md
# LibreEcho-UI fix/config-import (#591)
pr LibreEcho-UI release/0.15.0 fix/config-import '' "" LibreEcho-UI/fix-config-import.md
# LibreEcho-UI feat/wake-word-selection (#592); stacks on base/wake-word
pr LibreEcho-UI release/0.15.0 feat/wake-word-selection 'yes' "" LibreEcho-UI/feat-wake-word-selection.md
# LibreEcho-UI feat/audio-profile (new)
pr LibreEcho-UI release/0.15.0 feat/audio-profile '' "feat(audio): describe the PCM and mixer layout per target profile" LibreEcho-UI/feat-audio-profile.md
# LibreEcho-UI fix/audiod-pga-mute-gain (new)
pr LibreEcho-UI release/0.15.0 fix/audiod-pga-mute-gain '' "fix(audiod): apply capture mute and gain to every codec PGA" LibreEcho-UI/fix-audiod-pga-mute-gain.md
# LibreEcho-UI fix/esphomed-mac-fallback (new)
pr LibreEcho-UI release/0.15.0 fix/esphomed-mac-fallback '' "fix(esphomed): fall back to wlan0's factory MAC" LibreEcho-UI/fix-esphomed-mac-fallback.md
# LibreEcho-UI fix/mdns-hostname-refresh (new)
pr LibreEcho-UI release/0.15.0 fix/mdns-hostname-refresh '' "fix(mdnsd): republish the host name when it changes" LibreEcho-UI/fix-mdns-hostname-refresh.md
# LibreEcho-UI feat/target-hooks (new)
pr LibreEcho-UI release/0.15.0 feat/target-hooks '' "refactor(adapter): select daemon target code at build time" LibreEcho-UI/feat-target-hooks.md
# LibreEcho-UI feat/about-device-table (new)
pr LibreEcho-UI release/0.15.0 feat/about-device-table '' "feat(about): read the supported-devices rows from the target" LibreEcho-UI/feat-about-device-table.md
# LibreEcho-UI feature/lidar-support (#593); stacks on base/lidar-support
pr LibreEcho-UI release/0.15.0 feature/lidar-support 'yes' "" LibreEcho-UI/feature-lidar-support.md
# LibreEcho-UI feat/lidar-radio (#594); stacks on feature/lidar-support
pr LibreEcho-UI release/0.15.0 feat/lidar-radio 'yes' "" LibreEcho-UI/feat-lidar-radio.md
# LibreEcho-Linux fix/8250-mtk-serial (#21)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/8250-mtk-serial '' "" LibreEcho-Linux/fix-8250-mtk-serial.md
# LibreEcho-Linux fix/iio-ambient-light (#22)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/iio-ambient-light '' "" LibreEcho-Linux/fix-iio-ambient-light.md
# LibreEcho-Linux fix/aic32x4 (new)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/aic32x4 '' "ASoC: tlv320aic32x4: fix page selector, beep and clock handling" LibreEcho-Linux/fix-aic32x4.md
# LibreEcho-Linux fix/musb-fixes (#24)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/musb-fixes '' "" LibreEcho-Linux/fix-musb-fixes.md
# LibreEcho-Linux fix/amz-privacy-style (new)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/amz-privacy-style '' "misc: amz_privacy: apply the 6.18 coding style and fix handler cleanup" LibreEcho-Linux/fix-amz-privacy-style.md
# LibreEcho-Linux feat/amz-privacy-state-line (new); stacks on fix/amz-privacy-style
pr LibreEcho-Linux feature/linux-6.18-0.15 feat/amz-privacy-state-line 'yes' "misc: amz_privacy: report a read-only privacy state line" LibreEcho-Linux/feat-amz-privacy-state-line.md
# LibreEcho-Linux fix/mt8163-consys-build-contract (new)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/mt8163-consys-build-contract '' "libreecho: add the MT8163 CONSYS build contract test" LibreEcho-Linux/fix-mt8163-consys-build-contract.md
# LibreEcho-Linux fix/mt8163-arch-timer-always-on (new)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/mt8163-arch-timer-always-on '' "ARM: dts: mediatek: mark the MT8163 arch timers always-on" LibreEcho-Linux/fix-mt8163-arch-timer-always-on.md
# LibreEcho-Linux fix/mt8163-amznspi-worker (new)
pr LibreEcho-Linux feature/linux-6.18-0.15 fix/mt8163-amznspi-worker '' "ASoC: mediatek: mt8163: fix amzn-spi capture worker pacing and policy" LibreEcho-Linux/fix-mt8163-amznspi-worker.md
# LibreEcho-Linux feature/lidar-support (#25); stacks on base/lidar-fixes
pr LibreEcho-Linux feature/linux-6.18-0.15 feature/lidar-support 'yes' "" LibreEcho-Linux/feature-lidar-support.md
# LibreEcho-Linux feat/lidar-radio (new); stacks on feature/lidar-support
pr LibreEcho-Linux feature/linux-6.18-0.15 feat/lidar-radio 'yes' "arm64: dts: mediatek: libreecho-lidar: enable the EFR32 radio" LibreEcho-Linux/feat-lidar-radio.md
# LibreEcho feat/micro-wake-word (#401)
pr LibreEcho release/0.15.0 feat/micro-wake-word 'yes' "" LibreEcho/feat-micro-wake-word.md
# LibreEcho feat/build-container (#402); stacks on base/build-container
pr LibreEcho release/0.15.0 feat/build-container 'yes' "" LibreEcho/feat-build-container.md
# LibreEcho fix/release-notes-kernel-base (new)
pr LibreEcho release/0.15.0 fix/release-notes-kernel-base '' "fix(release): compare Linux release notes against the right kernel base" LibreEcho/fix-release-notes-kernel-base.md
# LibreEcho fix/build-target-contracts-6.18-dtb (new); stacks on base/target-contracts
pr LibreEcho release/0.15.0 fix/build-target-contracts-6.18-dtb 'yes' "fix(build): reconcile #396 target contracts with the #399 6.18 DTB path" LibreEcho/fix-build-target-contracts-6.18-dtb.md
# LibreEcho feat/multi-target-release-tooling (new); stacks on fix/build-target-contracts-6.18-dtb
pr LibreEcho release/0.15.0 feat/multi-target-release-tooling 'yes' "feat(release): build and release arm64 targets alongside arm32" LibreEcho/feat-multi-target-release-tooling.md
# LibreEcho feat/release-target-gate (new)
pr LibreEcho release/0.15.0 feat/release-target-gate '' "ci(release): gate target descriptors and multi-target contracts" LibreEcho/feat-release-target-gate.md
# LibreEcho feat/release-donor-asset-gate (new)
pr LibreEcho release/0.15.0 feat/release-donor-asset-gate '' "feat(release): refuse donor-derived boot-chain assets" LibreEcho/feat-release-donor-asset-gate.md
# LibreEcho feat/build-private-source-offers (new)
pr LibreEcho release/0.15.0 feat/build-private-source-offers '' "feat(build): let private builds skip source offers and userdata tree" LibreEcho/feat-build-private-source-offers.md
# LibreEcho fix/build-service-profile-after-cli (new)
pr LibreEcho release/0.15.0 fix/build-service-profile-after-cli '' "fix(build): derive the default service profile after option parsing" LibreEcho/fix-build-service-profile-after-cli.md
# LibreEcho fix/install-verify-geometry-before-format (new)
pr LibreEcho release/0.15.0 fix/install-verify-geometry-before-format '' "fix(installer): verify the boot-chain geometry before formatting userdata" LibreEcho/fix-install-verify-geometry-before-format.md
# LibreEcho fix/ui-cache-key-target (new)
pr LibreEcho release/0.15.0 fix/ui-cache-key-target '' "fix(build): key the UI bundle cache on the target" LibreEcho/fix-ui-cache-key-target.md
# LibreEcho fix/inputs-source-fallbacks (new)
pr LibreEcho release/0.15.0 fix/inputs-source-fallbacks '' "fix(build): fall back to mirrors for pinned sources and mDNS debs" LibreEcho/fix-inputs-source-fallbacks.md
# LibreEcho feature/lidar-support (#403); stacks on lidar-base
pr LibreEcho release/0.15.0 feature/lidar-support 'yes' "" LibreEcho/feature-lidar-support.md
# LibreEcho feat/lidar-radio (#404); stacks on feature/lidar-support
pr LibreEcho release/0.15.0 feat/lidar-radio 'yes' "" LibreEcho/feat-lidar-radio.md
# LibreEcho-Installer-Web fix/install-hide-unaccepted-boards (new)
pr LibreEcho-Installer-Web main fix/install-hide-unaccepted-boards '' "fix(install): refuse boards that lack hardware acceptance" LibreEcho-Installer-Web/fix-install-hide-unaccepted-boards.md
# LibreEcho-Installer-Web feature/lidar-support (#30); stacks on fix/install-hide-unaccepted-boards
pr LibreEcho-Installer-Web main feature/lidar-support 'yes' "" LibreEcho-Installer-Web/feature-lidar-support.md

gh issue comment 394 --repo aslater3/LibreEcho --body-file "$COMMENT"

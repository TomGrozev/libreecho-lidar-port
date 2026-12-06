#!/usr/bin/env bash
# Opens the LibreEcho upstream PRs in dependency order. Review pr-review.md first.
set -euo pipefail
cd "$(dirname "$0")/pr-bodies"

# 1. LibreEcho-Platform fix/test-lab-paths
gh pr create --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:fix/test-lab-paths \
  --title 'test: replace lab archive paths with self-contained references' --body-file LibreEcho-Platform/fix-test-lab-paths.md

# 2. LibreEcho-Platform fix/airplay-sysroot
gh pr create --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:fix/airplay-sysroot \
  --title 'fix(airplay): link the payload against the pinned sysroot' --body-file LibreEcho-Platform/fix-airplay-sysroot.md

# 3. LibreEcho-Platform fix/opus-link-sysroot
gh pr create --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:fix/opus-link-sysroot \
  --title 'fix(ui): give the Opus link probe the staged cross as its sysroot' --body-file LibreEcho-Platform/fix-opus-link-sysroot.md

# 4. LibreEcho-Platform fix/kernel-6.18-label
gh pr create --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:fix/kernel-6.18-label \
  --title 'fix(emulation): report the 6.18 kernel the releases ship' --body-file LibreEcho-Platform/fix-kernel-6.18-label.md

# 5. LibreEcho-Platform feat/micro-wake-word
gh pr create --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:feat/micro-wake-word \
  --title 'feat(wakeword): package microWakeWord models instead of the ONNX runtime' --body-file LibreEcho-Platform/feat-micro-wake-word.md

# 6. LibreEcho-Platform feature/lidar-support
gh pr create --draft --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:feature/lidar-support \
  --title 'feat(lidar): add the Echo Plus 2nd Gen platform target' --body-file LibreEcho-Platform/feature-lidar-support.md

# 7. LibreEcho-Platform feat/lidar-radio
gh pr create --draft --repo aslater3/LibreEcho-Platform --base release/0.15.0 --head TomGrozev:feat/lidar-radio \
  --title 'feat(lidar): ship the Thread border router with the EFR32 radio' --body-file LibreEcho-Platform/feat-lidar-radio.md

# 8. LibreEcho-UI fix/buttond-privacy-latch
gh pr create --repo aslater3/LibreEcho-UI --base release/0.15.0 --head TomGrozev:fix/buttond-privacy-latch \
  --title 'fix(buttond): drive KEY_MICMUTE through the privacy latch' --body-file LibreEcho-UI/fix-buttond-privacy-latch.md

# 9. LibreEcho-UI fix/timed-epoch
gh pr create --repo aslater3/LibreEcho-UI --base release/0.15.0 --head TomGrozev:fix/timed-epoch \
  --title 'fix(timed): persist the last valid epoch on boards without an RTC' --body-file LibreEcho-UI/fix-timed-epoch.md

# 10. LibreEcho-UI fix/config-import
gh pr create --repo aslater3/LibreEcho-UI --base release/0.15.0 --head TomGrozev:fix/config-import \
  --title 'fix(api): keep running integrations when restoring a configuration' --body-file LibreEcho-UI/fix-config-import.md

# 11. LibreEcho-UI feat/wake-word-selection
gh pr create --draft --repo aslater3/LibreEcho-UI --base release/0.15.0 --head TomGrozev:feat/wake-word-selection \
  --title 'feat(waked): select and run microWakeWord wake words' --body-file LibreEcho-UI/feat-wake-word-selection.md

# 12. LibreEcho-UI feature/lidar-support
gh pr create --draft --repo aslater3/LibreEcho-UI --base release/0.15.0 --head TomGrozev:feature/lidar-support \
  --title 'feat(lidar): add the Echo Plus 2nd Gen UI' --body-file LibreEcho-UI/feature-lidar-support.md

# 13. LibreEcho-UI feat/lidar-radio
gh pr create --draft --repo aslater3/LibreEcho-UI --base release/0.15.0 --head TomGrozev:feat/lidar-radio \
  --title 'feat(ui): expose and persist the Lidar radio setting' --body-file LibreEcho-UI/feat-lidar-radio.md

# 14. LibreEcho-Linux fix/8250-mtk-serial
gh pr create --repo aslater3/LibreEcho-Linux --base feature/linux-6.18-0.15 --head TomGrozev:fix/8250-mtk-serial \
  --title 'serial: 8250_mtk: fix port numbering and power-down sleep' --body-file LibreEcho-Linux/fix-8250-mtk-serial.md

# 15. LibreEcho-Linux fix/iio-ambient-light
gh pr create --repo aslater3/LibreEcho-Linux --base feature/linux-6.18-0.15 --head TomGrozev:fix/iio-ambient-light \
  --title 'iio: light: port the LibreEcho ambient light drivers to 6.18' --body-file LibreEcho-Linux/fix-iio-ambient-light.md

# 16. LibreEcho-Linux fix/aic32x4-page-selector
gh pr create --repo aslater3/LibreEcho-Linux --base feature/linux-6.18-0.15 --head TomGrozev:fix/aic32x4-page-selector \
  --title 'ASoC: tlv320aic32x4: keep the page selector across page switches' --body-file LibreEcho-Linux/fix-aic32x4-page-selector.md

# 17. LibreEcho-Linux fix/musb-fixes
gh pr create --repo aslater3/LibreEcho-Linux --base feature/linux-6.18-0.15 --head TomGrozev:fix/musb-fixes \
  --title 'usb: musb: fix gadget RX and fixed-role probe' --body-file LibreEcho-Linux/fix-musb-fixes.md

# 18. LibreEcho-Linux feature/lidar-support
gh pr create --draft --repo aslater3/LibreEcho-Linux --base feature/linux-6.18-0.15 --head TomGrozev:feature/lidar-support \
  --title 'libreecho: add the Lidar (MT8167) kernel target' --body-file LibreEcho-Linux/feature-lidar-support.md

# 19. LibreEcho feat/micro-wake-word
gh pr create --draft --repo aslater3/LibreEcho --base release/0.15.0 --head TomGrozev:feat/micro-wake-word \
  --title 'feat(wakeword): build microWakeWord and package its TFLite models' --body-file LibreEcho/feat-micro-wake-word.md

# 20. LibreEcho feat/build-container
gh pr create --draft --repo aslater3/LibreEcho --base release/0.15.0 --head TomGrozev:feat/build-container \
  --title 'feat(build): add the pinned build container' --body-file LibreEcho/feat-build-container.md

# 21. LibreEcho feature/lidar-support
gh pr create --draft --repo aslater3/LibreEcho --base release/0.15.0 --head TomGrozev:feature/lidar-support \
  --title 'feat(lidar): register the Echo Plus 2nd Gen as an experimental target' --body-file LibreEcho/feature-lidar-support.md

# 22. LibreEcho feat/lidar-radio
gh pr create --draft --repo aslater3/LibreEcho --base release/0.15.0 --head TomGrozev:feat/lidar-radio \
  --title 'feat(lidar-radio): add the EFR32 and OpenThread radio inputs' --body-file LibreEcho/feat-lidar-radio.md

# 23. LibreEcho-Installer-Web feature/lidar-support
gh pr create --draft --repo aslater3/LibreEcho-Installer-Web --base main --head TomGrozev:feature/lidar-support \
  --title 'feat(install): add Lidar identity and pin gates' --body-file LibreEcho-Installer-Web/feature-lidar-support.md

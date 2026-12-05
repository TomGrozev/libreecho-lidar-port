# Upstream maintainer rules for the Lidar port

Andy (aslater3, the upstream maintainer of LibreEcho) set the rules below for how the
Lidar port lands upstream. Read this before you change any fork branch or draft PR text.
Each rule links to the upstream comment or PR it came from.

## Product isolation

[Owner decision, #394 comment 7260938171](https://github.com/aslater3/LibreEcho/issues/394#issuecomment-7260938171);
[rule text, #405](https://github.com/aslater3/LibreEcho/pull/405). Code, scripts, data and
firmware that only Lidar needs are built and packaged only into the Lidar image. Never ship
them to other targets behind a runtime `target_id` check. Select per-target behaviour at
build time.

- Kernel: Lidar drivers live in the arm64 defconfig and the Lidar DTS. A driver shared with
  radar switches its Lidar behaviour on a DT property that only the Lidar DTS sets; without
  the property it behaves exactly as today. If the arm32 build compiles that driver in, the
  Lidar code also sits behind a Lidar-only Kconfig symbol (see
  [the arm32 zImage constraint](#the-arm32-zimage-constraint)).
- Platform: Lidar scripts and services go in the mt8167 profile, or in a Lidar overlay that
  only the Lidar image build copies in. Shared init scripts call no-op hooks. The bootctl
  Lidar layout, the Lidar Wi-Fi gate, bgscan and vendor import are build-time selections.
- UI: Lidar daemon code goes in per-target sources compiled with `TARGET=lidar`. Data-only
  differences (mixer names, channel counts, gains, LED order) go in the rendered profile
  files.
- Product: the aarch64 toolchain and other Lidar-only steps run only when `lidar` is a
  selected target.

### The arm32 zImage constraint

[Open question, PR 406](https://github.com/aslater3/LibreEcho/pull/406). radar_puffin and
biscuit share one arm32 zImage, so a DT-gated change in a compiled-in driver still changes
the other target's kernel bytes. Our decision: Lidar-only Kconfig symbols stay off in the
arm32 build, so no Lidar code reaches the shared zImage.

### Enforcement

A Lidar PR leaves the radar_puffin and biscuit images byte-identical, apart from build
metadata. A CI check will follow; until then, show the comparison in the PR. Any change
meant to touch radar_puffin or biscuit is a shared fix in its own PR. See
[How to check](#how-to-check) below.

## PR structure

- One fix or feature per branch and PR; shared changes never ride along with Lidar work
  ([#394 comment 7254491260](https://github.com/aslater3/LibreEcho/issues/394#issuecomment-7254491260),
  [isolation rule above](#product-isolation)).
- Every PR body carries a `Targets:` line, as in PR
  [#406](https://github.com/aslater3/LibreEcho/pull/406). Write `Targets: lidar` when only
  the Lidar image may change, list the target names for a shared change, `Targets: all` when
  every target changes (for example a version bump), and `Targets: none`, or omit the line,
  when no target image may change. Names are checked against `release/targets/*.json`.
- Also add `Release impact:` and `Release note:` lines, as in #405 and #406.
- Every PR targets the base branch named for its repository in
  [integration.json](../../integration.json): `upstream/release/0.15.0` for LibreEcho,
  LibreEcho-Platform and LibreEcho-UI; `upstream/feature/linux-6.18-0.15` for
  LibreEcho-Linux; `upstream/main` for LibreEcho-Installer-Web, kaeru and
  amonet-koboreru; `upstream/mt8163-echo-show` for amonet. The kaeru, amonet and
  amonet-koboreru forks carry no upstream pull requests; none are planned. Each upstream
  PR keeps Tom as author or co-author
  ([#394 body](https://github.com/aslater3/LibreEcho/issues/394)).

## Amazon bytes and the boot chain

[Owner decision, #394 comment 7256083378](https://github.com/aslater3/LibreEcho/issues/394#issuecomment-7256083378).
Never redistribute Amazon code or binaries, hosted or linked. Where Amazon bytes are
unavoidable, copy them from the user's own unit at install or boot time, the way
radar_puffin does. The `amonet-lidar-*.zip` route, which carries the 2019 preloader and
stock-built Kaeru/Koboreru, does not fit as it stands. The "owner-approved 2026-11-29"
line in #403's `release/README.md` must come out; that approval was not given.

- Kaeru and Koboreru: build them on the owner's machine during install, from the unit's own
  `lk_a` and `tee1` read over BROM. Pin sources by commit and pin the expected stock
  `lk_a`/`tee1` digests so an unknown LK build is refused.
- The 2019 preloader: open question. The options he listed are (1) run the chain on the
  unit's 2023 preloader, (2) fetch the 2019 preloader from an Amazon OTA at install time
  against a pinned sha256, or (3) take it from a unit's own BOOT0 backup. Port decision:
  option (3), or a file the user supplies at install time, both checked against the pinned
  sha256; the port never names a source for the file. See [AGENTS.md](../../AGENTS.md)
  rule 4. Options (1) and (2) are not implemented.
- Install safety: keep the full backup (BOOT0, tee1, expdb, GPT) and the restore drill
  before the first write. The one-step install must not skip the backup.
- Images: generated header, our own DTB only, no `--stock-boot` or
  `--stock-dtb-collection` modes, and drop Amazon's `veritykeyid` from the command line if
  LK allows it.

## Other rules

- Lidar ships experimental with `hardware_accepted=false` until a boot chain built from
  source has passed on hardware and a second unit has run the acceptance test
  ([#394 body](https://github.com/aslater3/LibreEcho/issues/394)).
- Split commits so each has one purpose ([#394 body](https://github.com/aslater3/LibreEcho/issues/394)).
- MicroWakeWord, the build container and the EFR32/Thread radio are separate proposals,
  not part of the adoption ([#394 body](https://github.com/aslater3/LibreEcho/issues/394)).

## How to check

Use the comparison tool from
[PR 406](https://github.com/aslater3/LibreEcho/pull/406) (`docs/porting/product-isolation-check.md`
there has the full design):

```sh
build/ci/compare-target-images.py BASE_DIR HEAD_DIR --pr-body body.md --json result.json
```

Exit 0 passes; 1 means a target outside the declared `Targets:` scope changed; 2 means the
inputs are not comparable. Build base and head with the same update channel. The tool masks
only declared build metadata; anything else that differs is reported per member.

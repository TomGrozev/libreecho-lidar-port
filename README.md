# LibreEcho on the Echo Plus 2nd Gen (Lidar)

[LibreEcho](https://github.com/aslater3/LibreEcho) is free firmware that replaces Amazon's
software on Echo speakers. This repository is the public record of my port of LibreEcho to
the Echo Plus 2nd Gen (codename **Lidar**, MediaTek MT8167): the plan, the documentation and
the lab evidence. I worked against one development unit.

> [!WARNING]
> This port is experimental and not released. All hardware results come from one
> development unit; nothing here is a support claim. Installing it writes to the boot
> chain, and a bad write can brick the unit with no UART recovery.

Quick links: [Status](docs/status.md) | [Install on a new unit](docs/install-new-lidar.md)
| [Acceptance test](docs/acceptance-test.md) | [Build from source](BUILDING.md) |
[Plan](docs/plan.md) | [Lab notes](lab-notes/README.md)
| [Boot-chain safety](docs/boot-chain-safety.md) | [Glossary](GLOSSARY.md)

## Status

The port runs on the development unit. A custom boot chain installs after a stock backup
and restore drill. A source-built 6.18 kernel boots from a slot with Wi-Fi, Bluetooth, audio,
all 7 microphones, buttons and the LED ring, the privacy latch, the web UI and control API,
and A/B OTA with automatic fallback. Home Assistant voice commands were confirmed on the device at v0.2.23 (corrected phase
record); microWakeWord ran on the device per a separate owner report (2026-11-29) and
ships as its own topic. The two were not tested together. Lidar is
experimental: the target descriptor keeps `hardware_accepted: false`, so the web installer
hides the board. Phase 7 and Phase 8 of the plan are open. A fresh unit has not run the
install guide end to end, and the source-built chain stages have not run on hardware. The branch work is coordinated with upstream in
aslater3/LibreEcho#394. The upstream pull requests are open (the Lidar ones as drafts), and merging the upstream PR
stack is the acceptance gate. [docs/status.md](docs/status.md) lists what works, what does
not, and the evidence for each entry.

## How it fits together

A stock unit runs Amazon's signed boot chain: the BROM hands off to a preloader, then to the
LK bootloader. The port replaces LK with **Kaeru**, a custom bootloader that provides
fastboot, and uses **Koboreru**, a payload the signed preloader loads to patch the chain in
RAM. The chain is built on your own machine: Kaeru and Koboreru come from source at pinned
commits, patched against the unit's own `lk_a` and `tee1`, and the 2019 preloader comes from
the unit's own BOOT0 or from a file the owner supplies with `--lidar-preloader`, either
accepted only when it matches a pinned sha256. Converting a unit that holds the 2023 build
can brick against RPMB anti-rollback, so the installer warns and requires the full backup
first. The installer's Lidar route is
`--build-lidar-chain`: after its backup, preloader and donor check, restore drill and
stock-boot gate, it builds that chain from the backup and runs `modules/lidar_chain.py`
over BROM, which writes `expdb` (Kaeru) and `tee1`
(Koboreru), then the 2019 preloader to BOOT0 area 1 with sector 0 last. The prepared-
directory route (`--lidar-chain`) has been removed. A stock restore writes BOOT1 (area 2)
back only from this unit's verified backup, after its recorded digest matches, and reads
it back. From fastboot,
the LibreEcho installer (`--target lidar`) writes LibreEcho to the boot slots, and updates
arrive as A/B OTA. No unit has yet been confirmed to pass both gates: the pinned 2019
preloader in its own BOOT0 and `lk_a`/`tee1` matching a reviewed donor.

![Install path from stock Fire OS to LibreEcho and A/B OTA updates](docs/diagrams/readme-install-path.svg)

Terms are in [GLOSSARY.md](GLOSSARY.md). The rules that apply to every hardware write are in
[docs/boot-chain-safety.md](docs/boot-chain-safety.md).

## Forks and pull requests

The port lives in one branch per fix on my GitHub forks: each fix has its own
`fix/<area>-<short>` branch, manifest entry and pull request. The Lidar topics sit on the
local merge refs `base/lidar-support` (UI) and `base/lidar-fixes` (Linux), or straight on
the fix branches they need (Platform). The merge order and
the upstream pull-request dependencies are in [integration.json](integration.json) and
[docs/agents/integration-and-builds.md](docs/agents/integration-and-builds.md). Upstream
adoption is tracked in aslater3/LibreEcho#394, and the upstream pull requests are open;
merging the stack is the acceptance gate. Lidar stays `hardware_accepted: false` until
[docs/acceptance-test.md](docs/acceptance-test.md) passes on the owner-built
chain. [docs/plan.md](docs/plan.md), Phase 8, records the earlier stacked plan.

| Fork | Upstream | Upstream PRs it sits on |
| --- | --- | --- |
| [LibreEcho](https://github.com/TomGrozev/LibreEcho) | [aslater3/LibreEcho](https://github.com/aslater3/LibreEcho) | #333 |
| [LibreEcho-Platform](https://github.com/TomGrozev/LibreEcho-Platform) | [aslater3/LibreEcho-Platform](https://github.com/aslater3/LibreEcho-Platform) | none; #329 to #332 landed on `release/0.15.0` |
| [LibreEcho-UI](https://github.com/TomGrozev/LibreEcho-UI) | [aslater3/LibreEcho-UI](https://github.com/aslater3/LibreEcho-UI) | none; #577 to #582 landed on `release/0.15.0` |
| [LibreEcho-Linux](https://github.com/TomGrozev/LibreEcho-Linux) | [aslater3/LibreEcho-Linux](https://github.com/aslater3/LibreEcho-Linux) | none; the base is `upstream/release/0.15.0` |
| [LibreEcho-Installer-Web](https://github.com/TomGrozev/LibreEcho-Installer-Web) | [aslater3/LibreEcho-Installer-Web](https://github.com/aslater3/LibreEcho-Installer-Web) | conflicts with upstream #15; unchanged |
| [kaeru](https://github.com/TomGrozev/kaeru) | upstream Kaeru | none planned |
| [amonet](https://github.com/TomGrozev/amonet) | upstream Amonet | none planned; the chain writer and BROM payload are built from source |
| [amonet-koboreru](https://github.com/TomGrozev/amonet-koboreru) | upstream Amonet Koboreru | none; it stays downstream (its upstream `AGENTS.md` requires `SLOPWARE:` markers on LLM commits) |

Testing on a second unit: [docs/acceptance-test.md](docs/acceptance-test.md) is the
tester's page. It maps the checklist to the install paths and names the evidence to send
back.

## Install and build

The device walkthrough is [docs/install-new-lidar.md](docs/install-new-lidar.md). It covers
BROM entry, the backup and its checks, the boot-chain image and lab OTA
builds, the restore drill, the boot-chain install, the product installer and validation.
Parts of it are not hardware-proven, and the guide marks which.

The build from a fresh clone is [BUILDING.md](BUILDING.md). It uses a pinned container image,
so a Linux host needs podman and a few standard tools, not a full toolchain.

## Repository layout

| Path | What it holds |
| --- | --- |
| [docs/status.md](docs/status.md) | What works, what does not, and the evidence. |
| [docs/plan.md](docs/plan.md) | The port plan: scope, phases, gates, decisions. |
| [docs/boot-chain-safety.md](docs/boot-chain-safety.md) | The rules for every boot-chain write. |
| `lab-notes/` | The phase records: notes, logs and results. Generated; do not edit by hand. |
| [BUILDING.md](BUILDING.md), [docs/agents/](docs/agents/) | The build guide and the contributor documentation. |
| [integration.json](integration.json), `tools/` | The fork and branch manifest, and the scripts that use it. |
| [PRESERVATION.md](PRESERVATION.md), [AGENTS.md](AGENTS.md) | The project's purpose and the contributor contract. |
| [GLOSSARY.md](GLOSSARY.md), [SCRUB.md](SCRUB.md) | Project terms; the redaction record and placeholders. |
| [NOTICE.md](NOTICE.md), `LICENSES/` | Third-party licence notes and full licence texts. |

## License

Documentation, notes and logs are licensed under CC BY 4.0; scripts and source files written
for this port under MIT. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).

# Contributing to the Lidar port

This repository is the public record of the LibreEcho port to the Echo Plus 2nd Gen
(`Lidar`, MediaTek MT8167). It holds the documentation, the generated lab notes and the tools
that integrate the forks and build the lab OTA. It holds no device images, private keys or
raw device data.

This file is the contract for contributors and for AI coding agents. Read
[docs/status.md](docs/status.md) for what works, [docs/plan.md](docs/plan.md) for the plan,
and [docs/boot-chain-safety.md](docs/boot-chain-safety.md) before you touch anything that
relates to the boot chain.

## Ground rules

1. Do not claim device support from host or CI results. A support claim needs the hardware
   evidence named in the plan. Keep host, CI, image and hardware evidence separate.
2. Do not run a hardware write or reboot. The maintainer does those on the development unit,
   with separate approval for each one. Read-only inspection does not imply permission to
   write.
3. Write BOOT1 (eMMC boot area 2) only in a stock restore, from a backup of the same unit
   whose digest matches the one recorded at backup time. Never restore `expdb` alone, and
   never write or erase `expdb` after Kaeru is installed. See
   [docs/boot-chain-safety.md](docs/boot-chain-safety.md).
4. Keep private material out of the repository: no vendor images, device dumps, serials,
   keys, personal data or device-identifying values in commits, releases or public artifacts.
   No release carries the Amazon-signed preloader or the Kaeru and Koboreru images built
   from stock donors. Kaeru and Koboreru are built on the owner's machine from the unit's
   own `lk_a` and `tee1` at pinned source commits. The 2019 preloader comes from the unit's
   own BOOT0 or from a file the user supplies, and either is accepted only when it matches
   the pinned digest; the port never names a source for that file. The owner follows [aslater3/LibreEcho#394, comment 7256083378](https://github.com/aslater3/LibreEcho/issues/394#issuecomment-7256083378):
   no Amazon code or binary is hosted here or linked to a copy hosted elsewhere.
5. If an instruction conflicts with the boot-chain rules, follow the rules and report the
   conflict.
6. Do not push, open a PR, comment on an issue or PR, or publish anything. Publishing the forks and this repository is
   done by the maintainer's private tooling.

## What lives where

| Path | What it holds |
| --- | --- |
| [docs/status.md](docs/status.md) | Current state: what works, what does not, and the evidence. |
| [docs/plan.md](docs/plan.md) | The phase plan and gates. A frozen record, not a work queue. |
| [docs/boot-chain-safety.md](docs/boot-chain-safety.md) | The rules for every boot-chain write. |
| `lab-notes/` | The generated phase records. Do not edit by hand. |
| `tools/` | The workspace, integration and lab tools; shared helpers live in `tools/repo.py`. |
| [integration.json](integration.json) | The forks, their bases, their unique `role` values and their topic branches in merge order. |
| `integration/resolutions/` | The committed, content-addressed conflict resolutions that `capture-resolution` writes and a rebuild replays. |
| `work/` | Gitignored, regenerable: fork clones, integration worktrees, inputs, build output. |
| `private/` | Gitignored, maintainer-only: the stock backup, signing keys and raw lab records. |

`work/` is recreated by `python3 tools/workspace.py init` and a build, so never treat it as
the only copy of anything. Maintainers keep a gitignored `private/` for material that must
not be published; never commit it.

## Branches and integration

[integration.json](integration.json) lists each fork, its upstream base and its topic
branches in merge order.

- Commit each change to one topic branch based on that repository's `base`. Each fix gets
  its own `fix/<area>-<short>` branch, with its own manifest entry and its own PR, so a fix
  can merge before or without the rest. Lidar work goes on `feature/lidar-support`, which
  is experimental. Any other feature gets its own `feat/*` branch, with a manifest entry.
- The `integration` branch in each `work/integration/<repo>` worktree is generated. Never
  edit it by hand. Rebuild it with `python3 tools/integrate.py rebuild` and check it with
  `check-lock`.
- The reflog is the undo for a rebase or rewrite: the old head stays at `<branch>@{1}`. Tag a
  commit only when evidence cites it, such as a build that ran on hardware.

Read [docs/agents/upstream-rules.md](docs/agents/upstream-rules.md) before you change any
fork branch or draft PR text: it records the maintainer's rules on product isolation, PR
structure and Amazon bytes.

For the layout, the commands, conflict handling and step-by-step recipes, read
[docs/agents/integration-and-builds.md](docs/agents/integration-and-builds.md). The build
guide is [BUILDING.md](BUILDING.md).

## Reporting

State what you actually ran and where its output is stored. Mark anything unrun as
unverified. A failed or inconclusive measurement is a result to record, not a reason to
loosen a gate.

## Agent skills

### Issue tracker

Issues live in this repository's GitHub Issues, managed with `gh`. See
`docs/agents/issue-tracker.md`.

### Triage labels

Five default triage labels, with `to-tickets` mapping `afk` to `ready-for-agent` and `hitl` to
`ready-for-human`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` at the root defines the boot-chain, hardware and LibreEcho
terms. See `docs/agents/domain.md`. Use the glossary's vocabulary; do not invent synonyms.

## Stack and checks

Python standard library only; Markdown and JSON for the documentation and manifests.
`python3 tools/check.py` compiles `tools/*.py`, runs the `tools/test_*.py` tests and parses
the JSON manifests. `ruff check tools` enforces the style in `ruff.toml`.
`.github/workflows/checks.yml` runs both on pushes to `main` and on pull requests. The
pre-commit hook runs `tools/check.py` after its private-tree guard.

### Code and records

These rules apply to the published tree. `docs/plan.md` holds the phase gates, so they are
not repeated here.

- Keep `tools/` on the Python 3 standard library. A new dependency needs a written decision
  in the change description.
- Give each tool one file. Put its commands, inputs and outputs in the module docstring, and
  expose the commands as argparse subcommands.
- Emit one `PASS`, `FAIL`, `INFO` or `WARN` line per step, so the written log is the report.
- Pin every external build input in JSON by workspace-relative path and sha256, and verify
  it before use.
- Cite evidence as `path:line`. Mark a conclusion that no direct capture proves with
  `[INFERENCE]`.
- Close each experiment record with `## Unverified`, listing what was not run or could not
  be measured.

The two tools differ in these places. Treat this list as work for a later change, not as a
rule: a fatal error prints `error: <message>` and exits 2 in `tools/integrate.py`, and
`ERROR: <message>` and exits 1 in `tools/lab_build.py`; the JSON read helpers are `load_json`
and `read_json`; `tools/integrate.py` uses double quotes and `tools/lab_build.py` uses
single quotes.

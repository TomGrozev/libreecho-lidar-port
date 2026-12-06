# Integration branches and lab OTA builds

The forks and generated worktrees live under `work/`. The topic branches combine
into an integration branch. `tools/integrate.py` and `tools/lab_build.py` build
and install a lab OTA, with the shared helpers (git runner, hashing, workspace root,
manifest and lock loading) in `tools/repo.py`. `AGENTS.md` holds the rules and
[BUILDING.md](../../BUILDING.md) is the fresh-clone build guide; below are the
layout, the commands and the recipes.

## Layout

| Path | Purpose |
| --- | --- |
| `work/forks/<repo>` | Your fork checkout, cloned by `tools/workspace.py init`. Extra worktrees may be attached for topic work. |
| `work/integration/<repo>` | Generated worktree on branch `integration`. Rebuilds replace its contents. |
| `integration.json` | Per-repo fork and upstream URLs, base, a required unique `role`, `in_ota`, and the topic list in merge order; each topic's `base` must be the repo base, a declared generated base, or an earlier topic in the same repo. The `history_since` shallow boundary is a top-level default with an optional per-repo override. A repo's fork checkout is `work/forks/<name>` and its integration worktree is `work/integration/<name>`; the tools find a repo by its `role`. |
| `integration/resolutions/` | Committed conflict resolutions, content-addressed at `integration/resolutions/<repo>/<sha256>/`: the digest covers the sorted conflicted paths and each path's normalized `[mode, blob, stage]`. `capture-resolution` writes here; a rebuild replays the entry whose key matches. |
| `work/integration/integration.lock.json` | Written by a rebuild: each integration head, the base, the topic heads, the manifest sha256, and per repo the replayed resolution keys (`resolutions`) with their digest (`resolutions_sha256`). |
| `work/inputs/` | Public build inputs fetched and hash-verified by `workspace.py init`. `init` ends by removing inputs no build reads; see [Disk use](#disk-use). |
| `work/builds/v<version>/` | Build output: boot images, OTA bundle, logs, `provenance.json`, `SHA256SUMS`. After every build and `fetch`, the tool keeps the 3 newest promoted builds and the 5 newest failed attempts. |
| `private/` | Private build inputs: `private/local.json` (input paths) and the OTA signing keys. Never published, never committed. |

You never edit the integration worktree by hand. A rebuild recreates the branch
from the manifest base and replays the topic merges.

The manifest names these forks, each cloned under its `work/forks/` path:

| Repo | `role` |
| --- | --- |
| `LibreEcho-Platform` | `platform` |
| `LibreEcho-UI` | `ui` |
| `LibreEcho-Linux` | `linux` |
| `LibreEcho` | `libreecho` |
| `LibreEcho-Installer-Web` | `installer-web` |
| `kaeru` | `kaeru` |
| `amonet` | `amonet` |
| `amonet-koboreru` | `koboreru` |

`tools/check.py` fails when a manifest repo has no row here.

## Prepare steps

`python3 tools/workspace.py init` clones the forks, rebuilds the integration branches and
their lock, prepares the build image and fetches the public build inputs; the fresh-clone
quickstart in [BUILDING.md](../../BUILDING.md) walks through `init`, `keygen`, `doctor` and
the build. `init` ends by removing the inputs no build reads
(see [Disk use](#disk-use)). `python3 tools/workspace.py doctor` reports what a build
still needs in one list and exits 1 while anything is missing.

The flags:

- `--no-integrate` skips the integration rebuild.
- `--no-image` skips the build image and builds the Amonet payload with host tools.
- `--build-image` builds `libreecho-build:local` from the product's
  `build/container/Containerfile`, even when `tools/lab-build.json` pins a digest.
- `--no-inputs` skips the input fetch.

## The build image

The image is built from the product's `build/container/Containerfile` and pinned by
digest in `tools/lab-build.json`. It installs its host packages from the regular Ubuntu
mirrors, so a build does not depend on the snapshot origin.

- `python3 tools/workspace.py image build` builds `libreecho-build:local` and
  `<name>:inputs-<digest>` from the integration worktree. It refuses uncommitted changes
  under the image input paths.
- `python3 tools/workspace.py image push` pushes the inputs tag, pins the digest that
  `podman push` reports, and writes `tools/build-image-packages.txt` from the image.
- `python3 tools/workspace.py image pin [--tag TAG]` resolves a ghcr tag to its digest
  and reads its `org.libreecho.image.inputs` label. `TAG` defaults to the current inputs
  digest.

The digest of the image inputs is the output of the product's
`build/container/inputs-digest.sh`. Each image carries it as
`org.libreecho.image.inputs`, and every push is tagged `inputs-<digest>`. `doctor`
reports a pin whose `inputs` value differs from the current digest. The product fork's
`.github/workflows/build-image.yml` builds and pushes the image on a push to the fork.

## Branch model

Each repository has one base ref in `integration.json`. A topic branch starts
from that base unless its `topics` entry sets `base` to another topic, which
stacks the branches in merge order. Each fix has its own branch, manifest entry
and PR.

| Topic | Use |
| --- | --- |
| `fix/<area>-<short>` | One fix per branch. It needs its own manifest entry and its own PR, so it can merge before or without the rest. |
| `feat/<name>` | A general feature that is not Lidar-specific. It needs its own manifest entry and its own PR. |
| `feature/lidar-support` | Lidar work, experimental. In Platform it stacks on `feat/image-control-plane`; in UI on the generated `base/lidar-support`; in Linux on the generated `base/lidar-fixes`; in LibreEcho on the repo base; in Installer-Web on `fix/install-hide-unaccepted-boards`. Its manifest `topics` entry sets `base` when it is not the repo base. |

The Thread/Zigbee radio topic (`feat/lidar-radio`, which stacked on `feature/lidar-support`
and on Platform's generated `base/lidar-radio`) is out of the manifest: the branches and
their draft pull requests stay on the forks, but the integration build does not include
them. The `radio-health` hooks it used (`feat/radio-health-gate`, `feat/radio-hooks`,
`fix/wifi-activate-before-profile-gate`) stay in the build.

### Generated base branches

A base branch is a merge of the fix branches and upstream PR heads that a Lidar
topic stacks on. It is a **local build artifact, never pushed and never a PR**:
the manifest declares it and `rebuild` generates it, so anyone who clones the
port repo and runs `rebuild` gets the same base. The fork carries only the topic
branches.

Each base is declared in the repo's `bases` block in `integration.json`, keyed by
branch name, with the parts to merge onto the repo's `base`:

```json
"bases": {
  "base/lidar-support": {
    "branches": ["feat/audio-profile", "fix/audiod-pga-mute-gain",
                 "fix/esphomed-mac-fallback", "feat/target-hooks",
                 "feat/about-device-table"]
  }
}
```

- `upstream_prs`: upstream PR heads merged first (fetched like the repo's other PRs).
- `branches`: local fix branches merged next, in order.
- Platform's Lidar branch has no fix base: it stacks on the
  `feat/target-descriptor-fields`, `feat/vendor-import-import-profile`,
  `feat/image-control-plane` chain, and the other fix branches join it in the
  integration branch.
- UI's `base/lidar-support` merges `feat/audio-profile`,
  `fix/audiod-pga-mute-gain`, `fix/esphomed-mac-fallback`, `feat/target-hooks`
  and `feat/about-device-table`.
  `feat/wake-word-selection` sits on `release/0.15.0`.
- Linux's `base/lidar-fixes` merges `fix/aic32x4`, `fix/musb-fixes`,
  `fix/amz-privacy-style` and `feat/amz-privacy-state-line`.
- LibreEcho declares no base. Its `feature/lidar-support` stacks on `release/0.15.0`
  directly.
- Installer-Web declares no base. Its `feature/lidar-support` stacks on
  `fix/install-hide-unaccepted-boards`.

`rebuild` keeps a base that still holds every input with only merges on top, so
the topics stacked on it (and a signed rewrite of it) stay valid. When an input
moves, it regenerates the base in a temporary worktree (merges replayed from
`integration/resolutions/`), points the local ref at the result, then builds the
integration branch on top; the topics that stack on it must then be rebased onto
the new base. If a base-generation conflict has no stored resolution, the
temporary worktree is kept so the operator can resolve and capture it. A new
Lidar dependency is added to the base's `branches` list. There is no separate base
branch to maintain or force-push.

`private/tools/reauth.py` reads the same `bases` block and signs the base merges
before the topics. It keeps the upstream PR and fix branch commits unchanged.

The manifest order is the merge order. `rebuild` merges each topic with
`git merge --no-ff`, so the integration history keeps one merge commit per topic.

The maintainer's rules for what may go on these branches and how PRs are structured are in
[docs/agents/upstream-rules.md](upstream-rules.md).

Old heads stay reachable through the reflog, not a tag. A rebase or rewrite leaves the
old head at `<branch>@{1}`, and each fork sets `gc.reflogExpire` and
`gc.reflogExpireUnreachable` to `never` so it does not expire. Tag a commit only when
evidence cites it, such as a build that ran on hardware.

## tools/integrate.py

Run it from the workspace root. `--workspace PATH` or `$LIBREECHO_WORKSPACE` overrides
the root.

`python3 tools/integrate.py status [repo...]` prints, for each repository: the base and
its commit, the integration worktree branch, head and dirty state, and each topic's
ahead/behind count, whether the base contains it, where it is checked out, its changed
file count, and any files two topics share. `--strict` exits 1 when an integration or
topic worktree is dirty, or a topic does not contain the manifest base commit.

`python3 tools/integrate.py audit [repo...]` is read-only and reports, per repository:
topic commits already in the base (`git cherry` patch-id matches), the same patch-id on
two topic branches, topics not based on the manifest base, and branches on the `fork`
remote that the manifest does not list. It exits 1 when any repository has a problem.

`python3 tools/integrate.py rebuild [repo...]` recreates the integration branch and
writes the lock (`write_lock`, run by `cmd_rebuild`):

- It turns `rerere.enabled` and `rerere.autoupdate` off in the fork, so a local
  `rr-cache` can never commit a conflict on its own. It sets `gc.reflogExpire` and
  `gc.reflogExpireUnreachable` to `never`.
- It fetches only the base branch and the manifest's upstream PR heads from the base
  remote, shallow from the repo's `history_since` and without tags. A tag or local base
  is not fetched unless it is missing, then that tag alone is fetched. `--no-fetch` skips
  this.
- If the shallow cut hides a merge base a merge or generated base needs, it fails and
  names the repo's `history_since` override instead of merging on the wrong base.
- It refuses a dirty integration worktree, then resets the branch to the base and
  merges the topics in manifest order.
- It refuses while `integration.json` or `integration/resolutions/` has uncommitted
  changes in the port repo, so the lock pins committed inputs;
  `--allow-dirty-manifest` overrides that.
- `--only-in-ota` skips repositories whose `in_ota` is not true.
- It refuses while a lab build holds `work/builds/.build.lock`, because resetting a
  worktree mid-compile makes the compiler read half-merged files. Only the build's own
  call passes `--allow-during-build`; an environment variable does not exempt a
  rebuild, so a stray export cannot skip the check.

`python3 tools/integrate.py check-lock` verifies that the lock's manifest sha256 matches
the checkout, that each repo's `resolutions_sha256` matches its `resolutions` list, and
that each recorded worktree exists, is clean, and has the recorded head
(`cmd_check_lock`). It warns about resolution-store entries no merge replays.

`python3 tools/integrate.py prune-resolutions` lists resolution-store entries no current
merge replays, judged from the lock's per-repo replay record (a kept generated base
carries its previous record forward). It is a dry run by default; `--apply` deletes the
listed entries from the store.

### Conflict handling

A conflicting merge stops the rebuild and leaves the merge in progress. Resolve it in
one of two ways:

1. Fix the commit on the topic branch, then rerun the rebuild. This is the normal fix
   when the topic itself is wrong.
2. Resolve once in the worktree and record the resolution in the committed store:
   edit the files, then run:

   ```
   python3 tools/integrate.py capture-resolution --repo <repo> --part <topic-or-upstream-pr> \
       [--worktree <path>] [--target <branch>]
   ```

   The command reads the unmerged index stages, refuses conflict markers and worktree
   changes outside the unmerged set, writes
   `integration/resolutions/<repo>/<sha256>/`, stages the paths, and runs
   `git commit --no-edit`. Commit the store in the port repo, then rerun the rebuild.

`capture-resolution` defaults `--worktree` to the repo's integration worktree and
`--target` to `integration`. For a generated base, pass `--target base/<name>` and the
temporary worktree the failed rebuild printed. The store is content-addressed: the key is
a sha256 over the sorted conflicted paths and each path's normalized `[mode, blob,
stage]`, with a virtual stage 1 from a criss-cross merge dropped before hashing, and the
same conflict reached from a generated base and from `integration` is stored once. The
key is stable across clones and git versions, and it changes exactly when the merge
inputs change: a moved input hashes to a new key and needs a fresh `capture-resolution`.
On a rebuild, every unmerged path must match the stored signature. A missing entry keeps
the old failure and names the capture command; a mismatch fails closed and names the
unmatched path. A failed rebuild keeps that repo's previous lock entry, and `rebuild` and
`check-lock` warn about store entries nothing replays.

Do not commit unrelated work in the integration worktree. `capture-resolution` records
only the paths that are still unmerged.

`python3 tools/integrate.py capture-resolution` requires a merge in progress
(`MERGE_HEAD`). A store entry is reviewed data in the port repo, not a local cache, so
a fresh clone replays it without any `rr-cache`.

## tools/lab_build.py

`python3 tools/lab_build.py build` produces a signed lab OTA from the integration
worktrees (`cmd_build`). It holds a non-blocking `flock` on
`work/builds/.build.lock` for the whole build, including the container run, so a second
build fails instead of corrupting the first. The steps are:

1. Read `tools/lab-build.json` and pick the version. The default is the highest
   successful lab version plus one patch, so a failed attempt's version is used
   again; `--version X.Y.Z` overrides it.
2. Unless `--no-integrate` is set, run `integrate.py rebuild --only-in-ota` and then
   `check-lock`.
3. Read the lock, compute the source id from its heads, and refuse a dirty or missing
   integration worktree. A successful attempt with the same source id is reused
   unless `--rebuild` is set.
4. Start an attempt directory named `<stamp>-v<version>-<source id>` and drive the
   product's own build from the LibreEcho integration worktree inside the build image
   (`build/build.sh --target lidar --profile ota --no-publish`). That produces
   the kernel, the UI bundle, the boot images (sized by `BOOT_SIZE`), the audio
   engine and the feature payloads, and runs the product OTA pipeline:
   `build/ci/plan-target-manifest.py --target lidar` emits the run directory
   (`feature-plan.json`, `feature-assets.json`, `target.manifest`, `ota-assets/`
   and the provenance record), then `build/ci/ota_v3_product.py` signs it with
   the lab key. The release tag is the product's dev form that `release_tag()`
   derives: `sha7` is the LibreEcho integration head, `source_id` hashes the
   product, Platform, Linux and UI lock heads, and `build_id` hashes
   `lab:<version>`. The signed tar is `libreecho-<tag>.ota.tar`, and the target's
   published asset names carry the `libreecho-lidar-` prefix.
5. Run the verification checks against the tar, the run directory and the built
   artifacts, assemble `release/` with the product's `build/ci/prepare-dev-release.py`
   (the initial-install bundle, feature assets, completeness record and
   `*-SHA256SUMS`), and check that directory with the product installer's own
   `_prepare()`. The lab key and the `preserve` feature policy are accepted; the
   hosted-release admission checks are not.
6. Write `provenance.json` and `SHA256SUMS`, and promote the attempt to
   `work/builds/v<version>/`. `provenance.json` records the release assets under
   `release_assets`, `lab_install.py --release-dir work/builds/v<version>/release`
   and the install document use that directory.

The build runs in the image named by `build_image` in `tools/lab-build.json`: with a
digest, `name@digest`; the digest is the reproducibility pin. With a null digest it uses
the local tag `libreecho-build:local`.
`LIBREECHO_BUILD_IMAGE` overrides the image. `--no-container` builds with the host
toolchain instead. A promoted build refuses to overwrite an existing non-empty version
directory. Failed attempts stay under `work/builds/` for inspection, and the five newest
are kept. Retention also prunes leftover `.staging-*` directories and `*.superseded-*`
build trees under `work/builds/`.

## Disk use

A build and the inputs it reads together use tens of gigabytes. The workspace cleans
itself up at the moments listed here; `MIN_FREE_DISK` in `tools/workspace.py` keeps
`doctor` warning below 20 GB of free space.

After every successful `python3 tools/lab_build.py build` and `fetch`, the tool applies
this retention:

- It keeps the 3 newest promoted builds under `work/builds/`, by version, plus the
  build that `.last-build` names. It keeps the 5 newest failed attempts.
- It moves the product run into the build instead of copying it, and deletes the
  product runs beyond the 5 newest under `work/product-build/out/runs/`.
- It hardlinks identical files across the kept builds: the same squashfs appears in
  `run/` and in `release/` of one build, and identical files repeat across versions.

`python3 tools/lab_build.py prune` lists what it would remove; `--apply` removes it. It
waits for a running build instead of touching the builds it holds.

`python3 tools/workspace.py init` ends by removing the inputs no build reads:

- `onnxruntime-source` and the source Piper voices. A later build fetches them again
  when the neural closure or the TTS voices must be rebuilt; the build ships the derived
  voices.
- Archives kept beside the unpacked tree they produced.
- The Arm GNU toolchain under `work/inputs/arm-gnu-toolchain/`, archive and unpacked
  tree. `brom-payload` and `boot-chain` fetch it again when they run, and the removal
  after those steps frees it again.
- Stale directories from older workspace layouts.

The OpenThread Border Router input is staged only while the Platform worktree carries
its `SOURCE.lock`.

The environment for the product build step (build roots, toolchain variables,
the signing key paths, the OpenThread Border Router source) is the
product fork's `build/README.md`, section "Building Lidar locally"; you
supply the signing key pair through `private/local.json` (see
[BUILDING.md](../../BUILDING.md)).

`--lock PATH` reads another lock and implies `--no-integrate`. `--ota-signing-key`
and `--ota-public-key` override the `private/local.json` paths.

What `lab-build.json` holds:

- `build_image`: the image name, digest and input digest, or a null digest for the local
  tag.
- `builds_dir`: the output root, `work/builds`.
- `values`: the product build arguments, `target` and `profile`.

The build directory under `work/builds/` holds `build.log`, `provenance.json` (tool,
config, image, manifest, lock with heads, sources, private input digests, product run,
OTA and outputs, with the check list) and `SHA256SUMS`. A failing check fails the build.

`push` is the maintainer's entry point for the CI build (`cmd_push`): it fast-forwards
each fork's topic branches and the port's `main`, then dispatches
`.github/workflows/lab-build.yml`. The workflow runs `ci-setup` to point `work` at the
persistent `/lab-cache` volume, `init --no-image --sync-forks`, `check-lock`, then
`build --no-container` with `/lab-private` signing key paths. It uploads the
whole build directory as the public `libreecho-lidar-ota` artifact (7 days). A guard fails
the run if the signing seed's bytes or hex text appear in that directory. The artifact
is the deploy closure: `deploy` verifies every file `provenance.json` lists.

`fetch [RUN]` (`cmd_fetch`) downloads the artifact, verifies every `SHA256SUMS` entry and
installs it as `work/builds/v<version>/`, ready for `deploy`. `RUN` defaults to the latest
successful run. The self-hosted runner, its mounts and the approval rule for fork
pull-request workflows are set up outside this repository.

`python3 tools/lab_build.py deploy VERSION --host HOST --yes` installs a finished build
over Wi-Fi adb (`cmd_deploy`). It refuses without `--yes`, rechecks the deliverables against
`provenance.json`, pushes the signed tar and every `ota-assets/` file into
`/data/libreecho/update/asset-cache/<sha256>.part`, and runs
`libreecho-update-fetch assemble-generation` on the device. The device assembles
`/data/libreecho/generations/<txn>` from the signed manifest and those cached parts
without a network fetch, then `libreecho-update install` writes the inactive slot.
Deploy reboots into that slot and polls until it reports the expected generation as
installed, up to 20 minutes. It then reads the boot slot back and compares its hash.
`--host` defaults to `$LAB_DEVICE_HOST`, then `$LIDAR_WIFI`.

The device assembly reads each cached part only when its size and sha256 match the
signed manifest (`libreecho-generation` `assemble`); a cache miss falls back to an
allowlisted HTTPS release base, which deploy seeds against so this cannot happen.
This offline path is reasoned from the Platform script and has not yet run on the
device.

Deploy writes the device and reboots it, so each run needs its own hardware approval.
Build never talks to the device.

`python3 tools/lab_build.py boot-chain --backup-dir DIR --out OUT` builds the Lidar
boot-chain images from a stock backup directory such as the `backup/` stage of
[tools/lidar_lab.py](../../tools/lidar_lab.py) (the lab gates that
`tools/lab_install.py` runs) leaves under the session directory. Kaeru patches `DIR/lk_a.bin`
into `lidar-kaeru.bin` and Koboreru uses `DIR/tee1.bin` as its donor for
`tee-payload.bin`. It refuses a missing donor, or one that does not match the backup
manifest when the manifest is present. It also refuses a donor whose sha256 is not in the
reviewed `release/lidar-donors.json` table, so a chain is never built from unreviewed
firmware. It builds in a scratch copy under `work/`, never in
`work/integration/`, because `integrate.py` runs `git clean -fd` on those worktrees. By
default it runs in the build image with the pinned Arm GNU toolchains from `work/inputs/`
and a venv of pinned Python packages under `work/`; `--no-container` uses host tools. The
product installer builds the same chain itself with `--build-lidar-chain`, so OUT is for
lab inspection and records; the prepared-directory `--lidar-chain` route has been removed.
OUT receives the two images, the preloader (only from the backup's BOOT0 when it matches
the pinned 2019 digest), the Amonet chain-writer tree, `SHA256SUMS` and `provenance.json`
(source heads from the lock, donor and toolchain digests). A unit whose BOOT0 holds any
other preloader is unsupported. OUT must sit outside any git checkout or under its
`private/`, because the images embed Amazon LK and TEE bytes.

## Upstream pull requests

`integration.json` may list `upstream_prs` for a repository. `integrate.py rebuild`
merges the base, then each listed upstream PR in order, then the topic branches, so
the integration branch carries the upstream state our topics sit on. The lock records
each PR head, and `check-lock` verifies it. The manifest pins:

| Repo | Base | Upstream PRs, in merge order |
| --- | --- | --- |
| LibreEcho-Platform | `upstream/release/0.15.0` | none; the Lidar topic sits on `feat/image-control-plane` |
| LibreEcho-UI | `upstream/release/0.15.0` | none; the Lidar topic sits on the generated `base/lidar-support` |
| LibreEcho | `upstream/release/0.15.0` | #333; every topic, the Lidar one included, sits on `release/0.15.0` or on another topic |
| LibreEcho-Linux | `upstream/release/0.15.0` | none; the Lidar topic sits on `base/lidar-fixes`, which starts from this base |

`amonet-koboreru` stays downstream. Its upstream `AGENTS.md` requires `SLOPWARE:` markers
on commits, issues and pull requests made by an LLM, so the owner keeps the Koboreru
patches in his fork and builds from it. It is not proposed upstream.

The UI wake topic (`feat/wake-word-selection`) also needs Platform's
`feat/micro-wake-word`, so the Platform PRs must merge before the UI wake PR builds
against the integration branch.

The overall adoption is tracked in aslater3/LibreEcho#394. Each topic pull request
references it, and the Lidar targets stay `hardware_accepted: false` until the owner-built
chain passes [acceptance-test.md](../../docs/acceptance-test.md) on
hardware.

## Recipes

### Publishing

Publishing the forks is done by the maintainer's private tooling, which is not part of this
repository. `integrate.py` only reads the local forks and writes under `work/`.
`lab_build.py build` and `deploy` do not push; `lab_build.py push` is the maintainer's CI
entry point and runs `git push` on every manifest topic and on the port's `main` (with
`--force-with-lease` when `--force` is given), then dispatches the workflow.

### Add a fix

1. In the fork, create the fix branch from its base:
   `git switch -c fix/<area>-<short> <base>`.
2. Commit the fix there.
3. Add the branch to the repository's `topics` in `integration.json` with
   `"scope": "general"`, in merge order.
4. If the Lidar branch needs the fix, add the fix branch to the generated base it stacks
   on (`bases.base/lidar-fixes.branches` in Linux, `bases.base/lidar-support.branches`
   in UI) in `integration.json`, then run `rebuild`; the generated base merges it and
   `feature/lidar-support` stays stacked on the base. Platform and LibreEcho have no
   Lidar fix base: rebase `feature/lidar-support` onto the fix branch and set its `base`.
5. Run `integrate.py status`, then `rebuild`, then `check-lock`.

### Add a Lidar change

1. Commit on `feature/lidar-support` in the fork.
2. Run `integrate.py rebuild <repo>` and `check-lock`. The branch is already in the
   manifest, so the merge order does not change.
3. When the change needs a general fix, add the fix on its own `fix/*` branch and wire it
   in as in step 4 of "Add a fix"; never merge into a generated base by hand.

### Add a new feat/* topic

1. Create `feat/<name>` from the repository base in the fork and commit there.
2. Add an entry to that repository's `topics` in `integration.json`:
   `{"branch": "feat/<name>", "scope": "general"}`, in the order it should merge.
3. Run `integrate.py rebuild`, then `check-lock`.
4. Record the branch and its PR body in the notes you keep outside this repository;
   `docs/plan.md` Phase 8 is a frozen record and does not change.

### Rebase onto a moved upstream

1. Note the old head with `git rev-parse <branch>`; after the rebase it stays at
   `<branch>@{1}`.
2. Fetch the base remote and rebase the topic onto the new base.
3. If the base ref changed, update `base` in `integration.json`.
4. Resolve conflicts on the topic branch, never in the integration worktree, when the
   topic is what changed.
5. Run `integrate.py rebuild` and `check-lock`.

### Cut a lab OTA

1. Run `python3 tools/integrate.py rebuild --only-in-ota` and `check-lock`.
2. Run `python3 tools/lab_build.py build`. Note the version it prints.
3. Read `work/builds/v<version>/build.log` and `provenance.json`; every
   check must pass.
4. Install only after separate hardware approval:
   `python3 tools/lab_build.py deploy <version> --host <device>:5555 --yes`.

The build is host evidence. A new integration kernel is untested on hardware until a
deploy confirms the slot.

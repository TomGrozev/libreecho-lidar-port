#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Build and deploy a Lidar image with the product build.

`build` rebuilds the per-repo `integration` branches (tools/integrate.py),
checks the lock, refuses a dirty or missing integration worktree, and then runs
the product's own Lidar build from the integrated LibreEcho checkout:

    work/integration/LibreEcho/build/build.sh --target lidar --profile ota --no-publish

The product build is the only Lidar build; this tool supplies its environment
from `work/inputs`, `work/product-build` and the paths in `private/local.json`,
then moves the immutable product run into `work/builds/v<version>/` with
`SHA256SUMS` and `provenance.json`, so `work/product-build/out/runs` keeps no
copy of a successful run.

`deploy` installs a finished build over Wi-Fi.  It writes the device's inactive
boot slot and reboots the device; it therefore needs --yes and an explicit host
(or `device_host` in private/local.json).

`build` runs the product build inside the pinned `libreecho-build` container
image by default, so the host toolchain does not matter. `--no-container`
builds with the host toolchain instead; `LIBREECHO_BUILD_IMAGE` selects another
image. The cluster workflow runs `build --no-container` inside that image and
`ci-setup` first points `work` at the persistent `/lab-cache`.

`push` is the one command the maintainer runs from Coder: it pushes the topic
branches to each fork and the port's `main`, then dispatches the cluster
workflow. `fetch` downloads that run's public artifact, verifies `SHA256SUMS`
and installs it as `work/builds/v<version>/`. The artifact carries only the OTA
bundle and the records; the product run directory stays on the runner.

usage:
  tools/lab_build.py ci-setup --work-root /lab-cache [--workspace DIR]
  tools/lab_build.py build [--version X.Y.Z] [--no-integrate] [--lock PATH]
                           [--no-container] [--workspace DIR] [--rebuild]
                           [--ota-signing-key PATH] [--ota-public-key PATH]
  tools/lab_build.py push [--force] [--version X.Y.Z] [--workspace DIR]
  tools/lab_build.py fetch [RUN-ID|latest] [--workspace DIR]
  tools/lab_build.py deploy VERSION --host HOST --yes [--workspace DIR]
  tools/lab_build.py prune [--apply] [--workspace DIR]
  tools/lab_build.py brom-payload [--no-container] [--workspace DIR]
  tools/lab_build.py boot-chain --backup-dir DIR --out DIR
                                [--no-container] [--workspace DIR]

`--lock PATH` skips `tools/integrate.py` and reads a hand-written lock instead.
The version defaults to the highest successful build under work/builds plus one
patch, so a failed attempt's version is used again; the first build on an empty
cache needs `--version` (the workflow asks for it too). A successful attempt
whose source id matches the lock is reused
unless `--rebuild` is passed. `prune` and every successful `build` keep the
newest three promoted builds (`vX.Y.Z` by version), the build `.last-build`
points at, and the five newest failed attempts; older promoted builds and
abandoned staging/superseded trees are deleted. Failed product runs under
`work/product-build/out/runs` are kept newest five. Identical files across the
kept builds are hardlinked by their recorded sha256, and `work/inputs` drops
the inputs no build reads (fetched again when a step needs them). `prune`
without `--apply` only lists what it would remove; it waits for a running
build instead of failing. `brom-payload` and `boot-chain` drop the arm-gnu
toolchains once they finish.

`brom-payload` builds the Amonet BROM payload in work/integration/amonet with
the pinned arm-none-eabi toolchain; `workspace.py init` runs it. `boot-chain`
builds Kaeru and Koboreru from the stock LK and TEE in a `tools/lidar_lab.py
backup` directory, in a scratch copy under work/boot-chain. It also stages the
Amonet chain-writer tree and the pinned 2019 preloader beside them. The
preloader comes only from the backup's own `boot0`, when that matches the pin;
a unit whose BOOT0 holds any other preloader is unsupported. The output carries
`SHA256SUMS` and `provenance.json` and must sit under
`private/` or outside any git checkout. Both commands run in the build image
with the pinned Arm GNU toolchains unless `--no-container` selects the host
toolchains.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import filecmp
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import lab_release
import workspace
from repo import (
    LOCK_REL,
    Fail,
    fork_path,
    git,
    git_out,
    load_manifest,
    read_lock,
    repo_by_role,
    sha256_file,
    workspace_from,
)

ROOT = workspace_from()
CONFIG_REL = 'tools/lab-build.json'
MANIFEST_REL = 'integration.json'
# The workflow uploads this run's directory, not whichever version sorts last
# on the shared cache.
LAST_BUILD_REL = 'work/builds/.last-build'
INTEGRATE_REL = 'tools/integrate.py'
LOCAL_REL = 'private/local.json'
WORK_REL = 'work'

# The cluster workflow and its artifact. `push` dispatches it; `fetch` reads it.
CI_WORKFLOW = 'lab-build.yml'
CI_ARTIFACT = 'libreecho-lidar-ota'
CI_SUMS_FILE = 'SHA256SUMS'
CI_PROVENANCE_FILE = 'provenance.json'

PROMOTED_RE = re.compile(r'v(\d+)\.(\d+)\.(\d+)')
DEFAULT_IMAGE_NAME = 'ghcr.io/tomgrozev/libreecho-build'
LOCAL_IMAGE = 'libreecho-build:local'
SOURCE_ID_RE = re.compile(r'^[0-9a-f]{16}$')
ATTEMPT_KEEP = 5
# Promoted builds (`vX.Y.Z`) are the ones a deploy picks by version; older ones
# only hold duplicate bytes. `.last-build` is kept in addition to these.
PROMOTED_KEEP = 3

# Manifest roles the product build needs; the manifest names each repo.
BUILD_ROLES = ('platform', 'ui', 'linux', 'libreecho')
# Manifest roles the BROM/boot-chain commands read. Its scratch tree and
# provenance record stay keyed by the repo names, as they were before roles
# existed, so a renamed fork does not move the recorded paths.
BOOT_CHAIN_ROLES = ('kaeru', 'koboreru', 'amonet')


# Derived paths follow ROOT, so `--workspace` (via repo.workspace_from) moves
# every one of them. `tools/workspace.py init` stages the inputs the product
# build reads through the same variables the hosted release job sets.
def inputs_root() -> Path:
    return ROOT / 'work/inputs'


def public_deps_root() -> Path:
    return inputs_root() / 'public-deps'


def aarch64_root() -> Path:
    return inputs_root() / 'aarch64-root'


def armhf_root() -> Path:
    return inputs_root() / 'armhf-root'


def musl_root() -> Path:
    return inputs_root() / 'toolchain'


def build_root() -> Path:
    return ROOT / 'work/product-build'


def mbedtls_venv() -> Path:
    return build_root() / 'mbedtls-build-venv'


def ota_gate_python() -> Path:
    """The reviewed PyNaCl closure the product's OTA gate steps import.

    Staged from the wheelhouse because the 3.11 in the build image carries no
    site packages.
    """
    return build_root() / 'ota-gate-python'


def build_lock() -> Path:
    """The build lock: an fcntl.flock, not a pid file, so it cannot go stale."""
    return ROOT / 'work/builds/.build.lock'


def arm_toolchain_root() -> Path:
    return inputs_root() / 'arm-gnu-toolchain'


def boot_chain_root() -> Path:
    """Scratch for `boot-chain`: integration sources, donors and the venv."""
    return ROOT / 'work/boot-chain'


CONTAINER_ID = 1000

# The product's whole-target contract fixes the five feature ids and their order.
FEATURE_ORDER = ('airplay2', 'tts', 'wakeword', 'stt', 'assistant')

LOCAL_INPUT_KEYS = ('ota_signing_key', 'ota_public_key')

# The build image has no ARM cross compiler; these Arm GNU Toolchain 15.2.Rel1
# x86_64 releases are fetched into work/inputs/. The digests are Arm's own,
# from the `.sha256asc` file published beside each archive under ARM_GNU_URL.
ARM_GNU_URL = 'https://developer.arm.com/-/media/Files/downloads/gnu/15.2.rel1/binrel/'
ARM_TOOLCHAINS = {
    'arm-none-eabi': {
        'source_url': ARM_GNU_URL + 'arm-gnu-toolchain-15.2.rel1-x86_64-arm-none-eabi.tar.xz',
        'source_sha256': '597893282ac8c6ab1a4073977f2362990184599643b4c5ee34870a8215783a16',
    },
    'arm-none-linux-gnueabihf': {
        'source_url': ARM_GNU_URL
        + 'arm-gnu-toolchain-15.2.rel1-x86_64-arm-none-linux-gnueabihf.tar.xz',
        'source_sha256': '3c65d820a6b8f677f8f6fbfc749fe00a4f16dde12341436c9df5b7092a47c0fb',
    },
}
# Kaeru's utils/requirements.txt with every version fixed. liblk has no release
# tags, so it is pinned to its default-branch head.
BOOT_CHAIN_REQUIREMENTS = (
    'capstone==5.0.6',
    'pyasn1==0.6.5',
    'liblk @ git+https://github.com/R0rt1z2/liblk.git@75c8f14f16457b6c53d950d18d1ed7d2a665bed6',
)
# Kaeru's Makefile defaults to Debian's arm-linux-gnueabihf- prefix.
KAERU_CROSS_COMPILE = 'arm-none-linux-gnueabihf-'
BROM_SOC = 'mt8167'
AMONET_REPO = 'amonet'
KAERU_REPO = 'kaeru'
KOBORERU_REPO = 'amonet-koboreru'
# The reviewed stock donor table lives in the product, where the chain is built.
LIDAR_DONORS_REL = 'release/lidar-donors.json'
LIDAR_DONOR_REPORT = 'https://github.com/aslater3/LibreEcho/issues/394'
# The two stock areas `tools/lidar_lab.py backup` writes that the builds patch.
DONOR_AREAS = ('lk_a', 'tee1')
BACKUP_MANIFEST = 'backup-manifest.json'
KAERU_OUTPUT = 'lidar-kaeru.bin'
KOBORERU_BUILT = 'tee-payload-lidar.img'
KOBORERU_OUTPUT = 'tee-payload.bin'
PRELOADER_OUTPUT = 'preloader.img'
# The Amazon-signed 2019 preloader. The Amonet chain writer refuses any other
# image, so staging it here checks the same digest before the output is used.
PRELOADER_SHA256 = 'fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45'
BOOT0_SOURCE = 'boot0'
CHAIN_TREE_DIRS = ('modules', 'brom-payload')
CHAIN_TREE_FILES = ('bootrom-step.sh',)
BOOT_CHAIN_OUTPUTS = (KAERU_OUTPUT, KOBORERU_OUTPUT, PRELOADER_OUTPUT,
                      *CHAIN_TREE_FILES, *CHAIN_TREE_DIRS,
                      'SHA256SUMS', 'provenance.json')
CHAIN_PAYLOAD_FILES = ('payload.bin', 'stage1.bin')


# --------------------------------------------------------------------------
# small helpers


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rel_to_ws(path: Path) -> str:
    """Workspace-relative path when possible, otherwise the absolute path."""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def record_last_build(marker: Path, build_dir: Path) -> None:
    """Write the build directory this run produced or reused for the workflow."""
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(rel_to_ws(build_dir) + '\n', encoding='utf-8')


def now_iso() -> str:
    return (datetime.datetime.now(datetime.UTC)
            .replace(microsecond=0).isoformat().replace('+00:00', 'Z'))


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Fail(f'cannot read JSON {rel_to_ws(path)}: {exc}') from exc


def write_json(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def workspace_path(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


# --------------------------------------------------------------------------
# build log


class BuildLog:
    def __init__(self, path: Path):
        self.path = path
        self.handle = open(path, 'a', encoding='utf-8')
        self.started = time.time()

    def write(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()
        self.handle.write(text)
        self.handle.flush()

    def line(self, kind: str, text: str) -> None:
        self.write(f'{kind} {text}\n')

    def phase(self, title: str) -> None:
        self.write(f'\n== {title}\n')

    def run(self, cmd, cwd=None, env=None, step_log: Path | None = None,
            check: bool = True) -> int:
        printable = ' '.join(str(part) for part in cmd)
        self.line('$', printable)
        handle = open(step_log, 'a', encoding='utf-8') if step_log else None
        try:
            proc = subprocess.Popen([str(part) for part in cmd],
                                    cwd=str(cwd) if cwd else None, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, errors='replace')
            for line in proc.stdout:
                self.write(line)
                if handle:
                    handle.write(line)
            rc = proc.wait()
        finally:
            if handle:
                handle.close()
        if check and rc != 0:
            raise Fail(f'command failed ({rc}): {printable}')
        return rc

    def close(self) -> None:
        self.handle.close()


# --------------------------------------------------------------------------
# private local inputs


def load_local(require_owner_inputs: bool = True,
               overrides: dict | None = None) -> dict:
    """Read private/local.json and resolve the local input paths it names.

    `overrides` maps a LOCAL_INPUT_KEYS name to an explicit path, winning over
    the file so a headless run need not write private/local.json.
    """
    overrides = {key: value for key, value in (overrides or {}).items() if value}
    path = ROOT / LOCAL_REL
    if not path.is_file() and not overrides:
        raise Fail(f'{LOCAL_REL} is missing; run `python3 tools/workspace.py keygen` '
                   f'and then `python3 tools/workspace.py doctor`')
    doc = read_json(path) if path.is_file() else {}
    missing = [key for key in LOCAL_INPUT_KEYS
               if key not in overrides and not str(doc.get(key) or '').strip()]
    if missing and require_owner_inputs:
        raise Fail(f'{LOCAL_REL} is missing {", ".join(missing)}; run '
                   f'`python3 tools/workspace.py keygen` to create the OTA key pair, '
                   f'then run `python3 tools/workspace.py doctor`')
    resolved = {'device_host': str(doc.get('device_host') or '').strip()}
    for key in LOCAL_INPUT_KEYS:
        value = overrides.get(key) or str(doc.get(key) or '').strip()
        if not value:
            continue
        resolved[key] = workspace_path(value)
    if require_owner_inputs:
        for key in LOCAL_INPUT_KEYS:
            if not resolved[key].is_file():
                raise Fail(f'{LOCAL_REL}: {key} is missing: {rel_to_ws(resolved[key])}; '
                           f'run `python3 tools/workspace.py doctor`')
    return resolved


def local_input_record(local: dict) -> dict:
    """Identity of the private input files: paths and digests, never their contents."""
    record = {}
    for key in LOCAL_INPUT_KEYS:
        path = local[key]
        record[key] = {'path': rel_to_ws(path), 'sha256': sha256_file(path)}
    return record


# --------------------------------------------------------------------------
# lock and repositories


class Source:
    def __init__(self, role: str, name: str, entry: dict):
        self.role = role
        self.name = name
        self.entry = entry
        self.path = workspace_path(entry['integration_path'])
        self.head = entry.get('head')
        self.dirty: list[str] = []
        self.clean = True

    def validate(self) -> None:
        if not self.path.is_dir():
            raise Fail(f'{self.name}: integration worktree missing: '
                       f'{self.entry["integration_path"]}; run '
                       f'`python3 tools/workspace.py init`')
        try:
            actual = git_out(self.path, 'rev-parse', 'HEAD')
        except Fail as exc:
            raise Fail(f'{self.name}: {self.entry["integration_path"]} is not a '
                       f'git worktree ({exc})') from exc
        if self.head and actual != self.head:
            raise Fail(f'{self.name}: worktree HEAD {actual[:10]} does not match '
                       f'the lock {str(self.head)[:10]}; rerun without --lock')
        self.head = actual
        status = git_out(self.path, 'status', '--porcelain', '--untracked-files=all')
        self.dirty = [line for line in status.splitlines() if line.strip()]
        self.clean = not self.dirty
        if not self.clean:
            raise Fail(f'{self.name}: worktree is dirty '
                       f'({self.entry["integration_path"]}): '
                       + ', '.join(self.dirty[:10]))

    def record(self) -> dict:
        return {
            'role': self.role,
            'integration_path': self.entry['integration_path'],
            'base_ref': self.entry.get('base_ref'),
            'base_sha': self.entry.get('base_sha'),
            'upstream_prs': self.entry.get('upstream_prs', []),
            'topics': self.entry.get('topics', []),
            'head': self.head,
            'dirty': self.dirty,
        }


def load_sources(lock: dict, manifest: dict, log: BuildLog) -> dict[str, Source]:
    """The build's repos, selected from the manifest by role and read from the lock."""
    repos = lock.get('repos')
    if not isinstance(repos, dict) or not repos:
        raise Fail('lock has no repos')
    sources: dict[str, Source] = {}
    for role in BUILD_ROLES:
        manifest_repo = repo_by_role(manifest, role)
        if manifest_repo is None:
            raise Fail(f'the manifest has no {role} repo')
        name = manifest_repo['name']
        entry = repos.get(name)
        if not isinstance(entry, dict) or 'integration_path' not in entry:
            raise Fail(f'lock entry {name} has no integration_path')
        sources[role] = Source(role, name, entry)
        sources[role].validate()
        log.line('PASS', f'{name} @ {sources[role].head[:10]} '
                          f'({sources[role].entry["integration_path"]}) clean')
    return sources


# --------------------------------------------------------------------------
# product build


# The order the old SOURCE_REPOS tuple hashed, so a schema-2 manifest yields
# the same source id as the schema-1 one for the same heads.
OTA_ROLES = ('libreecho', 'platform', 'linux', 'ui')


def ota_repo_names(manifest: dict) -> list[str]:
    """The manifest repos whose integration heads make up the OTA sources."""
    names = []
    for role in OTA_ROLES:
        repo = repo_by_role(manifest, role)
        if repo is None:
            raise Fail(f'the manifest has no {role} repo')
        if repo.get('in_ota') is True:
            names.append(repo['name'])
    if not names:
        raise Fail('the manifest has no in_ota repos')
    return names


def source_id(lock: dict, manifest: dict) -> str:
    """The identity of the source set: sha256 over the in-OTA build heads.

    The version is deliberately not part of it: two builds of the same sources
    share this id, so a successful one can be reused.
    """
    heads = lock['repos']
    material = []
    for name in ota_repo_names(manifest):
        try:
            material.append(heads[name]['head'] + '\n')
        except KeyError:
            raise Fail(f'lock has no head for {name}') from None
    return sha256_bytes(''.join(material).encode())[:16]


def release_tag(lock: dict, version: str, manifest: dict) -> str:
    """The product dev release tag this build publishes under.

    `.github/workflows/build-release.yml:258-265` derives the tag as
    radar-puffin-build-<sha7>-<source_id>-<build_id>: sha7 is the product
    commit, source_id is the sha256 over the product, Platform, Linux and UI
    commit shas, and build_id hashes the CI run.  The lab has no run id, so
    build_id hashes a lab-unique string; build.sh:512 and the TAG grammar in
    ota_v3_product.py:30 pin the shape.
    """
    product_repo = repo_by_role(manifest, 'libreecho')
    if product_repo is None:
        raise Fail('the manifest has no libreecho repo')
    product = lock['repos'][product_repo['name']]['head']
    # Python 3.11 (the interpreter in the build image) rejects a backslash
    # inside an f-string expression, so the version string is built first.
    version_material = f'lab:{version}\n'.encode()
    return (f'radar-puffin-build-{product[:7]}-'
            f'{source_id(lock, manifest)}-'
            f'{sha256_bytes(version_material)[:16]}')


def _pick(name: str, default: Path) -> str:
    value = os.environ.get(name)
    return value if value else str(default)


def product_env(local: dict, version: str, tag: str,
                sources: dict[str, Source], mbedtls_python: Path,
                ota_gate_python: Path | None) -> dict[str, str]:
    """The product build environment, mapped from work/inputs and local.json."""
    deps = public_deps_root()
    kernel_out = build_root() / 'kernel'
    env = dict(os.environ)
    env.update({
        'LIBREECHO_BUILD_ROOT': str(build_root()),
        'LIBREECHO_KERNEL_OUT': str(kernel_out),
        'LIBREECHO_PRIVATE_ROOT': str(ROOT / 'private'),
        'LIBREECHO_INPUTS_ROOT': str(deps),
        'LIBREECHO_PUBLIC_DEPS_ROOT': str(deps),
        'LIBREECHO_TOOLING_SRC': str(sources['platform'].path),
        'LIBREECHO_KERNEL_SRC': str(sources['linux'].path),
        'LIBREECHO_UI_SRC': str(sources['ui'].path),
        'LIBREECHO_PRODUCT_SRC': str(sources['libreecho'].path),
        'LIBREECHO_COMPONENT_CACHE_ROOT': str(build_root() / 'component-cache'),
        'LIBREECHO_REUSE_COMPONENT_CACHE': '1',
        'LIBREECHO_UPDATE_CHANNEL': 'dev',
        'LIBREECHO_OTA_SIGNING_MODE': 'local',
        'LIBREECHO_OTA_FORMAT': 'v3',
        'LIBREECHO_SSH_ENABLED': os.environ.get('LIBREECHO_SSH_ENABLED', '0'),
        # Source offers and the production userdata tree need maintainer-private
        # tooling; the public source tree has no copy of it.
        'LIBREECHO_SOURCE_OFFERS': '0',
        'LIBREECHO_OTA_RELEASE': version,
        'LIBREECHO_TARGET_RELEASE_TAG': tag,
        'LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256': sha256_file(local['ota_public_key']),
        'LIBREECHO_OTA_SIGNING_KEY': str(local['ota_signing_key']),
        'LIBREECHO_OTA_PUBLIC_KEY': str(local['ota_public_key']),

        'CROSS': str(armhf_root() / 'usr/bin/arm-linux-gnueabihf-'),
        'LIBREECHO_UI_CROSS': str(armhf_root() / 'usr/bin/arm-linux-gnueabihf-'),
        'LIBREECHO_AARCH64_CROSS': str(aarch64_root() / 'usr/bin/aarch64-linux-gnu-'),
        'LIBREECHO_CORE_RUNTIME_SYSROOT': str(armhf_root() / 'usr/arm-linux-gnueabihf'),
        'LIBREECHO_CORE_GCC_LIBDIR':
            str(armhf_root() / 'usr/lib/gcc-cross/arm-linux-gnueabihf/13'),
        'AUDIO_CC': str(musl_root() / 'usr/bin/armv7-alpine-linux-musleabihf-gcc'),
        'LIBREECHO_MUSL_CROSS_PREFIX':
            str(musl_root() / 'usr/bin/armv7-alpine-linux-musleabihf-'),
        'LIBREECHO_MUSL_SYSROOT': str(musl_root()),
        'LIBREECHO_OTA_MUSL_NATIVE_ROOT': str(musl_root()),
        'LIBREECHO_OTA_MUSL_SYSROOT': str(musl_root()),

        'LIBREECHO_BUSYBOX_SOURCE_ARCHIVE': str(deps / 'busybox-1.37.0.tar.bz2'),
        'LIBREECHO_MUSL_SOURCE_ARCHIVE': str(deps / 'musl-1.2.5.tar.gz'),
        'LIBREECHO_WPA_SUPPLICANT_SOURCE_ARCHIVE':
            str(deps / 'wpa_supplicant-2.10.tar.gz'),
        'LIBREECHO_LIBNL_SOURCE_ARCHIVE': str(deps / 'libnl-3.11.0.tar.gz'),
        'LIBREECHO_WIRELESS_TOOLS_SOURCE_ARCHIVE':
            str(deps / 'wireless-tools_30~pre9.orig.tar.gz'),
        'LIBREECHO_WIRELESS_REGDB_SOURCE_ARCHIVE':
            str(deps / 'wireless-regdb-2025.10.07.tar.xz'),
        'LIBREECHO_LIBSODIUM_SOURCE_ARCHIVE': str(deps / 'libsodium-1.0.18.tar.gz'),
        'LIBREECHO_ADBD_SOURCE': str(deps / 'aosp-system-core'),
        'LIBREECHO_ADBD_KERNEL_HEADERS':
            _pick('LIBREECHO_ADBD_KERNEL_HEADERS', inputs_root() / 'kernel-uapi/include'),
        'LIBREECHO_OPUS_ARCHIVES_DIR': str(deps),
        'LIBREECHO_MBEDTLS_SOURCE_ARCHIVE': str(deps / 'mbedtls-3.6.7.tar.bz2'),
        'LIBREECHO_MBEDTLS_BUILD_PYTHON': str(mbedtls_python),

        'LIBREECHO_TTS_NORTHERN_MALE_MODEL': str(deps / 'northern-male.derived.onnx'),
        'LIBREECHO_TTS_FEMALE_MODEL': str(deps / 'southern-female.derived.onnx'),
        'LIBREECHO_TTS_TOKENS': str(deps / 'tts-tokens.txt'),
        'LIBREECHO_STT_MODEL_ROOT': str(deps),
        'LIBREECHO_WAKE_TFLM_SOURCE': str(deps / 'tflite-micro-source'),
        'LIBREECHO_WAKE_TFLM_FLATBUFFERS_SOURCE': str(deps / 'flatbuffers-source'),
        'LIBREECHO_WAKE_TFLM_KISSFFT_SOURCE': str(deps / 'kissfft-source'),
        'LIBREECHO_WAKE_TFLM_PRINTF_SOURCE': str(deps / 'eyalroz-printf-source'),
        'LIBREECHO_WAKE_MWW_MODELS':
            str(deps / 'micro-wake-word-models-source/models/v2'),
        'LIBREECHO_ORT_BUILD': str(deps / 'neural/onnxruntime-build'),
        'LIBREECHO_ORT_PREFIX': str(deps / 'neural/onnxruntime-prefix'),
        'LIBREECHO_WAKE_FLATBUFFERS_PYTHON': str(deps / 'neural/flatbuffers-python'),
        'LIBREECHO_SHERPA_SOURCE': str(deps / 'sherpa-onnx-source'),
        'LIBREECHO_SHERPA_PREFIX': str(deps / 'neural/sherpa-onnx-prefix'),
        'LIBREECHO_ESPEAK_SOURCE': str(deps / 'espeak-ng-source'),
        'LIBREECHO_TTS_ESPEAK_DATA': str(deps / 'neural/espeak-ng-data'),
        'LIBREECHO_FLITE_SOURCE': str(deps / 'flite-source'),
        'LIBREECHO_FLITE_ROOT': str(deps / 'neural/flite-root'),
        'LIBREECHO_SPEEX_PREFIX': str(deps / 'neural/speexdsp-prefix'),

        'LIBREECHO_AIRPLAY_SYSROOT': str(deps / 'airplay-sysroot'),
        'LIBREECHO_AIRPLAY_CXX': str(armhf_root() / 'usr/bin/arm-linux-gnueabihf-g++'),
        'LIBREECHO_AIRPLAY_ALSA_DATA': str(deps / 'airplay-sysroot/usr/share/alsa'),
        'LIBREECHO_AIRPLAY_ALSA_DATA_COPYRIGHT':
            str(deps / 'airplay-sysroot/usr/share/doc/libasound2-data/copyright'),
        'LIBREECHO_AIRPLAY_ALSA_UCM_COPYRIGHT':
            str(deps / 'airplay-sysroot/usr/share/doc/alsa-ucm-conf/copyright'),
    })
    # The staged crosses and host tools link against host libraries the build
    # machine does not ship (the -armhf/-arm64 libbfd and libopcodes, libfdt);
    # the hosted build step exports the same directories. Prepend them so a
    # caller's entries still resolve underneath.
    loader_parts = [
        str(armhf_root() / 'usr/lib/x86_64-linux-gnu'),
        str(aarch64_root() / 'usr/lib/x86_64-linux-gnu'),
        str(deps / 'host-tools/lib'),
    ]
    inherited_loader = os.environ.get('LD_LIBRARY_PATH')
    if inherited_loader:
        loader_parts.append(inherited_loader)
    env['LD_LIBRARY_PATH'] = os.pathsep.join(loader_parts)
    if ota_gate_python is not None:
        existing_pythonpath = os.environ.get('PYTHONPATH')
        parts = [str(ota_gate_python)]
        if existing_pythonpath:
            parts.append(existing_pythonpath)
        env['PYTHONPATH'] = ':'.join(parts)
    return env


def product_args(config: dict) -> list[str]:
    values = config.get('values', {})
    return ['--target', values.get('target', 'lidar'),
            '--profile', values.get('profile', 'ota'),
            '--no-publish']


def run_dir_from_log(log_path: Path) -> Path:
    """The immutable product run build.sh reported at the end of its output."""
    try:
        text = log_path.read_text(encoding='utf-8', errors='replace')
    except OSError as exc:
        raise Fail(f'cannot read {rel_to_ws(log_path)}: {exc}') from exc
    runs = re.findall(r'^run=(.+)$', text, re.M)
    if not runs:
        raise Fail(f'{rel_to_ws(log_path)} has no `run=` line; the product build '
                   'did not finish')
    run = Path(runs[-1].strip())
    expected = (build_root() / 'out/runs').resolve()
    try:
        run.resolve().relative_to(expected)
    except ValueError as exc:
        raise Fail(f'product run {run} is outside {rel_to_ws(expected)}') from exc
    if not run.is_dir():
        raise Fail(f'product run directory is missing: {run}')
    return run


def collect_run(run_dir: Path, build_dir: Path) -> Path:
    """Move the immutable product run into the versioned build directory."""
    destination = build_dir / 'run'
    if destination.exists():
        shutil.rmtree(destination)
    # A move keeps work/product-build/out/runs from holding a second copy of
    # every successful run; shutil falls back to copy+delete across mounts.
    shutil.move(str(run_dir), str(destination))
    return destination


def write_build_identity(build_dir: Path, provenance: dict) -> dict:
    files = [path for path in sorted(build_dir.rglob('*'))
             if path.is_file() and path.name not in ('SHA256SUMS', 'provenance.json')]
    sums_path = build_dir / 'SHA256SUMS'
    sums_path.write_text(''.join(
        f'{sha256_file(path)}  {path.relative_to(build_dir).as_posix()}\n'
        for path in files), encoding='utf-8')
    outputs = {path.relative_to(build_dir).as_posix(): sha256_file(path)
               for path in files}
    provenance['outputs'] = outputs
    write_json(build_dir / 'provenance.json', provenance)
    return outputs


# --------------------------------------------------------------------------
# build command


def next_version(builds_dir: Path) -> str:
    """Highest successful build under work/builds, plus one patch.

    Only promoted builds (`vX.Y.Z`) count: a successful attempt is renamed to
    one, while a failed attempt keeps its `<stamp>-vX.Y.Z-<source id>` name and
    does not advance the sequence, so the retry reuses its version.
    """
    found: list[tuple[int, int, int]] = []
    if builds_dir.is_dir():
        for entry in builds_dir.iterdir():
            match = PROMOTED_RE.fullmatch(entry.name)
            if match and entry.is_dir():
                found.append((int(match.group(1)), int(match.group(2)),
                              int(match.group(3))))
    if not found:
        raise Fail('no existing build version found under work/builds; '
                   'pass --version X.Y.Z')
    major, minor, patch = max(found)
    return f'{major}.{minor}.{patch + 1}'


ATTEMPT_RE = re.compile(r'^\d{8}-\d{6}-v\d+\.\d+\.\d+-[0-9a-f]{16}$')


def attempt_succeeded(attempt: Path) -> bool:
    """Whether an attempt or promoted build recorded every output intact."""
    provenance = attempt / 'provenance.json'
    if not provenance.is_file() or not (attempt / 'SHA256SUMS').is_file():
        return False
    try:
        doc = read_json(provenance)
    except Fail:
        return False
    outputs = doc.get('outputs') or {}
    if not outputs:
        return False
    for rel, digest in outputs.items():
        path = attempt / rel
        if not path.is_file() or sha256_file(path) != digest:
            return False
    return True


def source_attempt(builds_dir: Path, sid: str) -> Path | None:
    """A successful build or attempt of exactly these sources, newest first."""
    if not builds_dir.is_dir():
        return None
    candidates = [entry for entry in builds_dir.iterdir()
                  if entry.is_dir() and not entry.name.startswith('.')]
    for entry in sorted(candidates, key=lambda path: path.name, reverse=True):
        try:
            if read_json(entry / 'provenance.json').get('source_id') != sid:
                continue
        except Fail:
            continue
        if attempt_succeeded(entry):
            return entry
    return None


STAGING_RE = re.compile(r'^\.staging-(\d+)$')
SUPERSEDED_RE = re.compile(r'\.superseded-')
PRUNE_IGNORED = ('.build.lock', '.last-build')


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def du_size(path: Path) -> int:
    """Bytes on disk below `path`, like `du`, without following symlinks."""
    if path.is_symlink():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return total


def last_build_target(builds_dir: Path) -> Path | None:
    """The build `.last-build` names, or None when there is no marker."""
    try:
        value = (builds_dir / '.last-build').read_text(encoding='utf-8').strip()
    except OSError:
        return None
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def promoted_builds(builds_dir: Path) -> list[Path]:
    """The `vX.Y.Z` builds, oldest version first."""
    found: list[tuple[tuple[int, int, int], Path]] = []
    if not builds_dir.is_dir():
        return []
    for entry in builds_dir.iterdir():
        match = PROMOTED_RE.fullmatch(entry.name)
        if match and entry.is_dir() and not entry.is_symlink():
            version = (int(match.group(1)), int(match.group(2)),
                       int(match.group(3)))
            found.append((version, entry))
    found.sort(key=lambda item: (item[0], item[1].name))
    return [entry for _, entry in found]


def kept_builds(builds_dir: Path, current: Path | None = None,
                keep: int = ATTEMPT_KEEP) -> list[Path]:
    """The promoted builds and attempts that pruning leaves in place."""
    promoted = promoted_builds(builds_dir)
    protected = set(promoted[-PROMOTED_KEEP:])
    last = last_build_target(builds_dir)
    if last is not None:
        protected.add(last)
    if current is not None:
        protected.add(current)
    kept = [entry for entry in promoted if entry in protected]
    if not builds_dir.is_dir():
        return kept
    attempts = sorted((entry for entry in builds_dir.iterdir()
                       if entry.is_dir() and not entry.is_symlink()
                       and ATTEMPT_RE.fullmatch(entry.name)),
                      key=lambda path: path.name)
    protected_attempts = set(attempts[-keep:]) if keep else set()
    if current is not None:
        protected_attempts.add(current)
    kept.extend(entry for entry in attempts if entry in protected_attempts)
    return kept


def prune_plan(builds_dir: Path, current: Path | None = None,
               keep: int = ATTEMPT_KEEP) -> list[Path]:
    """The build-tree entries pruning deletes, by name.

    A staging directory belongs to a live build while its pid runs, so it is
    kept; a dead pid's half-written tree, a superseded tree, a promoted build
    beyond the newest `PROMOTED_KEEP`, and an attempt beyond the newest `keep`
    are deleted. `.last-build`'s target and `current` always survive.
    """
    kept = set(kept_builds(builds_dir, current, keep))
    if not builds_dir.is_dir():
        return []
    doomed = []
    for entry in builds_dir.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        if entry.name in PRUNE_IGNORED or entry == current:
            continue
        if PROMOTED_RE.fullmatch(entry.name) or ATTEMPT_RE.fullmatch(entry.name):
            if entry not in kept:
                doomed.append(entry)
            continue
        if SUPERSEDED_RE.search(entry.name):
            doomed.append(entry)
            continue
        match = STAGING_RE.fullmatch(entry.name)
        if match and not pid_alive(int(match.group(1))):
            doomed.append(entry)
    return sorted(doomed, key=lambda path: path.name)


def product_runs_plan(keep: int = ATTEMPT_KEEP) -> list[Path]:
    """Failed product runs to delete, oldest first; the newest `keep` stay."""
    runs_dir = build_root() / 'out/runs'
    if not runs_dir.is_dir():
        return []
    runs = []
    for entry in runs_dir.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        try:
            stamp = entry.stat().st_mtime_ns
        except OSError:
            continue
        runs.append((stamp, entry.name, entry))
    runs.sort(key=lambda item: (item[0], item[1]))
    entries = [entry for _, _, entry in runs]
    return entries[:-keep] if keep else entries


def prune_plan_paths(builds_dir: Path, current: Path | None = None,
                     keep: int = ATTEMPT_KEEP) -> list[Path]:
    """Every build-tree and product-run path pruning deletes."""
    return [*prune_plan(builds_dir, current, keep),
            *product_runs_plan(keep)]


def remove_paths(paths: list[Path]) -> list[tuple[Path, int]]:
    """Delete `paths` and return each with the bytes it held."""
    removed = []
    for path in paths:
        size = du_size(path)
        shutil.rmtree(path, ignore_errors=True)
        removed.append((path, size))
    return removed


def hardlink_duplicates(builds_dir: Path, current: Path | None = None,
                        apply: bool = True,
                        keep: int = ATTEMPT_KEEP) -> tuple[int, int]:
    """Replace duplicate files across the kept builds with hardlinks.

    Files are grouped by the sha256 each build recorded; a pair whose bytes
    differ from that claim is left alone. Returns (bytes saved, links made).
    """
    groups: dict[str, list[Path]] = {}
    for build in kept_builds(builds_dir, current, keep):
        try:
            outputs = read_json(build / 'provenance.json').get('outputs') or {}
        except Fail:
            continue
        for rel, digest in outputs.items():
            path = build / rel
            if path.is_symlink() or not path.is_file():
                continue
            groups.setdefault(str(digest), []).append(path)
    saved = 0
    linked = 0
    for paths in groups.values():
        if len(paths) < 2:
            continue
        canonical = paths[0]
        try:
            canonical_stat = canonical.stat()
        except OSError:
            continue
        for path in paths[1:]:
            try:
                info = path.stat()
            except OSError:
                continue
            if (info.st_dev, info.st_ino) == (canonical_stat.st_dev,
                                              canonical_stat.st_ino):
                continue
            if info.st_size != canonical_stat.st_size:
                continue
            if not filecmp.cmp(canonical, path, shallow=False):
                continue
            if apply:
                # Link beside the target so os.replace is atomic and stays on
                # one filesystem; a cross-mount link simply is not made.
                temporary = path.with_name(f'.link-{os.getpid()}-{path.name}')
                try:
                    os.link(canonical, temporary)
                    os.replace(temporary, path)
                except OSError:
                    try:
                        temporary.unlink()
                    except OSError:
                        pass
                    continue
            saved += info.st_size
            linked += 1
    return saved, linked


def prune_workspace_inputs(apply: bool) -> list[tuple[Path, int]]:
    """Prune the inputs no build reads; a failure warns instead of failing."""
    try:
        return workspace.prune_inputs(ROOT, apply)
    except (OSError, workspace.Fail) as exc:
        print(f'WARN input prune: {exc}')
        return []


def auto_prune(builds_dir: Path, current: Path | None = None) -> None:
    """Prune builds, product runs and inputs, then link the kept duplicates."""
    removed = remove_paths(prune_plan_paths(builds_dir, current))
    freed = sum(size for _, size in removed)
    print(f'INFO pruned {len(removed)} old build(s)/run(s), {freed} bytes')
    saved, linked = hardlink_duplicates(builds_dir, current, apply=True)
    print(f'INFO hardlinked {linked} duplicate file(s), {saved} bytes saved')
    prune_workspace_inputs(True)


def new_attempt(builds_dir: Path, version: str, sid: str) -> Path:
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime())
    return builds_dir / f'{stamp}-v{version}-{sid}'


def container_runtime() -> tuple[str, str] | None:
    """The installed container runtime: (name, executable) or None."""
    for name in ('podman', 'docker'):
        path = shutil.which(name)
        if path is not None:
            return name, path
    return None


def container_image() -> str:
    """The image `build` runs in.

    `LIBREECHO_BUILD_IMAGE` overrides; otherwise work/../tools/lab-build.json's
    build_image pins `name@digest`, falling back to the local build tag when
    the digest is null.
    """
    override = os.environ.get('LIBREECHO_BUILD_IMAGE')
    if override:
        return override
    try:
        config = read_json(ROOT / CONFIG_REL)
    except Fail:
        return LOCAL_IMAGE
    image = config.get('build_image') or {}
    digest = str(image.get('digest') or '').strip()
    name = image.get('name') or DEFAULT_IMAGE_NAME
    return f'{name}@{digest}' if digest else LOCAL_IMAGE


def container_enabled(args) -> bool:
    """Whether `build` should re-exec inside the container image."""
    if os.environ.get('LIBREECHO_CONTAINER') == '1':
        return False
    return not args.no_container


def container_git_identity() -> dict[str, str]:
    """The git identity for generated integration merges in the container.

    `tools/integrate.py` commits merges of existing topic commits, and those
    are generated, never pushed, so they carry a neutral build identity rather
    than the user's own. The image's HOME has no git config either way.
    """
    name = 'LibreEcho build'
    email = 'build@libreecho.invalid'
    return {'GIT_AUTHOR_NAME': name, 'GIT_AUTHOR_EMAIL': email,
            'GIT_COMMITTER_NAME': name, 'GIT_COMMITTER_EMAIL': email}


def container_argv(runtime: tuple[str, str], root: Path, image: str,
                   uid: int, gid: int, script_args: list[str],
                   git_identity: dict[str, str] | None = None,
                   image_id: str | None = None) -> list[str]:
    """The runtime argv that runs this tool inside the image at `root`."""
    name, path = runtime
    argv = [path, 'run', '--rm']
    if name == 'podman':
        # keep-id maps the host uid to the builder uid so the workspace stays
        # writable without running as root.
        argv += ['--userns=keep-id']
        home = '/home/builder'
    else:
        argv += ['--user', f'{uid}:{gid}']
        home = '/tmp'
    argv += ['--network=host',
             '-e', 'LIBREECHO_CONTAINER=1',
             '-e', f'HOME={home}',
             # The integration rebuild fetches the fork remotes. They are
             # ssh URLs and the image holds no key, so rewrite them to the
             # anonymous https form instead of mounting credentials.
             '-e', 'GIT_CONFIG_COUNT=1',
             '-e', 'GIT_CONFIG_KEY_0=url.https://github.com/.insteadOf',
             '-e', 'GIT_CONFIG_VALUE_0=git@github.com:',
             '-e', 'GIT_TERMINAL_PROMPT=0']
    for key, value in sorted((git_identity or {}).items()):
        argv += ['-e', f'{key}={value}']
    if image_id:
        # The inner build cannot resolve an image name; record the host's id.
        argv += ['-e', f'LIBREECHO_BUILD_IMAGE_ID={image_id}']
    # The product build reads these from its environment, so forward them by
    # name instead of baking their values into the command.
    for key in sorted(os.environ):
        if key.startswith('LIBREECHO_') and key != 'LIBREECHO_CONTAINER':
            argv += ['-e', key]
    argv += ['-v', f'{root}:{root}:Z',
             '-w', str(root),
             image, 'python3', str(root / 'tools/lab_build.py'),
             *script_args]
    return argv


def build_script_args(args) -> list[str]:
    """Reconstruct the `build` invocation from parsed args, in a stable order."""
    argv = ['build']
    if args.version:
        argv += ['--version', args.version]
    if args.no_integrate:
        argv += ['--no-integrate']
    if args.lock:
        argv += ['--lock', args.lock]
    if getattr(args, 'rebuild', False):
        argv += ['--rebuild']
    for flag, name in (('--ota-signing-key', 'ota_signing_key'),
                       ('--ota-public-key', 'ota_public_key')):
        value = getattr(args, name, None)
        if value:
            argv += [flag, value]
    return argv


def run_in_container(script_args: list[str]) -> int:
    """Re-exec this tool with `script_args` inside the build image; return its exit code."""
    image = container_image()
    runtime = container_runtime()
    if runtime is None:
        raise Fail('neither podman nor docker is installed; pass --no-container '
                   'to build with the host toolchain')
    name, path = runtime
    inspect = subprocess.run([path, 'image', 'inspect', '--format', '{{.Id}}', image],
                             capture_output=True, text=True)
    if inspect.returncode != 0:
        raise Fail(
            f'container image {image} is missing; pull the pinned digest '
            f'(`python3 tools/workspace.py init`) or build it from the '
            f'LibreEcho fork\'s build/container/Containerfile and tag it '
            f'{LOCAL_IMAGE}:\n'
            f'  {name} build --network=host -f build/container/Containerfile '
            f'-t {LOCAL_IMAGE} .\n'
            'or pass --no-container to build with the host toolchain')
    image_id = inspect.stdout.strip() or None
    argv = container_argv(runtime, ROOT, image, os.getuid(), os.getgid(),
                          script_args,
                          container_git_identity(), image_id=image_id)
    print(' '.join(shlex.quote(item) for item in argv))
    return subprocess.run(argv).returncode


def check_cross_tools() -> None:
    """Fail early when the cross binutils cannot load their host libraries.

    The musl toolchain binaries link against the host's libfl and libzstd, so
    an image without them fails inside make with an obscure "cannot open
    shared object file". Running one tool up front names the missing pieces.
    """
    tool = musl_root() / 'usr/bin/armv7-alpine-linux-musleabihf-ar'
    if not tool.is_file():
        return
    proc = subprocess.run([str(tool), '--version'], capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise Fail(
            f'{rel_to_ws(tool)} cannot run: {detail[0] if detail else "failed"}\n'
            'the host lacks a library the cross binutils link against; on '
            'ubuntu 24.04 they are packaged as libfl2 and libzstd1')


def ensure_mbedtls_venv() -> Path:
    """Return a venv for the pinned mbedTLS wheel closure.

    workspace.py stages one under work/inputs, but a venv belongs to the
    interpreter that created it, and that interpreter exists only on the host
    (or only in the image). Keep the build's own venv under work/product-build
    and restage it whenever it does not run here.
    """
    workspace.stage_mbedtls_venv(mbedtls_venv(), public_deps_root() / 'python-wheels')
    return mbedtls_venv() / 'bin/python'


def ensure_ota_gate_python() -> Path | None:
    """Stage the reviewed PyNaCl closure the product's OTA steps import.

    plan-target-manifest.py imports ota_v2_product.py, which imports nacl at
    module level, so the OTA pipeline cannot plan a manifest without it. The
    hosted job pip-installs build/inputs/reviewed/python-wheels onto its 3.11
    runner; the build image ships a bare 3.11. Install the same closure from
    the staged wheelhouse and hand it to the build through PYTHONPATH, so no
    wheel is baked into the image. Returns None when this interpreter imports
    nacl already and needs no help.
    """
    if subprocess.run([sys.executable, '-c', 'import nacl'],
                      capture_output=True).returncode == 0:
        return None
    wheelhouse = public_deps_root() / 'python-wheels'
    requirements = wheelhouse / 'requirements.txt'
    if not requirements.is_file():
        raise Fail(f'missing product gate requirements: {rel_to_ws(requirements)}')
    if ota_gate_python().exists():
        shutil.rmtree(ota_gate_python())
    ota_gate_python().mkdir(parents=True)
    proc = subprocess.run(
        [sys.executable, '-m', 'pip', 'install',
         '--disable-pip-version-check', '--no-index',
         '--find-links', str(wheelhouse), '--require-hashes',
         '--requirement', str(requirements), '--target', str(ota_gate_python())],
        capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise Fail('cannot stage the product gate wheel closure: '
                   f'{detail[-1] if detail else "pip failed"}')
    return ota_gate_python()


def open_build_lock(wait: bool = False):
    """Claim the workspace for this build with an flock.

    Two builds share work/integration and work/product-build, so a second one
    corrupts the first: files change under a running compiler and it fails in
    ways that vanish on a rerun. flock ties the lock to the open file, so a
    killed build can never leave a stale lock behind. `wait` blocks until the
    running build releases it; the default fails at once.
    """
    build_lock().parent.mkdir(parents=True, exist_ok=True)
    handle = open(build_lock(), 'a+', encoding='utf-8')
    if wait:
        handle.seek(0)
        pid = handle.read().strip()
        if pid:
            print(f'INFO waiting for the build lock held by pid {pid}')
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    else:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            pid = handle.read().strip() or '?'
            handle.close()
            raise Fail(f'another lab build is running (pid {pid}); '
                       'wait for it to finish or stop it') from None
    handle.seek(0)
    handle.truncate()
    handle.write(f'{os.getpid()}\n')
    handle.flush()
    return handle


def close_build_lock(handle) -> None:
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def cmd_build(args) -> int:
    if os.environ.get('LIBREECHO_CONTAINER') == '1':
        # The host process that started this container holds the build lock.
        return run_build(args)
    lock = open_build_lock()
    try:
        if container_enabled(args):
            return run_in_container(build_script_args(args))
        return run_build(args)
    finally:
        close_build_lock(lock)


def run_build(args) -> int:
    config = read_json(ROOT / CONFIG_REL)
    if config.get('schema_version') != 1:
        raise Fail(f'{CONFIG_REL}: unsupported schema_version '
                   f'{config.get("schema_version")}')
    manifest = load_manifest(ROOT)
    builds_dir = workspace_path(config['builds_dir'])
    builds_dir.mkdir(parents=True, exist_ok=True)
    version = args.version or next_version(builds_dir)
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise Fail(f'version {version!r} is not MAJOR.MINOR.PATCH')
    out_dir = builds_dir / f'v{version}'
    staging = builds_dir / f'.staging-{os.getpid()}'
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    log = BuildLog(staging / 'build.log')
    attempt = None
    try:
        log.phase(f'lab build v{version}')
        local = load_local(overrides={
            'ota_signing_key': args.ota_signing_key,
            'ota_public_key': args.ota_public_key,
        })

        if args.lock:
            lock_path = workspace_path(args.lock)
        else:
            lock_path = ROOT / LOCK_REL
        if not args.no_integrate:
            integrate = ROOT / INTEGRATE_REL
            if not integrate.is_file():
                raise Fail(f'{INTEGRATE_REL} is missing; use --no-integrate with --lock')
            log.phase('integration rebuild')
            log.run([sys.executable, integrate, 'rebuild', '--only-in-ota',
                     '--allow-during-build'], cwd=ROOT)
            log.run([sys.executable, integrate, 'check-lock'], cwd=ROOT)

        log.phase('lock')
        lock = (read_json(lock_path) if args.lock
                else read_lock(ROOT, f'{LOCK_REL} is missing; run '
                              '`python3 tools/workspace.py init`'))
        if lock.get('schema_version') != 1:
            raise Fail(f'{rel_to_ws(lock_path)}: unsupported schema_version')
        log.line('INFO', f'lock {rel_to_ws(lock_path)} generated '
                         f'{lock.get("generated")}')
        sid = source_id(lock, manifest)
        if not args.rebuild:
            reuse = source_attempt(builds_dir, sid)
            if reuse is not None:
                log.line('PASS', f'reusing {rel_to_ws(reuse)}: same source id '
                                 f'{sid}, every recorded output intact')
                print(f'reused {rel_to_ws(reuse)} (pass --rebuild to build again)')
                record_last_build(ROOT / LAST_BUILD_REL, reuse)
                log.close()
                shutil.rmtree(staging, ignore_errors=True)
                return 0
        if out_dir.exists() and any(out_dir.iterdir()):
            raise Fail(f'{rel_to_ws(out_dir)} already exists and is not empty')
        attempt = new_attempt(builds_dir, version, sid)
        staging.rename(attempt)
        log.line('INFO', f'attempt {rel_to_ws(attempt)}')
        image_ref = container_image()
        image_id = os.environ.get('LIBREECHO_BUILD_IMAGE_ID')
        log.line('INFO', f'image {image_ref} {image_id or "(host toolchain)"}')
        sources = load_sources(lock, manifest, log)

        tag = release_tag(lock, version, manifest)
        log.phase('mbedtls build venv')
        mbedtls_python = ensure_mbedtls_venv()
        log.phase('product gate python')
        ota_gate_python = ensure_ota_gate_python()
        env = product_env(local, version, tag, sources, mbedtls_python,
                          ota_gate_python)
        log.phase('qemu-arm-static')
        try:
            qemu_bin = workspace.stage_qemu_arm(ROOT)
        except workspace.Fail as exc:
            raise Fail(str(exc)) from exc
        env['PATH'] = os.pathsep.join([str(qemu_bin), env.get('PATH', '')])
        product_dir = sources['libreecho'].path
        build_sh = product_dir / 'build/build.sh'
        if not build_sh.is_file():
            raise Fail(f'product build script missing: {rel_to_ws(build_sh)}')

        log.phase(f'product build v{version} ({tag})')
        check_cross_tools()
        step_log = attempt / 'build.sh.log'
        log.run([str(build_sh), *product_args(config)], cwd=product_dir,
                env=env, step_log=step_log)
        run = run_dir_from_log(step_log)
        log.line('PASS', f'product run {rel_to_ws(run)}')

        collect_run(run, attempt)
        bundle = next(iter(sorted((attempt / 'run').glob('libreecho-*.ota.tar'))),
                      None)
        if bundle is None:
            raise Fail(f'product run {rel_to_ws(run)} has no signed OTA bundle')
        plan = read_json(attempt / 'run/feature-plan.json')
        log.phase('installable release')
        target = config.get('values', {}).get('target', 'lidar')
        try:
            release_assets = lab_release.assemble(
                product_dir, attempt / 'run', attempt / 'release',
                target=target,
                sources={'product': sources['libreecho'].head,
                         'platform': sources['platform'].head,
                         'linux': sources['linux'].head,
                         'ui': sources['ui'].head},
                expected_key_sha256=sha256_file(local['ota_public_key']),
                ota_gate_python=ota_gate_python)
        except lab_release.Fail as exc:
            raise Fail(str(exc)) from exc
        log.line('PASS', f"install release {release_assets['dir']} "
                         f"{release_assets['prefix']} "
                         f"({release_assets['asset_count']} assets)")
        manifest_path = attempt / 'run/manifest.json'
        provenance = {
            'schema_version': 1,
            'generated': now_iso(),
            'version': version,
            'release': tag,
            'source_id': sid,
            'build_dir': rel_to_ws(out_dir),
            'attempt': attempt.name,
            'image': {'ref': image_ref, 'id': image_id},
            'tool': {'path': rel_to_ws(Path(__file__)),
                     'sha256': sha256_file(Path(__file__))},
            'config': {'path': CONFIG_REL,
                       'sha256': sha256_file(ROOT / CONFIG_REL)},
            'manifest': {'path': MANIFEST_REL,
                         'sha256': sha256_file(ROOT / MANIFEST_REL)
                         if (ROOT / MANIFEST_REL).is_file() else None},
            'lock': {'path': rel_to_ws(lock_path),
                     'sha256': sha256_file(lock_path),
                     'generated': lock.get('generated'),
                     'heads': {name: entry.get('head')
                               for name, entry in lock['repos'].items()},
                     'upstream_prs': {name: entry.get('upstream_prs', [])
                                      for name, entry in lock['repos'].items()
                                      if entry.get('upstream_prs')}},
            # Recorded provenance keys this by role; the name lives in each
            # record, and changing the keys would break existing evidence.
            'sources': {source.role: source.record()
                        for source in sources.values()},
            'local': local_input_record(local),
            'product': {
                'build_root': rel_to_ws(build_root()),
                'run': 'run',
                'manifest': 'run/manifest.json',
                'manifest_sha256': sha256_file(manifest_path)
                if manifest_path.is_file() else None,
                'transaction_id': plan.get('transaction_id'),
                'release': plan.get('release'),
            },
            'ota': {
                'transaction_id': plan.get('transaction_id'),
                'release': tag,
                'run_dir': 'run',
                'bundle': bundle.relative_to(attempt).as_posix(),
                'bundle_sha256': sha256_file(bundle),
            },
            'release_assets': {**release_assets,
                               'dir': release_assets['dir']},
            'log_files': [path.relative_to(attempt).as_posix()
                          for path in sorted(attempt.rglob('*.log'))],
        }
        log.phase('result')
        log.line('INFO', f'attempt {rel_to_ws(attempt)}')
        log.line('INFO', f'ota {plan.get("transaction_id")} '
                         f'bundle {sha256_file(bundle)[:16]}')
        log.line('INFO', f'build {rel_to_ws(out_dir)}')
        outputs = write_build_identity(attempt, provenance)
        attempt.rename(out_dir)
        record_last_build(ROOT / LAST_BUILD_REL, out_dir)
        auto_prune(builds_dir, current=out_dir)
        print(f'{len(outputs)} files recorded in SHA256SUMS and provenance.json')
        return 0
    finally:
        log.close()


def cmd_prune(args) -> int:
    """List, or with --apply delete, the redundant builds, runs and inputs.

    Waits for a running build instead of failing: deleting a build it deploys
    from or an input it compiles with would corrupt it.
    """
    config = read_json(ROOT / CONFIG_REL)
    builds_dir = workspace_path(config['builds_dir'])
    builds_dir.mkdir(parents=True, exist_ok=True)
    handle = open_build_lock(wait=True)
    try:
        verb = 'removed' if args.apply else 'would remove'
        freed = 0
        for path in prune_plan_paths(builds_dir):
            size = du_size(path)
            print(f'INFO {verb} {rel_to_ws(path)} ({size} bytes)')
            if args.apply:
                shutil.rmtree(path, ignore_errors=True)
            freed += size
        for _path, size in prune_workspace_inputs(args.apply):
            freed += size
        saved, linked = hardlink_duplicates(builds_dir, apply=args.apply)
        print(f'INFO {"hardlinked" if args.apply else "would hardlink"} '
              f'{linked} duplicate file(s), {saved} bytes saved')
        freed += saved
        print(f'INFO total {freed} bytes '
              f'{"freed" if args.apply else "would be freed"}')
        return 0
    finally:
        close_build_lock(handle)


def stage_arm_toolchains(triplets) -> None:
    """Fetch and unpack the pinned Arm GNU toolchains on the host, before the container runs."""
    for triplet in triplets:
        try:
            workspace.stage_pinned_toolchain(ARM_TOOLCHAINS[triplet],
                                             arm_toolchain_root())
        except workspace.Fail as exc:
            raise Fail(str(exc)) from exc


def pinned_toolchain_env(triplets, venv: Path | None = None) -> dict[str, str]:
    """The environment with the pinned toolchains, and `venv` if given, first on PATH."""
    paths = [str(venv / 'bin')] if venv else []
    paths += [str(workspace.pinned_toolchain_prefix(ARM_TOOLCHAINS[triplet],
                                                    arm_toolchain_root()) / 'bin')
              for triplet in triplets]
    env = dict(os.environ)
    env['PATH'] = os.pathsep.join([*paths, env.get('PATH', '')])
    return env


def integration_source(lock: dict, manifest: dict, role: str) -> Source:
    manifest_repo = repo_by_role(manifest, role)
    if manifest_repo is None:
        raise Fail(f'{MANIFEST_REL} has no {role} repo')
    name = manifest_repo['name']
    entry = (lock.get('repos') or {}).get(name)
    if not isinstance(entry, dict) or 'integration_path' not in entry:
        raise Fail(f'{LOCK_REL} has no {name} repo; run `python3 tools/integrate.py rebuild`')
    return Source(role, name, entry)


def brom_payload_path(amonet: Path) -> Path:
    return amonet / 'brom-payload/build' / BROM_SOC / 'payload.bin'


def make_brom_payload(amonet: Path, env: dict[str, str] | None) -> None:
    argv = ['make', '-C', str(amonet / 'brom-payload'), f'SOC={BROM_SOC}']
    print('$ ' + ' '.join(argv))
    if subprocess.run(argv, env=env).returncode != 0:
        raise Fail(f'BROM payload build failed: {" ".join(argv)}')


def cmd_brom_payload(args) -> int:
    """Build the payload Amonet's modules/lidar_brom.py loads by default."""
    lock = read_lock(ROOT, f'{LOCK_REL} is missing; run '
                     '`python3 tools/workspace.py init`')
    source = integration_source(lock, load_manifest(ROOT), AMONET_REPO)
    if os.environ.get('LIBREECHO_CONTAINER') == '1':
        make_brom_payload(source.path, pinned_toolchain_env(['arm-none-eabi']))
        return 0
    source.validate()
    # integrate.py checks out no submodules, and the payload links idmetool's library.
    git(source.path, 'submodule', 'update', '--init', 'idmetool')
    if container_enabled(args):
        stage_arm_toolchains(['arm-none-eabi'])
        rc = run_in_container(['brom-payload'])
        if rc != 0:
            raise Fail(f'BROM payload build failed in the container (exit {rc})')
    else:
        make_brom_payload(source.path, None)
    payload = brom_payload_path(source.path)
    if not payload.is_file():
        raise Fail(f'{rel_to_ws(payload)} was not produced')
    print(f'PASS BROM payload {rel_to_ws(payload)} sha256 {sha256_file(payload)}')
    prune_workspace_inputs(True)
    return 0


def check_boot_chain_out(out: Path) -> Path:
    """Refuse an output directory a commit could pick up, or one holding other files.

    The images embed Amazon LK and TEE bytes, so inside a git checkout only that
    checkout's private/ is allowed.
    """
    out = out.expanduser().resolve()
    probe = out
    while not probe.is_dir():
        probe = probe.parent
    proc = subprocess.run(['git', '-C', str(probe), 'rev-parse', '--show-toplevel'],
                          capture_output=True, text=True)
    if proc.returncode == 0:
        private = Path(proc.stdout.strip()).resolve() / 'private'
        if out != private and private not in out.parents:
            raise Fail(f'{out} is inside the git checkout {private.parent}; the images embed '
                       f'Amazon LK and TEE bytes, so pass a directory under {private}/ '
                       'or outside any checkout')
    if out.exists():
        if not out.is_dir():
            raise Fail(f'{out} is not a directory')
        other = sorted(path.name for path in out.iterdir()
                       if path.name not in BOOT_CHAIN_OUTPUTS)
        if other:
            raise Fail(f'{out} holds other files ({", ".join(other[:5])}); '
                       'pass a new or empty directory')
    return out


def read_donor_table(path: Path) -> dict[str, set[str]]:
    """The reviewed stock lk_a/tee1 digests from a product donor table."""
    path = Path(path)
    if not path.is_file():
        raise Fail(f'{rel_to_ws(path)} is missing; the product checkout has no donor table')
    value = read_json(path)
    if value.get('schema') != 'libreecho-lidar-donors-v1':
        raise Fail(f'{rel_to_ws(path)} has an unknown schema')
    donors = value.get('donors')
    if not isinstance(donors, dict):
        raise Fail(f'{rel_to_ws(path)} has no donors map')
    allowlist: dict[str, set[str]] = {}
    for area in DONOR_AREAS:
        entries = donors.get(area)
        if not isinstance(entries, list) or not entries:
            raise Fail(f'{rel_to_ws(path)} has no reviewed {area} donor')
        digests = set()
        for entry in entries:
            digest = entry.get('sha256') if isinstance(entry, dict) else None
            firmware = entry.get('firmware') if isinstance(entry, dict) else None
            if not isinstance(digest, str) or len(digest) != 64 or not isinstance(firmware, str) \
                    or not firmware.strip():
                raise Fail(f'{rel_to_ws(path)} has a malformed {area} entry')
            digests.add(digest)
        allowlist[area] = digests
    return allowlist


def load_donor_allowlist(lock: dict, manifest: dict) -> dict[str, set[str]]:
    """The reviewed stock lk_a/tee1 digests from the product's donor table."""
    path = integration_source(lock, manifest, 'libreecho').path / LIDAR_DONORS_REL
    return read_donor_table(path)


def verify_donors(backup_dir: Path, allowlist: dict[str, set[str]]) -> tuple[dict, dict | None]:
    """The stock LK and TEE from a `tools/lidar_lab.py backup` directory, checked
    against its manifest when the manifest is there, and against the reviewed
    donor table. An unknown LK or TEE build is refused before anything is built."""
    backup_dir = backup_dir.expanduser().resolve()
    manifest_path = backup_dir / BACKUP_MANIFEST
    files = None
    manifest = None
    if manifest_path.is_file():
        files = read_json(manifest_path).get('files')
        if not isinstance(files, dict):
            raise Fail(f'{manifest_path} has no "files" map')
        manifest = {'path': str(manifest_path), 'sha256': sha256_file(manifest_path)}
    else:
        print(f'WARN {manifest_path} is missing; the donors are not checked against it')
    donors = {}
    for area in DONOR_AREAS:
        path = backup_dir / f'{area}.bin'
        if not path.is_file():
            raise Fail(f'{path} is missing; --backup-dir must be the directory '
                       f'`tools/lidar_lab.py backup` wrote ({", ".join(DONOR_AREAS)} .bin files)')
        digest = sha256_file(path)
        if files is not None:
            record = files.get(area)
            expected = record.get('sha256') if isinstance(record, dict) else None
            if expected is None:
                raise Fail(f'{manifest_path} records no {area}')
            if digest != expected:
                raise Fail(f'{path} is {digest}, but {BACKUP_MANIFEST} records {expected}; '
                           'the backup is damaged or from another set')
        if digest not in allowlist[area]:
            raise Fail(f'{area} sha256 {digest} is not a reviewed stock donor build; '
                       f'refusing to build a chain from unknown firmware. To have a new '
                       f'firmware version reviewed, open an issue at {LIDAR_DONOR_REPORT} '
                       'with the firmware version and this digest; never attach the dump, '
                       'a path or a serial number')
        donors[area] = {'path': str(path), 'sha256': digest}
    return donors, manifest


def resolve_preloader(backup_dir: Path) -> tuple[Path, dict]:
    """The pinned 2019 preloader from the backup's own boot0.

    Returns the path and a provenance record naming the source and digest.
    """
    boot0 = backup_dir.expanduser().resolve() / f'{BOOT0_SOURCE}.bin'
    if boot0.is_file():
        digest = sha256_file(boot0)
        if digest == PRELOADER_SHA256:
            return boot0, {'source': 'unit-boot0', 'file': boot0.name,
                           'sha256': digest}
    raise Fail('no pinned 2019 preloader: the verified backup\'s boot0 is not the '
               'signed 2019 image; this port supports only a unit whose own BOOT0 '
               'holds it')


def ensure_brom_payload(amonet: Path, pinned: bool) -> None:
    """Make sure payload.bin and stage1.bin exist beside the Amonet modules."""
    built = amonet / 'brom-payload/build' / BROM_SOC
    if all((built / name).is_file() for name in CHAIN_PAYLOAD_FILES):
        return
    if pinned:
        git(amonet, 'submodule', 'update', '--init', 'idmetool')
        rc = run_in_container(['brom-payload'])
        if rc != 0:
            raise Fail(f'BROM payload build failed in the container (exit {rc})')
    else:
        make_brom_payload(amonet, None)
    missing = [name for name in CHAIN_PAYLOAD_FILES if not (built / name).is_file()]
    if missing:
        raise Fail(f'Amonet payload build produced no {", ".join(missing)} under '
                   f'{rel_to_ws(built)}')


def stage_chain_tree(out: Path, amonet: Path, preloader: Path, record: dict) -> None:
    """Copy the chain writer and the pinned preloader into the chain output.

    Nothing is written under a git-tracked path: `out` is checked by
    `check_boot_chain_out` before this runs.
    """
    shutil.copyfile(preloader, out / PRELOADER_OUTPUT)
    modules = out / 'modules'
    modules.mkdir(parents=True, exist_ok=True)
    for source in sorted((amonet / 'modules').glob('*.py')):
        shutil.copyfile(source, modules / source.name)
    for name in CHAIN_TREE_FILES:
        source = amonet / name
        if not source.is_file():
            raise Fail(f'{rel_to_ws(source)} is missing; the Amonet tree changed')
        shutil.copyfile(source, out / name)
    payload = amonet / 'brom-payload/build' / BROM_SOC
    destination = out / 'brom-payload/build' / BROM_SOC
    destination.mkdir(parents=True, exist_ok=True)
    for name in CHAIN_PAYLOAD_FILES:
        shutil.copyfile(payload / name, destination / name)
    # The record is already part of provenance; name the staged file too.
    record['staged_as'] = PRELOADER_OUTPUT


def host_toolchain_record() -> dict:
    """Path, digest and version of each host tool a `--no-container` build uses."""
    record = {}
    for name in ('arm-none-eabi-gcc', 'arm-linux-gnueabihf-gcc', 'gcc', 'python3'):
        path = Path(require_tool(name, 'install it, or drop --no-container to use '
                                       'the pinned toolchains')).resolve()
        proc = subprocess.run([str(path), '--version'], capture_output=True, text=True)
        record[name] = {'path': str(path), 'sha256': sha256_file(path),
                        'version': (proc.stdout.splitlines() or [''])[0]}
    return record


def export_source(source: Source, destination: Path) -> None:
    """A throwaway clone at the integration head, so the build leaves work/integration
    untouched; Kaeru's Makefile reads its version from the clone's git HEAD."""
    if destination.exists():
        shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(['git', 'clone', '--quiet', '--no-checkout', str(source.path),
                           str(destination)], capture_output=True, text=True)
    if proc.returncode != 0:
        raise Fail(f'cannot clone {rel_to_ws(source.path)}: '
                   f'{proc.stderr.strip() or "git clone failed"}')
    git(destination, 'checkout', '--quiet', '--detach', source.head)


def prepare_boot_chain(sources: dict[str, Source], donors: dict) -> None:
    clear_boot_chain_scratch()
    for name, source in sources.items():
        export_source(source, boot_chain_root() / name)
    (boot_chain_root() / 'donors').mkdir(parents=True)
    shutil.copyfile(donors['lk_a']['path'], boot_chain_root() / 'donors/lk_a.bin')
    # Koboreru's build.sh reads the donor TEE from this fixed path.
    tees = boot_chain_root() / KOBORERU_REPO / 'tees'
    tees.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(donors['tee1']['path'], tees / 'tee_lidar.img')


def clear_boot_chain_scratch() -> None:
    """Drop the scratch trees, which hold Amazon bytes; the venv is kept."""
    for name in (KAERU_REPO, KOBORERU_REPO, 'donors', 'build.log'):
        path = boot_chain_root() / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def ensure_boot_chain_venv(log: BuildLog) -> Path:
    """The venv with Kaeru's and Koboreru's Python packages, for the image's interpreter."""
    venv = boot_chain_root() / 'venv'
    wanted = '\n'.join(BOOT_CHAIN_REQUIREMENTS) + '\n'
    receipt = venv / 'requirements.txt'
    if ((venv / 'bin/python').is_file() and receipt.is_file()
            and receipt.read_text(encoding='utf-8') == wanted):
        return venv
    if venv.exists():
        shutil.rmtree(venv)
    log.run([sys.executable, '-m', 'venv', str(venv)])
    requirements = boot_chain_root() / 'requirements.txt'
    requirements.write_text(wanted, encoding='utf-8')
    # ponytail: versions are pinned but not hash-checked, because pip cannot
    # hash a git requirement and liblk publishes no wheel; a reviewed wheelhouse
    # like the product's would allow --require-hashes.
    log.run([str(venv / 'bin/python'), '-m', 'pip', 'install',
             '--disable-pip-version-check', '--requirement', str(requirements)])
    shutil.copyfile(requirements, receipt)
    return venv


def build_boot_chain(pinned: bool) -> None:
    """Run Kaeru's and Koboreru's build.sh in the scratch clones."""
    log = BuildLog(boot_chain_root() / 'build.log')
    try:
        env = dict(os.environ)
        kaeru_env = env
        if pinned:
            env = pinned_toolchain_env(ARM_TOOLCHAINS, ensure_boot_chain_venv(log))
            kaeru_env = dict(env, CROSS_COMPILE=KAERU_CROSS_COMPILE)
        log.phase('kaeru')
        log.run(['bash', 'build.sh', 'lidar', str(boot_chain_root() / 'donors/lk_a.bin')],
                cwd=boot_chain_root() / KAERU_REPO, env=kaeru_env)
        log.phase('koboreru')
        log.run(['bash', 'build.sh', 'lidar'], cwd=boot_chain_root() / KOBORERU_REPO, env=env)
    finally:
        log.close()


def collect_boot_chain(out: Path, provenance: dict, amonet: Path,
                       preloader: Path, preloader_record: dict) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    for name, built in ((KAERU_OUTPUT, boot_chain_root() / KAERU_REPO / KAERU_OUTPUT),
                        (KOBORERU_OUTPUT, boot_chain_root() / KOBORERU_REPO / KOBORERU_BUILT)):
        if not built.is_file():
            raise Fail(f'{rel_to_ws(built)} was not produced; see '
                       f'{rel_to_ws(boot_chain_root() / "build.log")}')
        shutil.copyfile(built, out / name)
    stage_chain_tree(out, amonet, preloader, preloader_record)
    provenance['preloader'] = preloader_record
    return write_build_identity(out, provenance)


def cmd_boot_chain(args) -> int:
    if os.environ.get('LIBREECHO_CONTAINER') == '1':
        build_boot_chain(pinned=True)
        return 0
    out = check_boot_chain_out(Path(args.out))
    backup_dir = Path(args.backup_dir)
    pinned = container_enabled(args)
    host_tools = None if pinned else host_toolchain_record()
    handle = open_build_lock()
    try:
        lock = read_lock(ROOT, f'{LOCK_REL} is missing; run '
                         '`python3 tools/workspace.py init`')
        manifest = load_manifest(ROOT)
        donors, backup_manifest = verify_donors(
            backup_dir, load_donor_allowlist(lock, manifest))
        preloader, preloader_record = resolve_preloader(backup_dir)
        sources = {role: integration_source(lock, manifest, role)
                   for role in BOOT_CHAIN_ROLES}
        for source in sources.values():
            source.validate()
        prepare_boot_chain({sources[role].name: sources[role]
                            for role in ('kaeru', 'koboreru')}, donors)
        ensure_brom_payload(sources[AMONET_REPO].path, pinned)
        if pinned:
            stage_arm_toolchains(ARM_TOOLCHAINS)
            rc = run_in_container(['boot-chain', '--backup-dir', str(args.backup_dir),
                                   '--out', str(args.out)])
            if rc != 0:
                raise Fail(f'boot-chain build failed in the container (exit {rc}); see '
                           f'{rel_to_ws(boot_chain_root() / "build.log")}')
            toolchains = {
                'image': container_image(),
                'arm_gnu': {triplet: {'url': pin['source_url'], 'sha256': pin['source_sha256']}
                            for triplet, pin in ARM_TOOLCHAINS.items()},
                'kaeru_cross_compile': KAERU_CROSS_COMPILE,
                'python_requirements': list(BOOT_CHAIN_REQUIREMENTS),
            }
        else:
            build_boot_chain(pinned=False)
            toolchains = {'host': host_tools}
        provenance = {
            'schema_version': 1,
            'generated': now_iso(),
            'tool': {'path': rel_to_ws(Path(__file__)), 'sha256': sha256_file(Path(__file__))},
            'lock': {'path': LOCK_REL, 'sha256': sha256_file(ROOT / LOCK_REL),
                     'generated': lock.get('generated'),
                     'heads': {source.name: source.head
                               for source in sources.values()}},
            'sources': {source.name: source.record()
                        for source in sources.values()},
            'donors': donors,
            'backup_manifest': backup_manifest,
            'toolchains': toolchains,
        }
        outputs = collect_boot_chain(out, provenance, sources[AMONET_REPO].path,
                                     preloader, preloader_record)
        clear_boot_chain_scratch()
        prune_workspace_inputs(True)
    finally:
        close_build_lock(handle)
    print(f'{len(outputs)} files recorded in {out}/SHA256SUMS and provenance.json')
    return 0


# --------------------------------------------------------------------------
# cluster workflow: setup, push, fetch


def cmd_ci_setup(args) -> int:
    """Point `work` at the persistent cache the runner mounts."""
    work_root = Path(args.work_root).expanduser().resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    link = ROOT / WORK_REL
    if link.is_symlink():
        target = Path(os.readlink(link))
        if not target.is_absolute():
            target = link.parent / target
        if target.resolve() != work_root:
            raise Fail(f'{WORK_REL} already points at {target}; expected {work_root}')
    elif link.exists():
        if not link.is_dir():
            raise Fail(f'{WORK_REL} exists and is not a directory')
        if any(link.iterdir()):
            raise Fail(f'{WORK_REL} is a real directory with content; the cluster build '
                       f'needs it to be a symlink to {work_root}')
        link.rmdir()
        link.symlink_to(work_root)
    else:
        link.symlink_to(work_root)
    print(f'{WORK_REL} -> {work_root}')
    return 0


def require_tool(name: str, hint: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise Fail(f'{name} is not installed; {hint}')
    return path


def git_rev(path: Path, revish: str) -> str | None:
    proc = subprocess.run(['git', '-C', str(path), 'rev-parse', '--verify', '--quiet',
                           revish], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def git_tracked_changes(path: Path) -> list[str]:
    text = git_out(path, 'status', '--porcelain', '--untracked-files=no')
    return [line for line in text.splitlines() if line.strip()]


def is_ancestor(path: Path, older: str, newer: str) -> bool:
    proc = subprocess.run(['git', '-C', str(path), 'merge-base', '--is-ancestor',
                           older, newer], capture_output=True, text=True)
    return proc.returncode == 0


def fetch_remote_branch(repo: Path, remote: str, branch: str) -> str | None:
    """Fetch `remote/branch` into its tracking ref; None when it does not exist."""
    proc = subprocess.run(
        ['git', '-C', str(repo), 'fetch', '--no-tags', remote,
         f'+refs/heads/{branch}:refs/remotes/{remote}/{branch}'],
        capture_output=True, text=True)
    if proc.returncode != 0:
        if "couldn't find remote ref" in proc.stderr or 'no such remote ref' in proc.stderr:
            return None
        raise Fail(f'git fetch {remote} {branch}: {proc.stderr.strip() or "failed"}')
    return git_rev(repo, f'refs/remotes/{remote}/{branch}')


def push_argv(repo: Path, remote: str, branch: str, lease: str | None = None) -> list[str]:
    argv = ['git', '-C', str(repo), 'push', remote]
    if lease:
        # Lease against the remote head we just fetched, so a concurrent push
        # is not overwritten even when the owner asked for --force.
        argv.append(f'--force-with-lease=refs/heads/{branch}:{lease}')
    argv.append(f'refs/heads/{branch}:refs/heads/{branch}')
    return argv


def push_one(repo: Path, remote: str, branch: str, force: bool) -> bool:
    """Push one branch; fast-forward only unless `force` leases the fetched head."""
    local = git_rev(repo, f'refs/heads/{branch}')
    if local is None:
        raise Fail(f'{rel_to_ws(repo)} has no branch {branch}')
    remote_sha = fetch_remote_branch(repo, remote, branch)
    if remote_sha == local:
        print(f'up to date: {branch} -> {remote}')
        return False
    lease = None
    if remote_sha is not None:
        if is_ancestor(repo, local, remote_sha):
            raise Fail(f'{branch} is behind {remote}/{branch}; fetch and merge it first')
        if not is_ancestor(repo, remote_sha, local):
            if not force:
                raise Fail(f'{branch} has diverged from {remote}/{branch} '
                           f'({remote_sha[:10]}); rerun with --force to lease that head')
            lease = remote_sha
        elif force:
            lease = remote_sha
    argv = push_argv(repo, remote, branch, lease)
    print('$ ' + ' '.join(argv))
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        raise Fail(f'git push {remote} {branch}: {proc.stderr.strip() or "failed"}')
    return True


def gh_json(gh: str, *args: str):
    proc = subprocess.run([gh, *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise Fail(f'gh {" ".join(args)}: {proc.stderr.strip() or "failed"}')
    try:
        return json.loads(proc.stdout or '[]')
    except ValueError as exc:
        raise Fail(f'gh {" ".join(args)} printed no JSON: {exc}') from exc


def latest_run(gh: str) -> tuple[object, str | None]:
    runs = gh_json(gh, 'run', 'list', '--workflow', CI_WORKFLOW, '--branch', 'main',
                   '--limit', '5', '--json', 'databaseId,url')
    if not isinstance(runs, list) or not runs:
        return None, None
    return runs[0].get('databaseId'), runs[0].get('url')


def dispatch_workflow(version: str | None) -> None:
    gh = require_tool('gh', 'install the GitHub CLI and run `gh auth login`')
    before, _ = latest_run(gh)
    argv = [gh, 'workflow', 'run', CI_WORKFLOW, '--ref', 'main']
    if version:
        argv += ['-f', f'version={version}']
    print('$ ' + ' '.join(argv))
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        raise Fail(f'gh workflow run: {proc.stderr.strip() or "failed"}')
    deadline = time.time() + 30
    while time.time() < deadline:
        time.sleep(1)
        run_id, url = latest_run(gh)
        if run_id is not None and run_id != before:
            print(f'run: {url or run_id}')
            return
    print(f'dispatched {CI_WORKFLOW}; see the repository Actions page')


def cmd_push(args) -> int:
    if args.version and not re.fullmatch(r'\d+\.\d+\.\d+', args.version):
        raise Fail(f'version {args.version!r} is not MAJOR.MINOR.PATCH')
    manifest = load_manifest(ROOT)
    dirty = git_tracked_changes(ROOT)
    if dirty:
        raise Fail('the port repository has uncommitted changes; commit or stash them '
                   'first:\n  ' + '\n  '.join(dirty[:10]))
    branch = git_out(ROOT, 'rev-parse', '--abbrev-ref', 'HEAD')
    if branch != 'main':
        raise Fail(f'the port repository is on {branch!r}; run push from main')
    for entry in manifest.get('repos', []):
        repo = fork_path(ROOT, entry)
        if not repo.is_dir():
            raise Fail(f'work/forks/{entry["name"]} is missing; run '
                       f'`python3 tools/workspace.py init`')
        dirty = git_tracked_changes(repo)
        if dirty:
            raise Fail(f'work/forks/{entry["name"]} has uncommitted changes; '
                       f'commit or stash them first:\n  ' + '\n  '.join(dirty[:10]))
        remotes = git_out(repo, 'remote').split()
        remote = 'fork' if 'fork' in remotes else 'origin'
        if remote not in remotes:
            raise Fail(f'work/forks/{entry["name"]} has neither a fork nor an origin remote')
        for topic in entry.get('topics', []):
            push_one(repo, remote, topic['branch'], args.force)
    remotes = git_out(ROOT, 'remote').split()
    if 'origin' not in remotes:
        raise Fail('the port repository has no origin remote')
    push_one(ROOT, 'origin', 'main', args.force)
    print(f'pushed; dispatching {CI_WORKFLOW}')
    dispatch_workflow(args.version)
    return 0


# --------------------------------------------------------------------------
# fetch a CI build into work/builds


def find_artifact_file(root: Path, pattern: str) -> Path:
    matches = [path for path in sorted(root.rglob(pattern)) if path.is_file()]
    if len(matches) != 1:
        raise Fail(f'artifact {CI_ARTIFACT}: expected one {pattern}, found {len(matches)}')
    return matches[0]


def verify_sha256sums(root: Path) -> int:
    sums = root / CI_SUMS_FILE
    if not sums.is_file():
        raise Fail(f'{rel_to_ws(root)} has no {CI_SUMS_FILE}')
    count = 0
    for number, line in enumerate(sums.read_text(encoding='utf-8').splitlines(), 1):
        digest, separator, name = line.partition('  ')
        if not separator or not name:
            raise Fail(f'{CI_SUMS_FILE}:{number}: malformed line')
        path = root / name
        if not path.is_file():
            raise Fail(f'{name} is missing from the fetched build')
        actual = sha256_file(path)
        if actual != digest:
            raise Fail(f'{name}: sha256 {actual} does not match {CI_SUMS_FILE}')
        count += 1
    if not count:
        raise Fail(f'{CI_SUMS_FILE} is empty')
    return count


def download_artifact(run: str, destination: Path) -> str:
    gh = require_tool('gh', 'install the GitHub CLI and run `gh auth login`')
    spec = run
    if run == 'latest':
        runs = gh_json(gh, 'run', 'list', '--workflow', CI_WORKFLOW,
                       '--status', 'success', '--limit', '1',
                       '--json', 'databaseId')
        if not runs:
            raise Fail(f'no successful {CI_WORKFLOW} run found')
        spec = str(runs[0]['databaseId'])
    argv = [gh, 'run', 'download', spec, '-n', CI_ARTIFACT, '-D', str(destination)]
    print('$ ' + ' '.join(argv))
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        raise Fail(f'gh run download {spec}: {proc.stderr.strip() or "failed"}')
    return spec


def cmd_fetch(args) -> int:
    config = read_json(ROOT / CONFIG_REL)
    builds_dir = workspace_path(config['builds_dir'])
    temporary = Path(tempfile.mkdtemp(prefix='lab-fetch-'))
    try:
        download = temporary / 'download'
        spec = download_artifact(args.run, download)
        provenance = read_json(find_artifact_file(download, CI_PROVENANCE_FILE))
        version = str(provenance.get('version') or '')
        if not re.fullmatch(r'\d+\.\d+\.\d+', version):
            raise Fail(f'{CI_PROVENANCE_FILE}: version {version!r} is not MAJOR.MINOR.PATCH')
        destination = builds_dir / f'v{version}'
        if destination.exists() and any(destination.iterdir()):
            raise Fail(f'{rel_to_ws(destination)} already exists and is not empty')
        # Everything the artifact holds sits below its provenance file.
        root = find_artifact_file(download, CI_PROVENANCE_FILE).parent
        staging = builds_dir / f'.fetch-{os.getpid()}'
        if staging.exists():
            shutil.rmtree(staging)
        try:
            shutil.copytree(root, staging, dirs_exist_ok=True)
            count = verify_sha256sums(staging)
            if destination.exists():
                destination.rmdir()
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging.rename(destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        auto_prune(builds_dir, current=destination)
        print(f'fetched run {spec}: build v{version} at {rel_to_ws(destination)} '
              f'({count} files verified)')
        return 0
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


# --------------------------------------------------------------------------
# deploy


class Adb:
    def __init__(self, binary: str, host: str, log: BuildLog, out_dir: Path):
        self.binary = binary
        self.host = host
        self.log = log
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def run(self, *args: str, timeout: int = 120, step_log: str | None = None) -> str:
        cmd = [self.binary, '-s', self.host, *args]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  errors='replace', timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            # Right after a reboot adbd accepts the connection before it can
            # run a shell. Returning empty output lets the callers retry or
            # report a missing rc line, instead of killing a deploy that has
            # already written the slot.
            return ''
        output = proc.stdout + proc.stderr
        if step_log:
            (self.out_dir / step_log).write_text(output, encoding='utf-8')
        return output

    def connect(self) -> None:
        proc = subprocess.run([self.binary, 'connect', self.host], capture_output=True,
                              text=True, timeout=20, check=False)
        (self.out_dir / 'connect.log').write_text(proc.stdout + proc.stderr,
                                                  encoding='utf-8')

    def shell(self, command: str, timeout: int = 120,
              step_log: str | None = None) -> str:
        return self.run('shell',
                        'export PATH=/sbin:/usr/sbin:/usr/local/sbin:$PATH; ' + command,
                        timeout=timeout, step_log=step_log)

    def push(self, local: Path, remote: str, timeout: int = 3600) -> None:
        # The TTS payload is 160 MB and Wi-Fi adb delivers 0.1-0.4 MB/s, so a
        # single push can legitimately run for half an hour; the old 900 s cap
        # failed mid-transfer on a working link.
        proc = subprocess.run([self.binary, '-s', self.host, 'push', str(local), remote],
                              capture_output=True, text=True, errors='replace',
                              timeout=timeout, check=False)
        output = (proc.stdout + proc.stderr).strip()
        (self.out_dir / 'push.log').write_text(output, encoding='utf-8')
        if proc.returncode != 0 or not output:
            raise Fail(f'push {local.name} -> {remote} failed '
                       f'(exit {proc.returncode}): {output.splitlines()[-1] if output else "no output"}')
        self.log.line('INFO', f'push {local.name}: {output.splitlines()[-1]}')


def slot_of(adb: Adb) -> str:
    output = adb.shell("tr ' ' '\\n' < /proc/cmdline | "
                       "sed -n 's/^androidboot.slot_suffix=_//p'", timeout=20)
    for line in output.splitlines():
        line = line.strip()
        if line in ('a', 'b'):
            return line
    return ''


def reconnect(adb: Adb, seconds: int) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        adb.connect()
        if 'device' in adb.run('get-state', timeout=15):
            return True
        time.sleep(5)
    return False


def device_host(args, local: dict) -> str:
    return (args.host or local.get('device_host')
            or os.environ.get('LAB_DEVICE_HOST') or os.environ.get('LIDAR_WIFI')
            or '')


def verify_deliverables(build_dir: Path, provenance: dict) -> None:
    for rel, digest in sorted(provenance['outputs'].items()):
        path = build_dir / rel
        if not path.is_file() or sha256_file(path) != digest:
            raise Fail(f'built file changed or missing: {rel}')


def asset_cached(adb: Adb, remote: str, sha256: str, size: int) -> bool:
    """True when the device already holds an asset's exact bytes.

    A failed push leaves a truncated .part behind and the cache also keeps
    earlier generations, so compare size and SHA-256 before sending 218 MB of
    payloads over Wi-Fi again.
    """
    got = adb.shell(f'stat -c %s {remote} 2>/dev/null', timeout=60).strip()
    if got != str(size):
        return False
    digest = adb.shell(f'sha256sum {remote} 2>/dev/null', timeout=900).split()
    return bool(digest) and digest[0] == sha256


def asset_on_device(adb: Adb, current: str, item: dict) -> bool:
    """True when the device needs no push of `item` from feature-assets.json.

    Assembly hard-links an unchanged asset from the current generation and moves
    a cached .part into the new one, so after any deploy the bytes live under
    generations/<current>/, not in the cache.
    """
    sha256, size = item['sha256'], item['size']
    if re.fullmatch(r'[A-Za-z0-9_-]+', current or ''):
        file = 'payload.squashfs' if item['kind'] == 'payload' else 'manifest.json'
        if asset_cached(adb, f'/data/libreecho/generations/{current}/features/'
                             f'{item["feature_id"]}/{file}', sha256, size):
            return True
    return asset_cached(adb, f'/data/libreecho/update/asset-cache/{sha256}.part',
                        sha256, size)


def cmd_deploy(args) -> int:
    config = read_json(ROOT / CONFIG_REL)
    version = args.version
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise Fail(f'version {version!r} is not MAJOR.MINOR.PATCH')
    build_dir = workspace_path(config['builds_dir']) / f'v{version}'
    provenance = read_json(build_dir / 'provenance.json')
    if provenance.get('version') != version:
        raise Fail(f'{rel_to_ws(build_dir)} provenance is for '
                   f'{provenance.get("version")}, not {version}')
    local = load_local(require_owner_inputs=False)
    host = device_host(args, local)
    if not host:
        raise Fail('no device host: pass --host HOST, set device_host in '
                   'private/local.json, or set LAB_DEVICE_HOST (alias LIDAR_WIFI)')
    banner = (
        '\n'
        '!!!!! DEPLOY WRITES THE DEVICE AND REBOOTS IT !!!!!\n'
        f'Build v{version} will be installed on {host}:\n'
        '  - pushes the signed OTA bundle and its content-addressed feature assets\n'
        '    into /data/libreecho/update/asset-cache/ and assembles the generation\n'
        '    on the device (offline: every asset is already cached),\n'
        '  - runs `/usr/local/sbin/libreecho-update install` (writes the INACTIVE boot slot),\n'
        '  - reboots the device and waits for the new slot to confirm.\n'
        f'provenance: {rel_to_ws(build_dir / "provenance.json")}\n'
        'Re-run with --yes to proceed.\n'
    )
    print(banner)
    if not args.yes:
        return 2
    verify_deliverables(build_dir, provenance)
    print('local deliverables match provenance.json\n')

    log = BuildLog(build_dir / 'deploy.log')
    try:
        adb_binary = shutil.which('adb')
        if not adb_binary:
            raise Fail('adb not found on PATH')
        out = build_dir / 'deploy'
        adb = Adb(adb_binary, host, log, out)
        log.phase(f'deploy v{version} to {host}')
        adb.connect()
        log.write(adb.run('devices', '-l', step_log='devices.log'))
        start = slot_of(adb)
        if not start:
            raise Fail('no Wi-Fi adb connection to the device')
        target = 'b' if start == 'a' else 'a'
        run = build_dir / provenance['ota']['run_dir']
        txn = provenance['ota']['transaction_id']
        tarball = build_dir / provenance['ota']['bundle']
        inventory = read_json(run / 'feature-assets.json').get('assets', [])
        if len(inventory) != 2 * len(FEATURE_ORDER):
            raise Fail(f'{rel_to_ws(run)} lists {len(inventory)} assets, '
                       f'expected {2 * len(FEATURE_ORDER)}')
        # The device assembles the generation from the signed manifest and the
        # content-addressed cache, so it needs the control members as files.
        incoming = build_dir / 'deploy/incoming'
        incoming.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tarball) as archive:
            (incoming / 'manifest').write_bytes(archive.extractfile('manifest').read())
            (incoming / 'manifest.sig').write_bytes(
                archive.extractfile('manifest.sig').read())
        log.line('INFO', f'start slot {start}; target slot {target}; tx {txn}')
        adb.shell('uname -a; tr " " "\\n" < /proc/cmdline; '
                  'cat /proc/sys/kernel/random/boot_id; /usr/local/sbin/libreecho-bootctl status; '
                  '/usr/local/sbin/libreecho-update status; '
                  'echo current=$(cat /data/libreecho/update/current 2>/dev/null)',
                  step_log='state-before.log')
        adb.shell('mkdir -p /data/libreecho/update/asset-cache '
                  '/data/libreecho/incoming/local-manifest')
        adb.push(incoming / 'manifest',
                 '/data/libreecho/incoming/local-manifest/manifest')
        adb.push(incoming / 'manifest.sig',
                 '/data/libreecho/incoming/local-manifest/manifest.sig')
        current = adb.shell('cat /data/libreecho/update/current 2>/dev/null',
                            timeout=20).strip()
        total = len(inventory)
        for index, item in enumerate(inventory, 1):
            progress = f'[{index}/{total}]'
            if asset_on_device(adb, current, item):
                log.line('INFO', f'{progress} on device {item["name"]}')
                continue
            log.line('INFO', f'{progress} pushing {item["name"]} '
                             f'({item["size"] / 1e6:.1f} MB)')
            adb.push(run / 'ota-assets' / item['name'],
                     f'/data/libreecho/update/asset-cache/{item["sha256"]}.part')
        assemble = adb.shell(
            '/usr/local/sbin/libreecho-update-fetch assemble-generation '
            '/data/libreecho/incoming/local-manifest/manifest '
            '/data/libreecho/incoming/local-manifest/manifest.sig; '
            'echo assemble_rc=$?', timeout=1800, step_log='assemble.log')
        log.write(assemble)
        if 'assemble_rc=0' not in assemble:
            raise Fail('/usr/local/sbin/libreecho-update-fetch assemble-generation failed; '
                       'see deploy/assemble.log')
        # Assembly reclaims every regular file in incoming/ (libreecho-generation
        # reclaim-incoming), so the bundle can only be pushed once it has finished.
        if not asset_cached(adb, '/data/libreecho/incoming/local-install.ota.tar',
                            provenance['ota']['bundle_sha256'],
                            tarball.stat().st_size):
            adb.push(tarball, '/data/libreecho/incoming/local-install.ota.tar')
        install = adb.shell(
            '/usr/local/sbin/libreecho-update install /data/libreecho/incoming/local-install.ota.tar; '
            'echo install_rc=$?\n'
            'sync; /usr/local/sbin/libreecho-bootctl status', timeout=1800, step_log='install.log')
        log.write(install)
        if 'install_rc=0' not in install:
            raise Fail('/usr/local/sbin/libreecho-update install failed; see deploy/install.log')
        adb.shell('reboot', timeout=20)
        log.line('INFO', 'reboot requested')
        if not reconnect(adb, 1200):
            raise Fail('no adb after reboot')
        # adbd can accept the connection before it can run a shell (the deploy
        # this guards died exactly there and reported failure for a good slot).
        deadline = time.time() + 300
        slot = slot_of(adb)
        while not slot and time.time() < deadline:
            time.sleep(5)
            slot = slot_of(adb)
        if not slot:
            raise Fail('no shell after reboot; see deploy/connect.log')
        log.line('INFO', f'adb back on slot {slot}')
        deadline = time.time() + 1200
        confirmed = False
        while time.time() < deadline:
            state = adb.shell('tr " " "\\n" < /proc/cmdline; /usr/local/sbin/libreecho-update status; '
                              'echo current=$(cat /data/libreecho/update/current 2>/dev/null)',
                              20)
            with open(out / 'polls.log', 'a', encoding='utf-8') as handle:
                handle.write(f'== {now_iso()}\n{state}')
            slot = ''
            for line in state.splitlines():
                if line.startswith('androidboot.slot_suffix=_'):
                    slot = line.split('=', 1)[1].lstrip('_').strip()
            fields = dict(line.split('=', 1) for line in state.splitlines() if '=' in line)
            if slot == target and fields.get('state') == 'installed' \
                    and fields.get('generation') == txn \
                    and fields.get('current') == txn:
                (out / 'state-after.log').write_text(state, encoding='utf-8')
                log.line('PASS', f'CONFIRMED slot {slot} state installed tx {txn}')
                confirmed = True
                break
            # The bootloader or the boot health check gave up on the new slot and
            # the device is back on the old one; it never retries on its own.
            if slot == start and fields.get('state') == 'rolled-back' \
                    and fields.get('detail') == target:
                (out / 'state-after.log').write_text(state, encoding='utf-8')
                raise Fail(f'device rolled back to slot {start}; slot {target} did not boot '
                           f'(features_error={fields.get("features_error") or "none"}); '
                           'see deploy/polls.log and the panic log in /sys/fs/pstore')
            time.sleep(15)
        if not confirmed:
            raise Fail('new slot did not confirm within 20 minutes; see deploy/polls.log')
        want_boot = sha256_file(run / 'boot.img')
        post = adb.shell(
            'for p in 10 11; do printf "mmcblk0p%s " $p; '
            'dd if=/dev/mmcblk0p$p bs=4096 count=4096 2>/dev/null | sha256sum; done\n'
            'echo "== services"\n'
            'ps | grep -E "libreecho-(web|airplayd|btd|timed|micd|waked|esphomed|'
            'audiod|sendspind)" | grep -v grep\n'
            'echo "== uname"; uname -a; echo "== pstore"; ls /sys/fs/pstore 2>/dev/null',
            timeout=180, step_log='post-check.log')
        log.write(post)
        readback = re.findall(r'^mmcblk0p1[01] ([0-9a-f]{64})', post, re.M)
        boot_matches = want_boot in readback
        log.line('PASS' if boot_matches else 'WARN',
                 f'slot boot readback {"matches" if boot_matches else "does not match"} '
                 f'{want_boot[:16]}')
        log.line('INFO', f'deploy logs: {rel_to_ws(out)}')
        return 0 if boot_matches else 1
    finally:
        log.close()


# --------------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='Build and deploy a Lidar image with the product build.',
        allow_abbrev=False)
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('build', help='rebuild integration and run the product build',
                           allow_abbrev=False)
    build.add_argument('--version', help='build version MAJOR.MINOR.PATCH '
                                         '(default: highest build under work/builds + 1 patch)')
    build.add_argument('--no-integrate', action='store_true',
                       help='do not run tools/integrate.py rebuild/check-lock')
    build.add_argument('--lock', help='read this lock instead of '
                                      'work/integration/integration.lock.json '
                                      '(implies --no-integrate)')
    build.add_argument('--no-container', action='store_true',
                       help='build with the host toolchain instead of the '
                            'libreecho-build container image')
    build.add_argument('--workspace', help='workspace root (default: this checkout)')
    build.add_argument('--rebuild', action='store_true',
                       help='build even when a successful build of the same '
                            'sources exists')
    build.add_argument('--ota-signing-key',
                       help='ed25519 OTA signing seed (overrides private/local.json)')
    build.add_argument('--ota-public-key',
                       help='ed25519 OTA public key (overrides private/local.json)')
    deploy = sub.add_parser('deploy', help='install a built OTA on the device',
                            allow_abbrev=False)
    deploy.add_argument('version', help='built version, e.g. 0.2.46')
    deploy.add_argument('--host', help='device adb host:port '
                                       '(or device_host in private/local.json, '
                                       'or LAB_DEVICE_HOST/LIDAR_WIFI)')
    deploy.add_argument('--yes', action='store_true',
                        help='confirm writing the inactive boot slot and rebooting')
    deploy.add_argument('--workspace', help='workspace root (default: this checkout)')
    ci_setup = sub.add_parser('ci-setup',
                              help='point work/ at the cluster runner cache',
                              allow_abbrev=False)
    ci_setup.add_argument('--work-root', required=True,
                          help='persistent work tree, e.g. /lab-cache')
    ci_setup.add_argument('--workspace', help='workspace root (default: this checkout)')
    push = sub.add_parser('push', help='push the forks and dispatch the cluster build',
                          allow_abbrev=False)
    push.add_argument('--force', action='store_true',
                      help='allow a rewritten branch with --force-with-lease')
    push.add_argument('--version', help='version for the workflow input '
                                        '(default: the next patch on the cache)')
    push.add_argument('--workspace', help='workspace root (default: this checkout)')
    fetch = sub.add_parser('fetch', help='download and verify a cluster build',
                           allow_abbrev=False)
    fetch.add_argument('run', nargs='?', default='latest',
                       help='workflow run id (default: the latest successful run)')
    fetch.add_argument('--workspace', help='workspace root (default: this checkout)')
    prune = sub.add_parser('prune',
                           help='list or delete old builds, runs and unused inputs',
                           allow_abbrev=False)
    prune.add_argument('--apply', action='store_true',
                       help='delete the listed paths instead of only listing them')
    prune.add_argument('--workspace', help='workspace root (default: this checkout)')
    brom = sub.add_parser('brom-payload', help='build the Amonet BROM payload',
                          allow_abbrev=False)
    brom.add_argument('--no-container', action='store_true',
                      help='build with the host toolchain instead of the build image')
    brom.add_argument('--workspace', help='workspace root (default: this checkout)')
    chain = sub.add_parser('boot-chain', help='build Kaeru and Koboreru from a stock backup',
                           allow_abbrev=False)
    chain.add_argument('--backup-dir', required=True,
                       help='`tools/lidar_lab.py backup` directory holding lk_a.bin and tee1.bin')
    chain.add_argument('--out', required=True,
                       help='output directory, outside any git checkout or under its private/')
    chain.add_argument('--no-container', action='store_true',
                       help='build with the host toolchains and Python packages '
                            'instead of the build image')
    chain.add_argument('--workspace', help='workspace root (default: this checkout)')
    args = parser.parse_args(argv)
    global ROOT
    ROOT = workspace_from(args)
    try:
        if args.command == 'build':
            if args.lock:
                args.no_integrate = True
            return cmd_build(args)
        if args.command == 'ci-setup':
            return cmd_ci_setup(args)
        if args.command == 'push':
            return cmd_push(args)
        if args.command == 'fetch':
            return cmd_fetch(args)
        if args.command == 'prune':
            return cmd_prune(args)
        if args.command == 'brom-payload':
            return cmd_brom_payload(args)
        if args.command == 'boot-chain':
            return cmd_boot_chain(args)
        return cmd_deploy(args)
    except Fail as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as exc:
        print(f'ERROR: command timed out: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())

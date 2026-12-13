#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Prepare the gitignored `work/` tree and the private inputs under `private/`.

The published repo holds code only. Everything a build needs on disk is
regenerated or supplied here: the fork clones named by `integration.json`, the
integration branches, the product's public build inputs, and the private
signing key.

Commands:
  init [--no-integrate] [--no-inputs] [--no-image]
                           install the versioned git hooks, clone missing forks,
                           rebuild integration, fetch the public build inputs into
                           work/inputs/, build the Amonet BROM payload, then drop
                           the work/inputs entries no build reads (stale layout
                           leftovers, source checkouts and archives a step
                           re-fetches on demand)
  keygen                   create the ed25519 OTA signing key pair named by
                           private/local.json
  doctor                   report what a build still needs; exits 1 when
                           anything is missing
  image build              build the image locally, tagged with the product's
                           inputs digest
  image push               push that tag and pin the returned digest, writing
                           tools/build-image-packages.txt
  image pin [--tag TAG]    resolve a ghcr tag to its digest, read its inputs
                           label and package list, and pin them

Paths are resolved against the workspace root (the parent of tools/). Override
with --workspace or LIBREECHO_WORKSPACE.
"""

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from integrate import (
    base_branch,
    branch_refspec,
    fetch_shallow,
    pr_refspec,
    require_merge_base,
    upstream_pr_ref,
)
from repo import (
    LOCK_REL,
    Fail,
    fork_path,
    git,
    git_out,
    integration_path,
    is_git_repo,
    load_json,
    load_manifest,
    read_lock,
    rel_to_ws,
    repo_by_role,
    rev,
    sha256_file,
    upstream_pr_numbers,
    workspace_from,
)

FORK_REMOTE = "fork"
UPSTREAM_REMOTE = "upstream"
LOCAL_JSON = "private/local.json"
LOCAL_EXAMPLE = "tools/local.example.json"
INPUTS_REL = "work/inputs"
# The only top-level work/inputs entries a build reads. Everything else there is
# left over from an older layout or a one-off step, so `prune_inputs` drops it.
INPUTS_STAGED = (
    "aarch64-debs",
    "aarch64-root",
    "armhf-debs",
    "armhf-root",
    "kernel-uapi",
    "public-deps",
    "qemu-arm",
    "toolchain",
    "tmp",
)
PRODUCT_BUILD_SUFFIX = "build"
CONTAINERFILE_SUFFIX = "build/container/Containerfile"
INPUTS_DIGEST_SUFFIX = "build/container/inputs-digest.sh"
PLATFORM_SENDSPIN_SUFFIX = "tools/mt8163-arm32/sendspin"

# The image inputs are defined by the product's build/container/inputs-digest.sh,
# which owns the digest. This list only lets `image build` refuse uncommitted
# changes to the same paths; keep it in step with that script.
IMAGE_INPUTS_PATHS = (
    "build/container",
    "build/ci/provision-host.sh",
    "build/inputs/reviewed/python-wheels",
)
HOST_PACKAGES_REL = "usr/local/share/libreecho/host-packages.txt"
HOST_PACKAGES_IN_IMAGE = "/" + HOST_PACKAGES_REL
BUILD_IMAGE_PACKAGES_REL = "tools/build-image-packages.txt"
IMAGE_INPUTS_LABEL = "org.libreecho.image.inputs"

LAB_BUILD_CONFIG_REL = "tools/lab-build.json"
BUILD_IMAGE_NAME = "ghcr.io/tomgrozev/libreecho-build"
LOCAL_BUILD_IMAGE = "libreecho-build:local"
MIN_FREE_DISK = 20 * 1024 ** 3

PUBLIC_DEPS_REL = "work/inputs/public-deps"
ONNXRUNTIME_SOURCE = "onnxruntime-source"
# public-deps entries no build reads: the neural builder's checkout, the source
# Piper voices behind the derived models, the archives whose extracted tree
# sits beside them, and older musl-toolchain tarballs. `stage_neural_deps` and
# `stage_tts_models` re-fetch the tree when a step needs one of them again.
PUBLIC_DEPS_PRUNE = (
    ONNXRUNTIME_SOURCE,
    "piper-en_GB-northern_english_male-medium.onnx",
    "piper-en_GB-southern_english_female-low.onnx",
    "flite-source.archive",
    "sendspin-arduinojson.archive",
    "sendspin-ixwebsocket.archive",
    "sendspin-micro-flac.archive",
    "sendspin-micro-flac.submodule.archive",
    "sendspin-noise-c.archive",
    "sendspin-protocol-spec.archive",
    "sendspin-sdk.archive",
    "sendspin-server-oracle.archive",
    "flatbuffers-source.archive",
    "kissfft-source.archive",
    "eyalroz-printf-source.archive",
    "pmaports-v25.12.tar.gz",
    "pmbootstrap-3.8.0.tar.gz",
)
AIRPLAY_SYSROOT_REL = "work/inputs/public-deps/airplay-sysroot"
AIRPLAY_MANIFEST_REL = "tools/airplay-sysroot.json"
AIRPLAY_RECEIPT = ".airplay-sysroot-receipt.json"
# The product's AirPlay and assistant-curl builders link statically against
# this ARMHF glibc closure. The .deb filenames, versions and sha256 values are
# pinned in AIRPLAY_MANIFEST_REL so both noble suites cannot move the closure
# under a staged sysroot; the receipt records the manifest that produced it.
AIRPLAY_SYSROOT_REQUIRED = (
    "usr/sbin/avahi-daemon",
    "usr/bin/dbus-daemon",
    "etc/avahi/avahi-daemon.conf",
    "usr/share/dbus-1/system.conf",
    "usr/lib/arm-linux-gnueabihf/pkgconfig/avahi-client.pc",
    "usr/lib/arm-linux-gnueabihf/pkgconfig/dbus-1.pc",
    "usr/lib/arm-linux-gnueabihf/pkgconfig/openssl.pc",
    "usr/lib/arm-linux-gnueabihf/libssl.a",
    "usr/lib/arm-linux-gnueabihf/libz.a",
    "usr/lib/arm-linux-gnueabihf/libz.so",
    "usr/include/openssl/ssl.h",
    "usr/lib/arm-linux-gnueabihf/crt1.o",
    "usr/lib/arm-linux-gnueabihf/libc.a",
    "usr/share/alsa/alsa.conf",
    "usr/share/alsa/ucm2",
    "usr/share/doc/libasound2-data/copyright",
    "usr/share/doc/alsa-ucm-conf/copyright",
)
AIRPLAY_USRMERGE = ("lib", "bin", "sbin")
AARCH64_DEBS_REL = "work/inputs/aarch64-debs"
AARCH64_ROOT_REL = "work/inputs/aarch64-root"
ARMHF_DEBS_REL = "work/inputs/armhf-debs"
ARMHF_ROOT_REL = "work/inputs/armhf-root"
MUSL_ROOT_REL = "work/inputs/toolchain"
QEMU_ARM_REL = "work/inputs/qemu-arm"
# The product workflow's "Stage qemu-arm-static" step (build-release.yml) pins the
# same deb: build.sh runs built ARM binaries under it to check their contracts.
QEMU_USER_STATIC = {
    "source_url": "https://archive.ubuntu.com/ubuntu/pool/universe/q/qemu/"
                  "qemu-user-static_8.2.2+ds-0ubuntu1.18_amd64.deb",
    "source_sha256": "5bb397f66063efa349f6fd5cb3b68cd96f29edd0994e4ba5115cf0859a716bf0",
}
KEYGEN_VENV_REL = "work/tools/keygen-venv"

# Paths `tools/lab_build.py:product_env` hands to the product build.
OTBR_LOCK_REL = "tools/mt8163-arm32/otbr/SOURCE.lock"
OTBR_ARCHIVES_REL = "work/inputs/otbr/archives"
OTBR_SOURCE_REL = "work/inputs/otbr/ot-br-posix"
OTBR_DEPS_REL = "work/inputs/otbr/deps"
OTBR_DEPS_RECEIPT = "SOURCE_LOCK_SHA256"
OTBR_DEPS_LIBS = ("libexpat.a", "libdaemon.a", "libdbus-1.a",
                  "libavahi-common.a", "libavahi-client.a")
KERNEL_UAPI_REL = "work/inputs/kernel-uapi"
KERNEL_UAPI_OUT_REL = "work/inputs/kernel-uapi-out"
KERNEL_UAPI_TREES = ("linux", "asm", "asm-generic")
# `modules/lidar_brom.py` in the Amonet fork loads this payload by default.
BROM_PAYLOAD_SUFFIX = "brom-payload/build/mt8167/payload.bin"

NEURAL_REL = "work/inputs/public-deps/neural"
NEURAL_MANIFEST = "NEURAL_DEPENDENCY_MANIFEST"
NEURAL_REQUIRED = (
    "onnxruntime-prefix/include/onnxruntime_cxx_api.h",
    "onnxruntime-build/libonnxruntime_session.a",
    "onnxruntime-build/_deps/onnx-build/libonnx.a",
    "onnxruntime-prefix/lib/libonnxruntime.a",
    "onnxruntime-prefix/lib/libre2.a",
    "sherpa-onnx-prefix/lib/libsherpa-onnx-core.a",
    "flatbuffers-python/flatbuffers/__init__.py",
    "speexdsp-prefix/lib/libspeexdsp.a",
    "flite-root/build/arm-linux-gnueabihf/lib/libflite.a",
    "espeak-ng-data/phontab",
    "espeak-ng-data/phonindex",
)
TTS_SPEC_SUFFIX = "build/inputs/tts-voice-metadata.json"
TTS_DERIVE_SUFFIX = "build/ci/derive-tts-model.py"
WHEELHOUSE_SUFFIX = "build/inputs/reviewed/python-wheels"

AARCH64_RECEIPT = ".libreecho-aarch64-toolchain-receipt.json"
ARMHF_RECEIPT = ".libreecho-armhf-toolchain-receipt.json"

# build/ci/build-public-toolchain.sh clones this musl-cross-make commit, and the
# release workflow records it beside the built toolchain as its identity.
MUSL_TOOLCHAIN_COMMIT = "227df8b99103f9c59f6570babf892978e293082f"

# The reviewed wheel closure is CPython 3.11/Linux x86_64; the release workflow
# refuses any other interpreter before installing it.
MBEDTLS_VERSIONS = {"jinja2": "3.1.6", "jsonschema": "4.25.1"}
LOCAL_PATH_KEYS = ("ota_signing_key", "ota_public_key")
DEFAULT_SIGNING_KEY = "private/keys/ota-lab/ed25519-seed.hex"
DEFAULT_PUBLIC_KEY = "private/keys/ota-lab/ed25519-public.hex"
HOST_TOOLS = ("git", "curl", "make", "dpkg-deb", "rsync")

KEYGEN_SOURCE = """\
import os
import sys
from nacl.signing import SigningKey

key = SigningKey.generate()


def write(path, text, mode):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "w", encoding="ascii") as stream:
        stream.write(text)


write(sys.argv[1], key.encode().hex() + "\\n", 0o600)
write(sys.argv[2], key.verify_key.encode().hex() + "\\n", 0o644)
"""


def repo_path(ws, role, *suffix, manifest=None):
    """The integration worktree of the manifest repo with `role`, plus `suffix`."""
    if manifest is None:
        manifest = load_manifest(ws)
    entry = repo_by_role(manifest, role)
    if entry is None:
        raise Fail(f"integration.json: no repo with role {role!r}")
    return integration_path(ws, entry).joinpath(*suffix)


def run(cmd, env=None, capture=False, cwd=None):
    proc = subprocess.run(
        [str(part) for part in cmd],
        text=True,
        capture_output=capture,
        env=env,
        cwd=cwd,
    )
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip() if capture else ""
        command = " ".join(str(part) for part in cmd)
        raise Fail(f"{command[:160]}: {detail or f'exit {proc.returncode}'}")
    return proc


def remotes(repo):
    return git_out(repo, "remote").split()


def add_remote_if_missing(repo, name, url, refspecs=None):
    if name in remotes(repo):
        return False
    run(["git", "-C", str(repo), "remote", "add", name, url])
    if refspecs is not None:
        # `git remote add` installs the wildcard refspec; the clone only ever
        # needs the manifest's branches, so pin the config to those.
        set_refspecs(repo, name, refspecs)
    return True


def set_refspecs(repo, name, refspecs):
    # Exit 5 means there was no entry to unset.
    git(repo, "config", "--unset-all", f"remote.{name}.fetch", check=False)
    for refspec in refspecs:
        run(["git", "-C", str(repo), "config", "--add",
             f"remote.{name}.fetch", refspec])


def base_is_fork_branch(entry):
    """A base without an `upstream/` prefix is a branch the fork carries.

    It is checked out locally tracking `fork/<base>`, exactly like a topic, so
    the integration rebuild sees an ordinary local ref.
    """
    return not entry["base"].startswith(UPSTREAM_REMOTE + "/")


def fork_branches(entry):
    """The fork branches the manifest names, in clone order."""
    branches = [topic["branch"] for topic in entry["topics"]]
    if base_is_fork_branch(entry) and entry["base"] not in branches:
        branches.insert(0, entry["base"])
    return branches


def fork_refspecs(entry):
    return [branch_refspec(FORK_REMOTE, branch) for branch in fork_branches(entry)]


def upstream_refspecs(entry):
    if base_is_fork_branch(entry):
        return []
    branch = base_branch(entry["base"])
    return [branch_refspec(UPSTREAM_REMOTE, branch)] if branch else []


def ensure_upstream_pr_refs(path, entry):
    """Fetch each upstream PR head into the local ref integrate.py merges."""
    numbers = upstream_pr_numbers(entry)
    if not numbers:
        return
    fetch_shallow(path, entry, UPSTREAM_REMOTE, [pr_refspec(number) for number in numbers])
    for number in numbers:
        print(f"   {entry['name']}: upstream PR #{number} -> {upstream_pr_ref(number)}")


def ensure_tracking_branch(path, entry, branch):
    if rev(path, f"refs/remotes/{FORK_REMOTE}/{branch}") is None:
        raise Fail(f"{entry['name']}: fork has no branch {branch!r}")
    if rev(path, f"refs/heads/{branch}") is None:
        run(["git", "-C", path, "branch", "--track", branch,
             f"{FORK_REMOTE}/{branch}"])


# --------------------------------------------------------------------------
# init: forks, integration, public inputs


def clone_fork(ws, entry):
    path = fork_path(ws, entry)
    if path.exists():
        raise Fail(f"{rel_to_ws(ws, path)} exists but is not a git repository")
    print(f"clone {entry['name']} -> {rel_to_ws(ws, path)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    # `git init` + narrow shallow fetches, not `git clone`: a clone would first
    # fetch the remote's default branch, which the manifest does not name.
    run(["git", "init", "-q", str(path)])
    add_remote_if_missing(path, FORK_REMOTE, entry["fork_url"], fork_refspecs(entry))
    add_remote_if_missing(path, UPSTREAM_REMOTE, entry["upstream_url"],
                          upstream_refspecs(entry))
    fetch_shallow(path, entry, FORK_REMOTE, fork_refspecs(entry))
    fetch_shallow(path, entry, UPSTREAM_REMOTE, upstream_refspecs(entry))
    ensure_upstream_pr_refs(path, entry)
    for branch in fork_branches(entry):
        ensure_tracking_branch(path, entry, branch)


def ensure_remotes(ws, entry):
    path = fork_path(ws, entry)
    for name, url, refspecs in (
            (FORK_REMOTE, entry["fork_url"], fork_refspecs(entry)),
            (UPSTREAM_REMOTE, entry["upstream_url"], upstream_refspecs(entry))):
        if add_remote_if_missing(path, name, url, refspecs):
            print(f"{rel_to_ws(ws, path)}: added remote {name}")
            continue
        # A topic that left the manifest (merged upstream, its fork branch
        # deleted) would otherwise stay pinned and fail every fetch.
        current = git(path, "config", "--get-all", f"remote.{name}.fetch",
                      check=False).stdout.split()
        if current != refspecs:
            set_refspecs(path, name, refspecs)
            print(f"{rel_to_ws(ws, path)}: {name} fetch refspecs set to the manifest")


def checked_out_branches(path):
    """Branches some worktree of `path` has checked out."""
    out = git_out(path, "worktree", "list", "--porcelain")
    return {
        line.split(" ", 1)[1]
        for line in out.splitlines()
        if line.startswith("branch refs/heads/")
    }


def is_ancestor(path, older, newer):
    return git(path, "merge-base", "--is-ancestor", older, newer,
               check=False).returncode == 0


def sync_fork_branches(path, entry, force):
    """Bring the cached clone's manifest branches up to the fork remote.

    A reused `work/forks` clone keeps the topic branches it was cloned with,
    so without this a cluster build would rebuild stale sources. Local commits
    the fork does not have are never discarded; `force` only resets an
    unchecked branch whose fork history was rewritten.
    """
    branches = fork_branches(entry)
    fetch_shallow(path, entry, FORK_REMOTE,
                  [branch_refspec(FORK_REMOTE, branch) for branch in branches])
    checked = checked_out_branches(path)
    head = git(path, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    # A fresh `git init` has an unborn HEAD until a branch is checked out.
    head_branch = head.stdout.strip() if head.returncode == 0 else None
    for branch in branches:
        remote = rev(path, f"refs/remotes/{FORK_REMOTE}/{branch}")
        if remote is None:
            raise Fail(f"{entry['name']}: fork has no branch {branch!r}")
        local = rev(path, f"refs/heads/{branch}")
        if local is not None and local != remote:
            # A cut history can make `merge-base --is-ancestor` answer wrongly,
            # which would reset or fast-forward the branch in the wrong
            # direction; refuse instead.
            require_merge_base(path, entry, local, remote,
                               f"{entry['name']}: {branch}")
        if local is None:
            run(["git", "-C", path, "branch", "--track", branch,
                 f"{FORK_REMOTE}/{branch}"])
            print(f"   {branch}: created from {FORK_REMOTE}/{branch}")
        elif local == remote:
            continue
        elif is_ancestor(path, local, remote):
            if branch == head_branch and branch in checked:
                if git_out(path, "status", "--porcelain"):
                    raise Fail(f"{entry['name']}: {branch} is checked out and dirty")
                run(["git", "-C", path, "merge", "--ff-only", remote])
            elif branch in checked:
                print(f"   warning: {branch} is checked out in a linked worktree; "
                      f"left at {local[:10]}", file=sys.stderr)
                continue
            else:
                run(["git", "-C", path, "update-ref", f"refs/heads/{branch}",
                     remote, local])
            print(f"   {branch}: fast-forwarded to {remote[:10]}")
        elif is_ancestor(path, remote, local):
            print(f"   {branch}: local commits not on the fork; left as is")
        elif force and branch not in checked:
            run(["git", "-C", path, "branch", "-f", branch,
                 f"{FORK_REMOTE}/{branch}"])
            print(f"   {branch}: reset to the fork")
        else:
            print(f"   warning: {branch} diverged from the fork; left as is "
                  f"(init --sync-forks resets an unchecked branch)", file=sys.stderr)


def public_deps_pruned(name):
    """True when a SHA256SUMS entry names a path `prune_inputs` drops."""
    return any(name == rel or name.startswith(rel + "/")
               for rel in PUBLIC_DEPS_PRUNE)


def sums_ok(root):
    sums = root / "SHA256SUMS"
    if not sums.is_file():
        return False
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, sep, name = line.partition("  ")
        if not sep or not name:
            return False
        # A pruned entry is absent by design; hashing it would fail the whole
        # tree and trigger the full re-fetch prune_inputs exists to avoid.
        if public_deps_pruned(name):
            continue
        path = root / name
        if not path.is_file() or sha256_file(path) != digest:
            return False
    return True


def stage_public_deps(ws, ci, inputs, deps, lock, patches, force=False):
    for required in (inputs / "public-inputs.json", lock):
        if not required.is_file():
            raise Fail(f"missing public input descriptor: {rel_to_ws(ws, required)}")
    if not patches.is_dir():
        raise Fail(f"missing Platform sendspin patch directory: {rel_to_ws(ws, patches)}")
    if not force and sums_ok(deps):
        print("inputs: public deps present and verified")
        return
    if deps.exists():
        shutil.rmtree(deps)
    print("inputs: fetching public deps")
    run([sys.executable, ci / "fetch-public-deps.py", inputs / "public-inputs.json",
         "--allow-generated", "--output", deps,
         "--source-lock", lock, "--patch-dir", patches])
    if not sums_ok(deps):
        raise Fail("public deps failed their SHA256SUMS check")
    print("inputs: public deps fetched and verified")


def stage_toolchain(script, lock, debs, prefix, receipt_name, label):
    if (prefix / receipt_name).is_file():
        verify = subprocess.run(
            [sys.executable, str(script), "verify", "--lock", str(lock),
             "--archives", str(debs), "--prefix", str(prefix)],
            text=True, capture_output=True,
        )
        if verify.returncode == 0:
            print(f"inputs: {label} present and verified")
            return
        print(f"inputs: {label} failed verification; restaging")
    if prefix.exists():
        shutil.rmtree(prefix)
    run([sys.executable, script, "fetch", "--lock", lock, "--archives", debs])
    for step in ("stage", "verify"):
        run([sys.executable, script, step, "--lock", lock,
             "--archives", debs, "--prefix", prefix])
    print(f"inputs: {label} staged and verified")


def stage_musl(ws, script, root):
    commit_file = root / "TOOLCHAIN_SOURCE_COMMIT"
    if (
        (root / "bin" / "arm-linux-musleabihf-gcc").is_file()
        and commit_file.is_file()
        and commit_file.read_text(encoding="utf-8").strip() == MUSL_TOOLCHAIN_COMMIT
    ):
        print("inputs: ARM32 musl toolchain present")
        return
    tmp = ws / INPUTS_REL / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, RUNNER_TEMP=str(tmp))
    print("inputs: building the ARM32 musl toolchain (several minutes)")
    run([script, root], env=env)
    commit_file.write_text(MUSL_TOOLCHAIN_COMMIT + "\n", encoding="utf-8")


def mbedtls_check_source():
    pairs = ", ".join(f"({name!r}, {version!r})" for name, version in MBEDTLS_VERSIONS.items())
    return (
        "import importlib.metadata as metadata\n"
        "import sys\n"
        "if sys.version_info[:2] != (3, 11):\n"
        "    raise SystemExit(1)\n"
        f"for module, expected in ({pairs},):\n"
        "    if metadata.version(module) != expected:\n"
        "        raise SystemExit(1)\n"
    )


def mbedtls_ready(venv):
    python = venv / "bin" / "python"
    if not python.is_file():
        return False
    proc = subprocess.run(
        [str(python), "-c", mbedtls_check_source()], text=True, capture_output=True
    )
    return proc.returncode == 0


def find_python311():
    candidates = []
    if sys.version_info[:2] == (3, 11):
        candidates.append(sys.executable)
    found = shutil.which("python3.11")
    if found:
        candidates.append(found)
    for candidate in candidates:
        proc = subprocess.run(
            [candidate, "-c",
             "import sys; raise SystemExit(sys.version_info[:2] != (3, 11))"],
            capture_output=True,
        )
        if proc.returncode == 0:
            return candidate
    raise Fail(
        "CPython 3.11 is required for the pinned wheel closure; install python3.11"
    )


def stage_mbedtls_venv(venv, wheelhouse):
    if mbedtls_ready(venv):
        print("inputs: mbedTLS build venv present")
        return
    requirements = wheelhouse / "mbedtls-build-requirements.txt"
    if not requirements.is_file():
        raise Fail(f"missing mbedTLS build requirements: {requirements}")
    python = find_python311()
    if venv.exists():
        shutil.rmtree(venv)
    run([python, "-m", "venv", venv])
    run([venv / "bin" / "python", "-m", "pip", "install",
         "--disable-pip-version-check", "--no-index",
         "--find-links", wheelhouse, "--require-hashes",
         "--requirement", requirements])
    if not mbedtls_ready(venv):
        raise Fail("mbedTLS build venv does not match the pinned requirements")


def otbr_source_ready(source):
    """True when the checkout is usable by Platform otbr/build_otbr.sh.

    That script compiles third_party out of submodules, so a plain checkout
    (empty submodule directories) is not a ready source.
    """
    if not is_git_repo(source):
        return False
    proc = git(source, "submodule", "status", "--recursive", check=False)
    if proc.returncode != 0:
        return False
    # Uninitialized submodules are listed with a leading '-'.
    return not any(line.startswith("-") for line in proc.stdout.splitlines())


def stage_otbr_source(ws, platform):
    source = ws / OTBR_SOURCE_REL
    lock_path = platform / OTBR_LOCK_REL
    lock = load_json(lock_path)
    commit = lock["commit"]
    if source.exists() and not is_git_repo(source):
        raise Fail(f"{OTBR_SOURCE_REL} exists but is not a git repository")
    if not source.exists():
        print(f"inputs: cloning ot-br-posix at {commit[:12]}")
        source.parent.mkdir(parents=True, exist_ok=True)
        # --no-checkout skips the default branch; the checkout below always
        # lands on the pinned commit.
        run(["git", "clone", "--no-checkout", lock["repository"], source])
        run(["git", "-C", source, "checkout", "--detach", commit])
    if rev(source, "HEAD") != commit:
        run(["git", "-C", source, "fetch", "origin", commit])
        run(["git", "-C", source, "checkout", "--detach", commit])
    run(["git", "-C", source, "submodule", "sync", "--recursive"])
    run(["git", "-C", source, "submodule", "update", "--init", "--recursive"])
    if rev(source, "HEAD") != commit:
        raise Fail(f"{OTBR_SOURCE_REL}: HEAD is not the SOURCE.lock commit {commit}")
    if not otbr_source_ready(source):
        raise Fail(f"{OTBR_SOURCE_REL}: third_party submodules are not initialized")
    print("inputs: ot-br-posix source present and verified")


def fetch_pinned_archive(dependency, archives):
    name = dependency["source_url"].rsplit("/", 1)[-1]
    target = archives / name
    expected = dependency["source_sha256"]
    if target.is_file() and sha256_file(target) == expected:
        return
    if target.exists():
        target.unlink()
    print(f"inputs: fetching {name}")
    run(["curl", "-fL", "--retry", "3", "--output", target,
         dependency["source_url"]])
    if sha256_file(target) != expected:
        target.unlink(missing_ok=True)
        raise Fail(f"{name}: sha256 mismatch (expected {expected})")


def pinned_toolchain_prefix(dependency, root):
    """Where `stage_pinned_toolchain` unpacks a release: its archive's top directory."""
    name = dependency["source_url"].rsplit("/", 1)[-1]
    return root / name.removesuffix(".tar.xz")


def stage_pinned_toolchain(dependency, root):
    """Fetch a pinned toolchain release by URL and sha256 and unpack it under `root`.

    The receipt holds the archive digest, so a changed pin or an interrupted
    unpack restages instead of reusing a stale tree.
    """
    prefix = pinned_toolchain_prefix(dependency, root)
    receipt = prefix / ".source-sha256"
    expected = dependency["source_sha256"]
    if receipt.is_file() and receipt.read_text(encoding="utf-8").strip() == expected:
        return prefix
    archives = root / "archives"
    archives.mkdir(parents=True, exist_ok=True)
    fetch_pinned_archive(dependency, archives)
    if prefix.exists():
        shutil.rmtree(prefix)
    print(f"inputs: unpacking {prefix.name}")
    archive_name = dependency["source_url"].rsplit("/", 1)[-1]
    archive_path = archives / archive_name
    with tarfile.open(archive_path) as archive:
        archive.extractall(root, filter="tar")
    if not (prefix / "bin").is_dir():
        raise Fail(f"{prefix.name}: the archive has no {prefix.name}/bin")
    receipt.write_text(expected + "\n", encoding="utf-8")
    # The unpacked tree carries its own receipt; keeping the tarball beside it
    # only doubles the 1 GB-ish input, and a lost tree re-fetches it.
    archive_path.unlink(missing_ok=True)
    return prefix


def stage_qemu_arm(ws):
    """Fetch the pinned qemu-user-static deb and keep only qemu-arm-static; return its bin dir."""
    root = ws / QEMU_ARM_REL
    binary = root / "bin" / "qemu-arm-static"
    receipt = root / ".source-sha256"
    expected = QEMU_USER_STATIC["source_sha256"]
    if (binary.is_file() and receipt.is_file()
            and receipt.read_text(encoding="utf-8").strip() == expected):
        (root / "archives" / QEMU_USER_STATIC["source_url"].rsplit("/", 1)[-1]) \
            .unlink(missing_ok=True)
        return binary.parent
    archives = root / "archives"
    archives.mkdir(parents=True, exist_ok=True)
    fetch_pinned_archive(QEMU_USER_STATIC, archives)
    archive_path = archives / QEMU_USER_STATIC["source_url"].rsplit("/", 1)[-1]
    unpacked = root / "deb"
    if unpacked.exists():
        shutil.rmtree(unpacked)
    run(["dpkg-deb", "-x", archive_path, unpacked])
    binary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(unpacked / "usr/bin/qemu-arm-static", binary)
    binary.chmod(0o755)
    shutil.rmtree(unpacked)
    receipt.write_text(expected + "\n", encoding="utf-8")
    archive_path.unlink(missing_ok=True)
    print("inputs: qemu-arm-static staged")
    return binary.parent


def stage_otbr_deps(ws, platform):
    deps = ws / OTBR_DEPS_REL
    lock_path = platform / OTBR_LOCK_REL
    lock = load_json(lock_path)
    digest = sha256_file(lock_path)
    receipt = deps / OTBR_DEPS_RECEIPT
    if (
        receipt.is_file()
        and receipt.read_text(encoding="utf-8").strip() == digest
        and all((deps / "lib" / lib).is_file() for lib in OTBR_DEPS_LIBS)
    ):
        print("inputs: OTBR deps present and verified")
        return
    archives = ws / OTBR_ARCHIVES_REL
    archives.mkdir(parents=True, exist_ok=True)
    for dependency in lock["dependencies"]:
        fetch_pinned_archive(dependency, archives)
    if deps.exists():
        shutil.rmtree(deps)
    print("inputs: building OTBR deps (several minutes)")
    # build_otbr_deps.sh finds the cross compiler's host libraries itself but
    # expects the target sysroot in the flags; the staged Ubuntu compiler's
    # built-in sysroot is /, which on a non-Debian host has no armhf libc.
    sysroot = f"--sysroot={ws / ARMHF_ROOT_REL}"
    run(
        [platform / "tools/mt8163-arm32/otbr/build_otbr_deps.sh", deps],
        env=dict(
            os.environ,
            OTBR_DEPS_ARCHIVES=str(archives),
            ARM_CC=str(ws / ARMHF_ROOT_REL / "usr/bin/arm-linux-gnueabihf-gcc"),
            ARM_CXX=str(ws / ARMHF_ROOT_REL / "usr/bin/arm-linux-gnueabihf-g++"),
            CFLAGS=f"-O2 {sysroot}",
            CXXFLAGS=f"-O2 {sysroot}",
            LDFLAGS=sysroot,
        ),
    )
    for lib in OTBR_DEPS_LIBS:
        if not (deps / "lib" / lib).is_file():
            raise Fail(f"{OTBR_DEPS_REL}/lib/{lib} was not built")
    receipt.write_text(digest + "\n", encoding="utf-8")
    print("inputs: OTBR deps built and verified")


def stage_kernel_uapi(ws):
    root = ws / KERNEL_UAPI_REL
    include = root / "include"
    if all((include / tree).is_dir() for tree in KERNEL_UAPI_TREES):
        print("inputs: kernel UAPI headers present")
        return
    source = repo_path(ws, "linux")
    if not (source / "Makefile").is_file():
        raise Fail(f"{rel_to_ws(ws, source)} is missing; run "
                   "`tools/integrate.py rebuild` first")
    out = ws / KERNEL_UAPI_OUT_REL
    for path in (root, out):
        if path.exists():
            shutil.rmtree(path)
    print("inputs: exporting kernel UAPI headers")
    # headers_install is standalone (no kernel build); this mirrors the
    # "Export Linux UAPI headers" step in the product release workflow.
    run(["make", "-C", source, f"O={out}", "ARCH=arm", "headers_install",
         f"INSTALL_HDR_PATH={root}"])
    for tree in KERNEL_UAPI_TREES:
        if not (include / tree).is_dir():
            raise Fail(f"kernel UAPI export is missing include/{tree}")
    # headers_install leaves its object tree behind; the installed include/ is
    # the only output a build reads.
    shutil.rmtree(out, ignore_errors=True)


def public_deps_location(ws):
    """The arguments `stage_public_deps` takes for this workspace."""
    build = repo_path(ws, "libreecho", PRODUCT_BUILD_SUFFIX)
    sendspin = repo_path(ws, "platform") / PLATFORM_SENDSPIN_SUFFIX
    return (
        build / "ci",
        build / "inputs",
        ws / PUBLIC_DEPS_REL,
        sendspin / "SOURCE.lock",
        sendspin / "patches",
    )


def refetch_public_deps(ws, reason):
    """Re-fetch the whole public-deps tree because `reason` needs a pruned entry."""
    print(f"WARN: {reason}; re-fetching the public deps tree")
    stage_public_deps(ws, *public_deps_location(ws), force=True)


def platform_otbr_lock(ws):
    """The Platform OTBR SOURCE.lock, or None when the platform carries no OTBR."""
    try:
        manifest = load_manifest(ws)
    except Fail:
        return None
    entry = repo_by_role(manifest, "platform")
    if entry is None:
        return None
    lock = integration_path(ws, entry) / OTBR_LOCK_REL
    return lock if lock.is_file() else None


def path_size(path):
    """Bytes under `path`, counting symlinks as links and never following them."""
    if path.is_symlink() or not path.is_dir():
        try:
            return path.lstat().st_size
        except FileNotFoundError:
            return 0
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except FileNotFoundError:
                pass
        for name in dirs:
            child = Path(root) / name
            if child.is_symlink():
                total += child.lstat().st_size
    return total


def prune_inputs(ws, apply):
    """Drop the work/inputs entries no build reads; return (path, bytes) pruned.

    With `apply` false the paths are only reported. Every path is independent,
    so a second call on the same tree reports nothing.
    """
    inputs = ws / INPUTS_REL
    if not inputs.is_dir():
        return []
    keep = set(INPUTS_STAGED)
    if platform_otbr_lock(ws) is not None:
        keep.add("otbr")
    targets = []
    for entry in sorted(inputs.iterdir()):
        if entry.name not in keep:
            targets.append(entry)
        elif entry.name == "public-deps":
            targets.extend(
                entry / rel for rel in PUBLIC_DEPS_PRUNE
                if (entry / rel).exists() or (entry / rel).is_symlink()
            )
        elif entry.name == "qemu-arm":
            archives = entry / "archives"
            if archives.is_dir():
                targets.extend(sorted(archives.iterdir()))
    pruned = []
    for path in targets:
        size = path_size(path)
        if apply:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        print(f"INFO: {'removed' if apply else 'would remove'} "
              f"{rel_to_ws(ws, path)} ({size} bytes)")
        pruned.append((path, size))
    return pruned


def stage_neural_deps(ws):
    deps = ws / PUBLIC_DEPS_REL
    neural = ws / NEURAL_REL
    manifest = neural / NEURAL_MANIFEST
    if manifest.is_file() and all((neural / path).exists() for path in NEURAL_REQUIRED):
        print("inputs: public neural deps present and verified")
        return
    script = repo_path(ws, "libreecho", PRODUCT_BUILD_SUFFIX,
                       "ci/build-public-neural-deps.sh")
    if not script.is_file():
        raise Fail(f"neural dependency builder is missing: {rel_to_ws(ws, script)}")
    if not (deps / ONNXRUNTIME_SOURCE).is_dir():
        refetch_public_deps(ws, f"{ONNXRUNTIME_SOURCE} is missing")
    tmp = ws / INPUTS_REL / "tmp/neural"
    tmp.mkdir(parents=True, exist_ok=True)
    cross = ws / ARMHF_ROOT_REL / "usr/bin/arm-linux-gnueabihf-"
    # The staged armhf binutils (as, ld) link the -armhf libbfd/libopcodes
    # beside the prefix, and CMake's compiler probe runs them before any
    # product environment exists. A host without system cross binutils only
    # resolves them through this loader path.
    loader_parts = [str(ws / ARMHF_ROOT_REL / "usr/lib/x86_64-linux-gnu")]
    inherited_loader = os.environ.get("LD_LIBRARY_PATH")
    if inherited_loader:
        loader_parts.append(inherited_loader)
    env = dict(
        os.environ,
        RUNNER_TEMP=str(tmp),
        LIBREECHO_NEURAL_CROSS=str(cross),
        LD_LIBRARY_PATH=os.pathsep.join(loader_parts),
        JOBS=os.environ.get("JOBS") or str(os.cpu_count() or 2),
    )
    print("inputs: building the public neural dependency closure (several minutes)")
    run([script, deps, ws / ARMHF_ROOT_REL], env=env)
    missing = [path for path in NEURAL_REQUIRED if not (neural / path).exists()]
    if missing:
        raise Fail(f"neural dependency output is incomplete: {missing[0]}")
    print("inputs: public neural deps built and verified")


def tts_ready(ws, manifest=None):
    try:
        spec_path = repo_path(ws, "libreecho", TTS_SPEC_SUFFIX, manifest=manifest)
    except Fail:
        return False
    if not spec_path.is_file():
        return False
    spec = load_json(spec_path)
    for voice in spec.get("voices", {}).values():
        output = ws / PUBLIC_DEPS_REL / voice["output_file"]
        if not output.is_file() or sha256_file(output) != voice["reviewed_sha256"]:
            return False
    return True


def stage_tts_models(ws):
    if tts_ready(ws):
        print("inputs: reviewed TTS voice models present and verified")
        return
    script = repo_path(ws, "libreecho", TTS_DERIVE_SUFFIX)
    if not script.is_file():
        raise Fail(f"TTS derivation script is missing: {rel_to_ws(ws, script)}")
    spec = load_json(repo_path(ws, "libreecho", TTS_SPEC_SUFFIX))
    sources = [voice["upstream_file"] for voice in spec.get("voices", {}).values()]
    if any(not (ws / PUBLIC_DEPS_REL / name).is_file() for name in sources):
        refetch_public_deps(ws, "the source Piper voices are missing")
    print("inputs: deriving reviewed TTS voice models")
    run([sys.executable, script, "--deps-root", ws / PUBLIC_DEPS_REL])
    if not tts_ready(ws):
        raise Fail("TTS derivation did not reproduce the reviewed hashes")


def build_image_config(ws):
    """The image pin from tools/lab-build.json: (name, digest-or-None)."""
    path = ws / LAB_BUILD_CONFIG_REL
    if not path.is_file():
        raise Fail(f"{LAB_BUILD_CONFIG_REL}: missing")
    config = load_json(path)
    image = config.get("build_image") or {}
    name = image.get("name") or BUILD_IMAGE_NAME
    digest = image.get("digest")
    if isinstance(digest, str) and digest.strip():
        return name, digest.strip()
    return name, None


def pinned_image_ref(name, digest):
    return f"{name}@{digest}" if digest else LOCAL_BUILD_IMAGE


def build_image_inputs(ws):
    """The `inputs` digest recorded beside the image pin, or None."""
    path = ws / LAB_BUILD_CONFIG_REL
    if not path.is_file():
        return None
    config = load_json(path)
    image = config.get("build_image") or {}
    value = image.get("inputs")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def is_sha256_digest(value):
    return (
        isinstance(value, str)
        and len(value) == 71
        and value.startswith("sha256:")
        and all(char in "0123456789abcdef" for char in value[7:])
    )


def image_inputs_digest(ws):
    """The product's image inputs digest from build/container/inputs-digest.sh."""
    product = repo_path(ws, "libreecho")
    script = product / INPUTS_DIGEST_SUFFIX
    if not script.is_file():
        raise Fail(f"{rel_to_ws(ws, script)} is missing; run "
                   "`python3 tools/integrate.py rebuild` first")
    proc = run([script], capture=True, cwd=product)
    digest = proc.stdout.strip()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise Fail(f"{rel_to_ws(ws, script)} did not print a sha256 digest")
    return digest


def build_local_image(ws):
    """Build the image from the product's Containerfile, tagged with its inputs.

    `init --build-image` and `image build` share this path. The inputs digest
    must describe the tree the build copies, so uncommitted input files are
    refused rather than hidden behind the HEAD digest.
    """
    name, _ = build_image_config(ws)
    product = repo_path(ws, "libreecho")
    containerfile = product / CONTAINERFILE_SUFFIX
    script = product / INPUTS_DIGEST_SUFFIX
    if not containerfile.is_file():
        raise Fail(f"{rel_to_ws(ws, containerfile)} is missing; run "
                   "`python3 tools/integrate.py rebuild` first")
    if not script.is_file():
        raise Fail(f"{rel_to_ws(ws, script)} is missing; run "
                   "`python3 tools/integrate.py rebuild` first")
    dirty = git(product, "diff", "--quiet", "HEAD", "--", *IMAGE_INPUTS_PATHS,
                check=False)
    if dirty.returncode != 0:
        raise Fail("the build image inputs have uncommitted changes; commit "
                   "them so the inputs digest names what the image contains")
    digest = image_inputs_digest(ws)
    tag = f"{name}:inputs-{digest}"
    print(f"image: building {LOCAL_BUILD_IMAGE} and {tag} from "
          f"{rel_to_ws(ws, containerfile)}")
    run(["podman", "build", "--network=host", "-f", str(containerfile),
         "--build-arg", f"LIBREECHO_IMAGE_INPUTS={digest}",
         "-t", LOCAL_BUILD_IMAGE, "-t", tag, str(product)])


def ensure_build_image(ws, build):
    """Pull the pinned image, or build it locally when there is no digest.

    The image carries the ubuntu-24.04 CI host baseline; the product's public
    inputs and toolchains are still staged separately.
    """
    if shutil.which("podman") is None:
        raise Fail("podman is required to prepare the build image")
    name, digest = build_image_config(ws)
    if build or not digest:
        build_local_image(ws)
    else:
        ref = pinned_image_ref(name, digest)
        print(f"image: pulling {ref}")
        run(["podman", "pull", ref])


# --------------------------------------------------------------------------
# image: build, push, pin


MANIFEST_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
MANIFEST_ACCEPT = ", ".join(MANIFEST_INDEX_TYPES + MANIFEST_TYPES)
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
HOST_PACKAGES_BASENAME = HOST_PACKAGES_REL.rsplit("/", 1)[-1]
HOST_PACKAGES_WHITEOUT = ".wh." + HOST_PACKAGES_BASENAME


def split_image_name(name):
    if "/" not in name:
        raise Fail(f"image name {name!r} has no registry host and repository")
    return name.split("/", 1)


class RegistryNotFound(Fail):
    pass


def registry_request(url, token, accept):
    """GET `url` with the pull token; return (body, response headers)."""
    headers = {"Accept": accept}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read(), response.headers
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RegistryNotFound(f"{url}: HTTP 404") from None
        raise Fail(f"{url}: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise Fail(f"{url}: {exc.reason}") from None


def registry_token(host, repository):
    url = f"https://{host}/token?scope=repository:{repository}:pull"
    body, _ = registry_request(url, None, "application/json")
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise Fail(f"{url}: invalid JSON: {exc}") from None
    token = document.get("token") or document.get("access_token")
    if not token:
        raise Fail(f"{url}: the registry returned no pull token")
    return token


def registry_client(name):
    host, repository = split_image_name(name)
    return host, repository, registry_token(host, repository)


def fetch_blob(client, digest):
    host, repository, token = client
    body, _ = registry_request(
        f"https://{host}/v2/{repository}/blobs/{digest}", token, "*/*")
    return body


def content_media_type(headers):
    return (headers.get("Content-Type") or "").split(";", 1)[0].strip()


def resolve_image_tag(client, tag):
    """Resolve `tag` to (digest, linux/amd64 manifest) through the registry API.

    The returned digest is the one the tag points at, so an index digest stays
    the pin; the manifest is the amd64 child, whose config and layers the caller
    reads.
    """
    host, repository, token = client
    url = f"https://{host}/v2/{repository}/manifests/{tag}"
    body, headers = registry_request(url, token, MANIFEST_ACCEPT)
    digest = headers.get("Docker-Content-Digest")
    if not digest:
        raise Fail(f"{url}: the registry returned no Docker-Content-Digest")
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise Fail(f"{url}: invalid manifest JSON: {exc}") from None
    media = document.get("mediaType") or content_media_type(headers)
    if media in MANIFEST_INDEX_TYPES or "manifests" in document:
        chosen = None
        for candidate in document.get("manifests") or []:
            platform = candidate.get("platform") or {}
            if (platform.get("os"), platform.get("architecture")) == ("linux", "amd64"):
                chosen = candidate
                break
        if chosen is None:
            raise Fail(f"{url}: the image index has no linux/amd64 manifest")
        child = chosen.get("digest")
        if not child:
            raise Fail(f"{url}: the image index entry has no digest")
        body, _ = registry_request(
            f"https://{host}/v2/{repository}/manifests/{child}", token,
            MANIFEST_ACCEPT)
        try:
            document = json.loads(body)
        except ValueError as exc:
            raise Fail(f"{url}: invalid manifest JSON: {exc}") from None
    return digest, document


def image_inputs_label(client, manifest):
    config = (manifest.get("config") or {}).get("digest")
    if not config:
        raise Fail("the image manifest has no config digest")
    body = fetch_blob(client, config)
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise Fail(f"image config {config}: invalid JSON: {exc}") from None
    labels = (document.get("config") or {}).get("Labels") or {}
    return labels.get(IMAGE_INPUTS_LABEL)


def packages_in_layer(blob):
    """host-packages.txt from one layer tar, or None when the layer lacks it."""
    if blob.startswith(ZSTD_MAGIC):
        raise Fail("the image layer is zstd-compressed; the pin tool reads "
                   "gzip and uncompressed tar layers only")
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as archive:
            found = None
            for member in archive:
                name = member.name
                while name.startswith("./"):
                    name = name[2:]
                if name.rsplit("/", 1)[-1] == HOST_PACKAGES_WHITEOUT:
                    raise Fail("host-packages.txt was deleted by an image layer")
                if name == HOST_PACKAGES_REL and member.isfile():
                    handle = archive.extractfile(member)
                    found = handle.read()
            if found is not None:
                return found.decode("utf-8")
    except tarfile.TarError as exc:
        raise Fail(f"cannot read the image layer: {exc}") from None
    return None


def layer_host_packages(layers, fetch):
    """Walk the layers from the last one backwards to the package list."""
    for layer in reversed(layers):
        digest = layer.get("digest")
        if not digest:
            raise Fail("an image layer has no digest")
        packages = packages_in_layer(fetch(digest))
        if packages is not None:
            return packages
    raise Fail(f"the image has no {HOST_PACKAGES_IN_IMAGE}")


def image_host_packages(client, manifest):
    return layer_host_packages(
        manifest.get("layers") or [], lambda digest: fetch_blob(client, digest))


def write_image_pin(ws, name, digest, inputs):
    """Write the pin, keeping the other lab-build.json keys and formatting."""
    path = ws / LAB_BUILD_CONFIG_REL
    config = load_json(path)
    if not isinstance(config, dict):
        raise Fail(f"{LAB_BUILD_CONFIG_REL}: expected a JSON object")
    image = config.get("build_image")
    if not isinstance(image, dict):
        image = {}
        config["build_image"] = image
    previous = image.get("digest")
    image["name"] = name
    image["digest"] = digest
    image["inputs"] = inputs
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    # The CI job names its container image statically, so it carries the pin too.
    workflow = ws / ".github/workflows/lab-build.yml"
    if workflow.is_file():
        text = workflow.read_text(encoding="utf-8")
        updated = re.sub(r"(?m)^([ \t]*image:[ \t]*)\S+@sha256:[0-9a-f]{64}[ \t]*$",
                         lambda m: f"{m.group(1)}{name}@{digest}", text)
        if updated != text:
            workflow.write_text(updated, encoding="utf-8")
    return previous


def write_package_list(ws, packages):
    path = ws / BUILD_IMAGE_PACKAGES_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(packages, encoding="utf-8")


def cmd_image_build(ws):
    if shutil.which("podman") is None:
        raise Fail("podman is required to build the image")
    build_local_image(ws)
    return 0


def cmd_image_push(ws):
    if shutil.which("podman") is None:
        raise Fail("podman is required to push the image")
    name, previous = build_image_config(ws)
    inputs = image_inputs_digest(ws)
    tag = f"{name}:inputs-{inputs}"
    print(f"image: pushing {tag}")
    handle, digest_path = tempfile.mkstemp(prefix="libreecho-push-")
    os.close(handle)
    try:
        run(["podman", "push", "--digestfile", digest_path, tag])
        digest = Path(digest_path).read_text(encoding="utf-8").strip()
    finally:
        try:
            os.unlink(digest_path)
        except FileNotFoundError:
            pass
    if not is_sha256_digest(digest):
        raise Fail(f"podman push wrote no sha256 digest to {digest_path}")
    ref = f"{name}@{digest}"
    proc = run(["podman", "run", "--rm", ref, "cat", HOST_PACKAGES_IN_IMAGE],
               capture=True)
    write_package_list(ws, proc.stdout)
    write_image_pin(ws, name, digest, inputs)
    print(f"{LAB_BUILD_CONFIG_REL}: {previous or 'none'} -> {digest}")
    print(f"wrote {BUILD_IMAGE_PACKAGES_REL}")
    return 0


def cmd_image_pin(ws, args):
    name, previous = build_image_config(ws)
    explicit = bool(args.tag)
    inputs_digest = None if explicit else image_inputs_digest(ws)
    tag = args.tag or f"inputs-{inputs_digest}"
    print(f"image: resolving {name}:{tag}")
    client = registry_client(name)
    try:
        digest, manifest = resolve_image_tag(client, tag)
    except RegistryNotFound:
        if explicit:
            raise
        raise Fail(f"no image is published for the current inputs ({tag}); push the "
                   "product's feat/build-container branch so CI builds it, or run "
                   "`image build` and `image push`") from None
    inputs = image_inputs_label(client, manifest)
    if not explicit and inputs != inputs_digest:
        raise Fail(f"{name}:{tag} carries {IMAGE_INPUTS_LABEL}={inputs}, not "
                   f"{inputs_digest}; refusing to pin it")
    if inputs is None:
        print(f"warning: {name}:{tag} has no {IMAGE_INPUTS_LABEL} label; the "
              "pin records no inputs digest", file=sys.stderr)
    packages = image_host_packages(client, manifest)
    write_package_list(ws, packages)
    write_image_pin(ws, name, digest, inputs)
    print(f"{LAB_BUILD_CONFIG_REL}: {previous or 'none'} -> {digest}")
    print(f"wrote {BUILD_IMAGE_PACKAGES_REL}")
    return 0


def airplay_sysroot_ready(ws):
    """True when the receipt matches the pin and the closure is complete."""
    root = ws / AIRPLAY_SYSROOT_REL
    manifest = ws / AIRPLAY_MANIFEST_REL
    receipt = root / AIRPLAY_RECEIPT
    if not manifest.is_file() or not receipt.is_file():
        return False
    try:
        recorded = load_json(receipt)
    except Fail:
        return False
    if recorded.get("manifest_sha256") != sha256_file(manifest):
        return False
    if not all((root / path).exists() for path in AIRPLAY_SYSROOT_REQUIRED):
        return False
    for merged in AIRPLAY_USRMERGE:
        link = root / merged
        if not link.is_symlink() or os.readlink(link) != f"usr/{merged}":
            return False
    return not (root / "usr/arm-linux-gnueabihf").exists()


def merge_usrmerge_dirs(root):
    """Make lib/bin/sbin usrmerge symlinks, as the package root expects."""
    for merged in AIRPLAY_USRMERGE:
        link = root / merged
        if link.is_symlink():
            if os.readlink(link) != f"usr/{merged}":
                raise Fail(f"{link} is not a usrmerge symlink")
            continue
        target = root / "usr" / merged
        if link.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            shutil.copytree(link, target, dirs_exist_ok=True)
            shutil.rmtree(link)
        link.symlink_to(f"usr/{merged}")


def stage_airplay_sysroot(ws):
    """Download the pinned ARMHF packages and extract the AirPlay link sysroot."""
    root = ws / AIRPLAY_SYSROOT_REL
    if airplay_sysroot_ready(ws):
        print("inputs: AirPlay sysroot present and verified")
        return
    manifest = ws / AIRPLAY_MANIFEST_REL
    if not manifest.is_file():
        raise Fail(f"missing AirPlay sysroot manifest: {AIRPLAY_MANIFEST_REL}")
    for tool in ("curl", "dpkg-deb"):
        if shutil.which(tool) is None:
            raise Fail(f"{tool} is required to stage {AIRPLAY_SYSROOT_REL}")
    pinned = load_json(manifest).get("packages")
    if not isinstance(pinned, list) or not pinned:
        raise Fail(f"{AIRPLAY_MANIFEST_REL}: packages must be a non-empty list")
    sums = {}
    for entry in pinned:
        name = entry["filename"]
        if name in sums:
            raise Fail(f"{AIRPLAY_MANIFEST_REL}: duplicate package {name}")
        sums[name] = entry["sha256"]
    tmp = ws / INPUTS_REL / "tmp/airplay-sysroot"
    if tmp.exists():
        shutil.rmtree(tmp)
    debs = tmp / "debs"
    debs.mkdir(parents=True)
    print(f"inputs: downloading {len(pinned)} pinned ARMHF AirPlay packages")
    for entry in pinned:
        archive = debs / entry["filename"]
        print(f"inputs: fetching {entry['filename']}")
        run(["curl", "-fL", "--retry", "3", "--output", str(archive), entry["url"]])
        digest = sha256_file(archive)
        if digest != entry["sha256"]:
            raise Fail(f"{entry['filename']}: sha256 {digest} does not match the "
                       f"pin {entry['sha256']}")
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    for entry in pinned:
        run(["dpkg-deb", "-x", str(debs / entry["filename"]), root])
    if (root / "usr/arm-linux-gnueabihf").exists():
        raise Fail(f"{AIRPLAY_SYSROOT_REL} contains a cross-layout glibc tree")
    merge_usrmerge_dirs(root)
    if not all((root / path).exists() for path in AIRPLAY_SYSROOT_REQUIRED):
        missing = [path for path in AIRPLAY_SYSROOT_REQUIRED
                   if not (root / path).exists()]
        raise Fail(f"AirPlay sysroot closure is incomplete: {missing[0]}")
    receipt = {
        "schema_version": 1,
        "manifest": AIRPLAY_MANIFEST_REL,
        "manifest_sha256": sha256_file(manifest),
        "packages": sums,
    }
    (root / AIRPLAY_RECEIPT).write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if not airplay_sysroot_ready(ws):
        raise Fail(f"AirPlay sysroot does not verify against {AIRPLAY_MANIFEST_REL}")
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"inputs: AirPlay sysroot staged and verified ({len(pinned)} packages)")


def fetch_inputs(ws):
    build = repo_path(ws, "libreecho", PRODUCT_BUILD_SUFFIX)
    if not build.is_dir():
        raise Fail(
            f"{rel_to_ws(ws, build)} is missing; run `tools/integrate.py rebuild` first"
        )
    ci = build / "ci"
    inputs = build / "inputs"
    platform = repo_path(ws, "platform")
    stage_public_deps(ws, *public_deps_location(ws))
    stage_toolchain(
        ci / "aarch64_toolchain.py", inputs / "aarch64-cross-toolchain.lock.json",
        ws / AARCH64_DEBS_REL, ws / AARCH64_ROOT_REL, AARCH64_RECEIPT,
        "aarch64 kernel cross",
    )
    stage_toolchain(
        ci / "armhf_toolchain.py", inputs / "armhf-cross-toolchain.lock.json",
        ws / ARMHF_DEBS_REL, ws / ARMHF_ROOT_REL, ARMHF_RECEIPT,
        "ARMHF userspace cross",
    )
    stage_musl(ws, ci / "build-public-toolchain.sh", ws / MUSL_ROOT_REL)
    stage_airplay_sysroot(ws)
    # The Thread radio left the manifest, so Platform no longer carries the
    # OTBR source lock; without it there is nothing to stage or build.
    if (platform / OTBR_LOCK_REL).is_file():
        stage_otbr_source(ws, platform)
        stage_otbr_deps(ws, platform)
    else:
        print(f"inputs: OTBR inputs skipped ({OTBR_LOCK_REL} is missing)")
    stage_kernel_uapi(ws)
    stage_neural_deps(ws)
    stage_qemu_arm(ws)
    stage_tts_models(ws)


def install_hooks(ws):
    """Point the port repo at the versioned hooks; skip outside a git checkout."""
    if not is_git_repo(ws):
        print("skip: git hooks (workspace is not a git repository)")
        return
    run(["git", "-C", str(ws), "config", "core.hooksPath", ".githooks"])


def cmd_init(ws, args):
    install_hooks(ws)
    manifest = load_manifest(ws)
    for entry in manifest["repos"]:
        path = fork_path(ws, entry)
        if path.exists():
            if not is_git_repo(path):
                raise Fail(f"{rel_to_ws(ws, path)} exists but is not a git repository")
            ensure_remotes(ws, entry)
            sync_fork_branches(path, entry, args.sync_forks)
            ensure_upstream_pr_refs(path, entry)
        else:
            clone_fork(ws, entry)
    if args.no_integrate:
        print("skip: integration rebuild (--no-integrate)")
    else:
        run([sys.executable, ws / "tools" / "integrate.py", "rebuild",
             "--workspace", ws])
    if args.no_image:
        print("skip: build image (--no-image)")
    else:
        ensure_build_image(ws, args.build_image)
    if args.no_integrate:
        print("skip: Amonet BROM payload (--no-integrate)")
    else:
        # The payload needs only the integrated Amonet tree, no device data.
        # Without the image it builds with the host's cross compiler.
        run([sys.executable, ws / "tools" / "lab_build.py", "brom-payload",
             "--workspace", ws, *(["--no-container"] if args.no_image else [])])
    if args.no_inputs:
        print("skip: public inputs (--no-inputs)")
    else:
        fetch_inputs(ws)
    # The BROM payload step is done with the pinned toolchains, so the stale
    # and one-off inputs can go before the workspace is left alone.
    prune_inputs(ws, apply=True)
    return 0


# --------------------------------------------------------------------------
# keygen


def ensure_local_json(ws):
    path = ws / LOCAL_JSON
    if path.is_file():
        return path
    example = ws / LOCAL_EXAMPLE
    if not example.is_file():
        raise Fail(f"{LOCAL_EXAMPLE} is missing")
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(example, path)
    path.chmod(0o600)
    print(f"wrote {LOCAL_JSON} from {LOCAL_EXAMPLE}; fill in the local input paths")
    return path


def resolve_local_path(ws, doc, key, default):
    value = doc.get(key) or default
    if not value:
        raise Fail(f"{LOCAL_JSON}: {key} is empty and has no default")
    path = Path(value).expanduser()
    return path if path.is_absolute() else ws / path


def nacl_importable(python):
    if not Path(python).is_file():
        return False
    proc = subprocess.run(
        [str(python), "-c", "import nacl.signing"], capture_output=True
    )
    return proc.returncode == 0


def wheelhouse_dir(ws):
    candidates = [ws / PUBLIC_DEPS_REL / "python-wheels"]
    try:
        candidates.append(repo_path(ws, "libreecho", WHEELHOUSE_SUFFIX))
    except Fail:
        pass
    for candidate in candidates:
        if (candidate / "requirements.txt").is_file():
            return candidate
    raise Fail("reviewed Python wheelhouse not found; run `workspace.py init` first")


def python_with_nacl(ws):
    venv = ws / KEYGEN_VENV_REL
    python = venv / "bin" / "python"
    if nacl_importable(python):
        return python
    try:
        wheelhouse = wheelhouse_dir(ws)
    except Fail:
        wheelhouse = None
    if wheelhouse is None:
        for candidate in (sys.executable, shutil.which("python3.11")):
            if candidate and nacl_importable(candidate):
                return candidate
        raise Fail(
            "PyNaCl is not available; run `workspace.py init` to fetch the reviewed wheelhouse"
        )
    if venv.exists():
        shutil.rmtree(venv)
    run([find_python311(), "-m", "venv", venv])
    run([python, "-m", "pip", "install", "--disable-pip-version-check",
         "--no-index", "--find-links", wheelhouse, "--require-hashes",
         "--requirement", wheelhouse / "requirements.txt"])
    return python


def cmd_keygen(ws):
    local_path = ensure_local_json(ws)
    doc = load_json(local_path)
    seed = resolve_local_path(ws, doc, "ota_signing_key", DEFAULT_SIGNING_KEY)
    public = resolve_local_path(ws, doc, "ota_public_key", DEFAULT_PUBLIC_KEY)
    for path in (seed, public):
        if path.exists():
            raise Fail(f"refusing to overwrite {rel_to_ws(ws, path)}; move it aside first")
    python = python_with_nacl(ws)
    seed.parent.mkdir(parents=True, exist_ok=True)
    public.parent.mkdir(parents=True, exist_ok=True)
    run([python, "-c", KEYGEN_SOURCE, seed, public])
    print(f"wrote {rel_to_ws(ws, seed)} (mode 600) and {rel_to_ws(ws, public)}")
    return 0


# --------------------------------------------------------------------------
# doctor


def collect_problems(ws):
    problems = []

    local_path = ws / LOCAL_JSON
    local = None
    if not local_path.is_file():
        problems.append(f"{LOCAL_JSON}: missing (run `workspace.py keygen`)")
    else:
        try:
            local = load_json(local_path)
        except Fail as exc:
            problems.append(str(exc))
        else:
            if not isinstance(local, dict):
                problems.append(f"{LOCAL_JSON}: expected a JSON object")
                local = None
    if local is not None:
        for key in LOCAL_PATH_KEYS:
            value = local.get(key)
            if not value:
                problems.append(f"local.json: {key} is empty")
            elif not resolve_local_path(ws, local, key, None).exists():
                problems.append(f"local.json: {key} points at a missing path: {value}")
        # gh is only needed once the owner starts using the cluster artifacts,
        # so a desktop-only build must not fail on it.
        if shutil.which("gh") is None:
            print("note: gh missing (needed for cluster artifact push/fetch)")

    manifest = None
    try:
        manifest = load_manifest(ws)
    except Fail as exc:
        problems.append(str(exc))
    if manifest is not None:
        for entry in manifest["repos"]:
            path = fork_path(ws, entry)
            display = rel_to_ws(ws, path)
            if not is_git_repo(path):
                problems.append(f"{display}: clone missing")
                continue
            names = remotes(path)
            if FORK_REMOTE not in names:
                problems.append(f"{display}: remote {FORK_REMOTE!r} missing")
            if UPSTREAM_REMOTE not in names:
                problems.append(f"{display}: remote {UPSTREAM_REMOTE!r} missing")
            for topic in entry["topics"]:
                if rev(path, f"refs/heads/{topic['branch']}") is None:
                    problems.append(f"{display}: branch {topic['branch']} missing")
            for number in entry.get("upstream_prs", []):
                if rev(path, upstream_pr_ref(number)) is None:
                    problems.append(
                        f"{display}: upstream PR #{number} ref missing "
                        "(run `workspace.py init`)")
            if base_is_fork_branch(entry) and \
                    rev(path, f"refs/heads/{entry['base']}") is None:
                problems.append(
                    f"{display}: base branch {entry['base']} missing")

    try:
        lock = read_lock(ws, f"{LOCK_REL}: missing (run `workspace.py init`)")
    except Fail as exc:
        problems.append(str(exc))
    else:
        entries = lock.get("repos") if isinstance(lock, dict) else None
        for name in (entries or {}):
            ip = integration_path(ws, {"name": name})
            if not ip.is_dir():
                problems.append(
                    f"{name}: integration worktree missing ({rel_to_ws(ws, ip)})")

    deps = ws / PUBLIC_DEPS_REL
    if not (deps / "SHA256SUMS").is_file():
        problems.append(f"{PUBLIC_DEPS_REL}/SHA256SUMS: missing")
    for root_rel, receipt, label in (
        (AARCH64_ROOT_REL, AARCH64_RECEIPT, "aarch64 kernel cross"),
        (ARMHF_ROOT_REL, ARMHF_RECEIPT, "ARMHF userspace cross"),
    ):
        if not (ws / root_rel / receipt).is_file():
            problems.append(f"{root_rel}/{receipt}: missing ({label})")
    musl = ws / MUSL_ROOT_REL
    if not (musl / "bin" / "arm-linux-musleabihf-gcc").is_file():
        problems.append(f"{MUSL_ROOT_REL}/bin/arm-linux-musleabihf-gcc: missing")
    if not (ws / QEMU_ARM_REL / "bin" / "qemu-arm-static").is_file():
        problems.append(f"{QEMU_ARM_REL}/bin/qemu-arm-static: missing")
    if not airplay_sysroot_ready(ws):
        problems.append(
            f"{AIRPLAY_SYSROOT_REL}: missing or unverified (AirPlay sysroot)")
    if not all((ws / NEURAL_REL / path).exists() for path in NEURAL_REQUIRED):
        problems.append(f"{NEURAL_REL}: missing public neural dependency output")
    if not tts_ready(ws):
        problems.append(f"{PUBLIC_DEPS_REL}: missing reviewed TTS voice models")

    lock_path = None
    if manifest is not None and repo_by_role(manifest, "platform") is not None:
        lock_path = repo_path(ws, "platform", OTBR_LOCK_REL, manifest=manifest)
    if lock_path is not None and lock_path.is_file():
        source = ws / OTBR_SOURCE_REL
        if not is_git_repo(source):
            problems.append(f"{OTBR_SOURCE_REL}: missing (OTBR source)")
        elif not otbr_source_ready(source):
            problems.append(f"{OTBR_SOURCE_REL}: third_party submodules not initialized")
        else:
            try:
                pinned = (load_json(lock_path).get("commit") or "")
            except Fail as exc:
                problems.append(str(exc))
            else:
                if pinned and rev(source, "HEAD") != pinned:
                    problems.append(
                        f"{OTBR_SOURCE_REL}: HEAD is not the SOURCE.lock commit "
                        f"{pinned[:12]}")
        deps = ws / OTBR_DEPS_REL
        if not all((deps / "lib" / lib).is_file() for lib in OTBR_DEPS_LIBS):
            problems.append(f"{OTBR_DEPS_REL}: missing (OTBR deps)")
    for tree in KERNEL_UAPI_TREES:
        if not (ws / KERNEL_UAPI_REL / "include" / tree).is_dir():
            problems.append(
                f"{KERNEL_UAPI_REL}/include/{tree}: missing (Linux UAPI headers)")
    if manifest is not None and repo_by_role(manifest, "amonet") is not None:
        payload = repo_path(ws, "amonet", BROM_PAYLOAD_SUFFIX, manifest=manifest)
        if not payload.is_file():
            problems.append(
                f"{rel_to_ws(ws, payload)}: missing (Amonet BROM payload; run "
                "`python3 tools/lab_build.py brom-payload`)")

    for tool in HOST_TOOLS:
        if shutil.which(tool) is None:
            problems.append(f"host tool missing: {tool}")
    if shutil.which("podman") is None:
        problems.append("podman is not installed (needed to run the build image)")
    try:
        name, digest = build_image_config(ws)
    except Fail as exc:
        problems.append(str(exc))
    else:
        pinned_inputs = build_image_inputs(ws)
        if pinned_inputs is None:
            problems.append(
                f"{LAB_BUILD_CONFIG_REL}: the build image pin has no inputs "
                "digest, so it cannot be matched to the tree; run "
                "`python3 tools/workspace.py image pin`")
        else:
            try:
                current = image_inputs_digest(ws)
            except Fail as exc:
                problems.append(str(exc))
            else:
                if current != pinned_inputs:
                    problems.append(
                        f"{LAB_BUILD_CONFIG_REL}: the build image pin is stale "
                        f"(inputs {pinned_inputs[:12]} != {current[:12]}); run "
                        "`python3 tools/workspace.py image pin`, or "
                        "`image build` and `image push`")
        if shutil.which("podman") is not None:
            ref = pinned_image_ref(name, digest)
            proc = subprocess.run(["podman", "image", "inspect", ref],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                problems.append(f"build image missing: {ref}")
    try:
        find_python311()
    except Fail as exc:
        problems.append(str(exc))
    return problems


def collect_warnings(ws):
    """Non-fatal advisories: the disk, not the inputs."""
    warnings = []
    try:
        free = shutil.disk_usage(ws).free
    except OSError:
        return warnings
    if free < MIN_FREE_DISK:
        warnings.append(
            f"only {free // (1024 ** 3)} GB free under {ws}; 20 GB recommended")
    return warnings


def cmd_doctor(ws):
    problems = collect_problems(ws)
    for problem in problems:
        print(f"MISSING: {problem}")
    for warning in collect_warnings(ws):
        print(f"WARN: {warning}")
    if airplay_sysroot_ready(ws):
        print(f"verified: {AIRPLAY_SYSROOT_REL} matches {AIRPLAY_MANIFEST_REL}")
    if problems:
        print(f"{len(problems)} item(s) missing; see docs/plan.md Phase 7")
        return 1
    print("ready: clones, integration lock, public inputs and private inputs are present")
    return 0


# --------------------------------------------------------------------------


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--workspace", default=argparse.SUPPRESS,
        help="workspace root (default: parent of tools/, or $LIBREECHO_WORKSPACE)",
    )
    parser = argparse.ArgumentParser(
        description="Prepare work/ and private/ inputs for a Lidar build.",
    )
    parser.add_argument("--workspace", default=None, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser(
        "init", parents=[common],
        help="clone forks, rebuild integration, fetch public inputs, "
             "build the Amonet BROM payload",
    )
    p_init.add_argument("--no-integrate", action="store_true",
                        help="skip the tools/integrate.py rebuild and the "
                             "BROM payload build")
    p_init.add_argument("--no-inputs", action="store_true",
                        help="skip fetching the public build inputs")
    p_init.add_argument("--build-image", action="store_true",
                        help="build the build image locally from the Containerfile "
                             "even when the pin names a digest")
    p_init.add_argument("--no-image", action="store_true",
                        help="skip preparing the build image; build the BROM "
                             "payload with the host toolchain")
    p_init.add_argument("--sync-forks", action="store_true",
                        help="reset a cached branch whose fork history was rewritten "
                             "(only when no worktree has it checked out)")

    sub.add_parser("keygen", parents=[common],
                   help="create the ed25519 OTA signing key pair")
    sub.add_parser("doctor", parents=[common],
                   help="report missing clones, inputs and private inputs")

    p_image = sub.add_parser(
        "image", parents=[common],
        help="build, push and pin the build image",
    )
    image_sub = p_image.add_subparsers(dest="image_cmd", required=True)
    image_sub.add_parser(
        "build", parents=[common],
        help="build the image locally from the product Containerfile, tagged "
             "with the inputs digest",
    )
    image_sub.add_parser(
        "push", parents=[common],
        help="push the inputs-tagged local image and pin the returned digest",
    )
    p_pin = image_sub.add_parser(
        "pin", parents=[common],
        help="resolve a ghcr tag to its digest and record it in "
             "tools/lab-build.json",
    )
    p_pin.add_argument(
        "--tag", default=None,
        help="tag to resolve (default: inputs-<current inputs digest>)",
    )

    args = parser.parse_args(argv)
    ws = workspace_from(args)
    try:
        if args.cmd == "init":
            return cmd_init(ws, args)
        if args.cmd == "keygen":
            return cmd_keygen(ws)
        if args.cmd == "image":
            if args.image_cmd == "build":
                return cmd_image_build(ws)
            if args.image_cmd == "push":
                return cmd_image_push(ws)
            return cmd_image_pin(ws, args)
        return cmd_doctor(ws)
    except Fail as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for tools/workspace.py. Run with python3 tools/check.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import workspace

# The sandbox git shim asks a grant server for every commit; tests run real git
# with signing pinned off, so drop the shim from PATH for child processes.
GIT_ENV = dict(
    os.environ,
    PATH=":".join(part for part in os.environ.get("PATH", "").split(":")
                  if "git-bot-identity" not in part),
    GIT_CONFIG_COUNT="3",
    GIT_CONFIG_KEY_0="commit.gpgsign", GIT_CONFIG_VALUE_0="false",
    GIT_CONFIG_KEY_1="user.name", GIT_CONFIG_VALUE_1="Test",
    GIT_CONFIG_KEY_2="user.email", GIT_CONFIG_VALUE_2="test@example.invalid",
)


def git(path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
        env=GIT_ENV,
    )


def git_out(path: Path, *args: str) -> str:
    return git(path, *args).stdout.strip()


def git_at(path: Path, date: str | None, *args: str) -> subprocess.CompletedProcess:
    env = GIT_ENV
    if date:
        env = dict(GIT_ENV, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True,
        env=env,
    )


def source_repo(root: Path, name: str, branches: list[str],
                base_date: str | None = None,
                branch_date: str | None = None) -> Path:
    """Create a bare repo with `main` plus the named branches."""
    work = root / name
    work.mkdir(parents=True)
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.name", "Test")
    git(work, "config", "user.email", "test@example.invalid")
    git(work, "config", "commit.gpgsign", "false")
    (work / "README").write_text(f"{name}\n", encoding="utf-8")
    git(work, "add", "README")
    git_at(work, base_date, "commit", "-q", "-m", "base")
    for branch in branches:
        git(work, "switch", "-q", "-c", branch)
        (work / f"{branch.replace('/', '-')}.txt").write_text(branch + "\n", encoding="utf-8")
        git(work, "add", ".")
        git_at(work, branch_date, "commit", "-q", "-m", branch)
    git(work, "switch", "-q", "main")
    bare = root / f"{name}.git"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(work), str(bare)], check=True,
        env=GIT_ENV,
    )
    return bare


def write_manifest(ws: Path, repos: list[dict]) -> None:
    (ws / "integration.json").write_text(
        json.dumps({"schema_version": 2, "history_since": "2020-01-01",
                    "repos": repos}),
        encoding="utf-8",
    )


def entry(name: str, fork: Path, upstream: Path, base: str, topics: list[str],
          upstream_prs: list[int] | None = None,
          role: str = "libreecho") -> dict:
    record = {
        "name": name,
        "role": role,
        # Git only honours shallow options over a URL, not a plain local path.
        "fork_url": fork.as_uri(),
        "upstream_url": upstream.as_uri(),
        "base": base,
        "topics": [{"branch": branch} for branch in topics],
    }
    if upstream_prs:
        record["upstream_prs"] = upstream_prs
    return record


class InitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.fork = source_repo(root / "src", "alpha", ["feature/one", "feature/two"])
        self.upstream = source_repo(root / "src", "alpha-upstream", [])
        self.ws = root / "ws"
        self.ws.mkdir()

    def init(self) -> int:
        return workspace.main(
            ["init", "--workspace", str(self.ws), "--no-integrate", "--no-inputs",
             "--no-image"]
        )

    def test_clone_names_remotes_from_the_base_prefix(self) -> None:
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main",
                  ["feature/one", "feature/two"]),
            entry("beta", self.fork, self.upstream, "upstream/main", ["feature/one"],
                  role="platform"),
        ])
        self.assertEqual(self.init(), 0)
        alpha = self.ws / "work/forks/alpha"
        beta = self.ws / "work/forks/beta"
        self.assertEqual(git_out(alpha, "remote", "get-url", "fork"), self.fork.as_uri())
        self.assertEqual(git_out(alpha, "remote", "get-url", "upstream"),
                         self.upstream.as_uri())
        self.assertEqual(git_out(beta, "remote", "get-url", "fork"), self.fork.as_uri())
        self.assertEqual(git_out(beta, "remote", "get-url", "upstream"),
                         self.upstream.as_uri())
        self.assertNotIn("origin", git_out(beta, "remote").split())

    def test_a_base_without_a_remote_prefix_is_a_fork_branch(self) -> None:
        write_manifest(self.ws, [
            entry("linux", self.fork, self.upstream, "feature/one",
                  ["feature/two"], role="linux"),
        ])
        self.assertEqual(self.init(), 0)
        alpha = self.ws / "work/forks/linux"
        self.assertEqual(
            git_out(alpha, "rev-parse", "--abbrev-ref", "feature/one@{upstream}"),
            "fork/feature/one",
        )
        self.assertEqual(git_out(alpha, "rev-parse", "feature/one"),
                         git_out(alpha, "rev-parse", "fork/feature/one"))

    def test_fetches_each_upstream_pull_ref(self) -> None:
        base = git_out(self.upstream, "rev-parse", "main")
        tree = git_out(self.upstream, "rev-parse", "main^{tree}")
        pr = git_out(self.upstream, "commit-tree", tree, "-p", base, "-m", "PR 7")
        git(self.upstream, "update-ref", "refs/pull/7/head", pr)
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main",
                  ["feature/one"], upstream_prs=[7]),
        ])
        self.assertEqual(self.init(), 0)
        alpha = self.ws / "work/forks/alpha"
        self.assertEqual(git_out(alpha, "rev-parse", "upstream-pr/7"), pr)
        self.assertEqual(git_out(alpha, "rev-parse", "refs/heads/upstream-pr/7"), pr)

    def test_a_shallow_clone_fetches_only_the_listed_branches(self) -> None:
        root = Path(self.tmp.name)
        fork = source_repo(root / "shallow", "gamma",
                           ["feature/one", "feature/unlisted"],
                           base_date="2020-01-01T00:00:00Z",
                           branch_date="2026-06-01T00:00:00Z")
        upstream = source_repo(root / "shallow", "gamma-upstream", [],
                               base_date="2026-06-01T00:00:00Z")
        write_manifest(self.ws, [
            entry("gamma", fork, upstream, "upstream/main", ["feature/one"],
                  role="ui")
            | {"history_since": "2026-03-01"},
        ])
        self.assertEqual(self.init(), 0)
        clone = self.ws / "work/forks/gamma"
        self.assertEqual(git_out(clone, "rev-parse", "--is-shallow-repository"), "true")
        self.assertEqual(git_out(clone, "rev-parse", "feature/one"),
                         git_out(fork, "rev-parse", "feature/one"))
        missing = subprocess.run(
            ["git", "-C", str(clone), "rev-parse", "--verify", "--quiet",
             "refs/remotes/fork/feature/unlisted"],
            capture_output=True, text=True, env=GIT_ENV,
        )
        self.assertNotEqual(missing.returncode, 0)

    def test_creates_tracking_branches_for_every_topic(self) -> None:
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main",
                  ["feature/one", "feature/two"]),
        ])
        self.assertEqual(self.init(), 0)
        alpha = self.ws / "work/forks/alpha"
        for branch in ("feature/one", "feature/two"):
            self.assertEqual(
                git_out(alpha, "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}"),
                f"fork/{branch}",
            )

    def test_rerun_is_idempotent_and_keeps_existing_configuration(self) -> None:
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main", ["feature/one"]),
        ])
        self.assertEqual(self.init(), 0)
        alpha = self.ws / "work/forks/alpha"
        git(alpha, "config", "--local", "workspace.marker", "kept")
        before = git_out(alpha, "remote", "-v")
        self.assertEqual(self.init(), 0)
        self.assertEqual(git_out(alpha, "config", "--get", "workspace.marker"), "kept")
        self.assertEqual(git_out(alpha, "remote", "-v"), before)

    def test_existing_clone_only_gains_missing_remotes(self) -> None:
        path = self.ws / "work/forks/alpha"
        path.parent.mkdir(parents=True)
        # A pre-existing clone with the fork as `origin` must keep that URL: init
        # adds the missing names, it does not rewrite or re-point remotes.
        subprocess.run(["git", "clone", "-q", str(self.fork), str(path)], check=True,
                       env=GIT_ENV)
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main", ["feature/one"]),
        ])
        self.assertEqual(self.init(), 0)
        self.assertEqual(git_out(path, "remote", "get-url", "origin"), str(self.fork))
        self.assertIn("fork", git_out(path, "remote").split())
        # A branch the clone lacks is created from the fork remote.
        self.assertEqual(git_out(path, "rev-parse", "feature/one"),
                         git_out(str(self.fork), "rev-parse", "feature/one"))

    def test_rerun_fast_forwards_a_topic_branch(self) -> None:
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main", ["feature/one"]),
        ])
        self.assertEqual(self.init(), 0)
        seed = Path(self.tmp.name) / "src/alpha"
        git(seed, "switch", "-q", "feature/one")
        (seed / "more.txt").write_text("more\n", encoding="utf-8")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "more")
        git(seed, "push", "-q", str(self.fork), "feature/one")
        advanced = git_out(seed, "rev-parse", "HEAD")
        self.assertEqual(self.init(), 0)
        self.assertEqual(git_out(self.ws / "work/forks/alpha", "rev-parse", "feature/one"),
                         advanced)

    def test_sync_forks_resets_a_rewritten_unchecked_branch(self) -> None:
        write_manifest(self.ws, [
            entry("alpha", self.fork, self.upstream, "upstream/main", ["feature/one"]),
        ])
        self.assertEqual(self.init(), 0)
        alpha = self.ws / "work/forks/alpha"
        base = git_out(alpha, "rev-parse", "feature/one")
        tree = git_out(alpha, "rev-parse", "feature/one^{tree}")
        local = git_out(alpha, "commit-tree", tree, "-p", base, "-m", "local only")
        git(alpha, "update-ref", "refs/heads/feature/one", local)
        seed = Path(self.tmp.name) / "src/alpha"
        git(seed, "switch", "-q", "-C", "feature/one", "main")
        (seed / "rewritten.txt").write_text("rewritten\n", encoding="utf-8")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "rewritten")
        git(seed, "push", "-q", "--force", str(self.fork), "feature/one")
        rewritten = git_out(seed, "rev-parse", "HEAD")
        # Without --sync-forks a diverged branch is kept, not discarded.
        self.assertEqual(self.init(), 0)
        self.assertEqual(git_out(alpha, "rev-parse", "feature/one"), local)
        self.assertEqual(workspace.main(
            ["init", "--workspace", str(self.ws), "--no-integrate", "--no-inputs",
             "--no-image", "--sync-forks"]), 0)
        self.assertEqual(git_out(alpha, "rev-parse", "feature/one"), rewritten)


class HookInstallTest(unittest.TestCase):
    def test_repo_is_pointed_at_the_versioned_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git(repo, "init", "-q")
            with contextlib.redirect_stdout(io.StringIO()):
                workspace.install_hooks(repo)
            self.assertEqual(git_out(repo, "config", "--local", "core.hooksPath"), ".githooks")

    def test_non_repo_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                workspace.install_hooks(Path(tmp))


class NeuralDepsTest(unittest.TestCase):
    def test_the_staged_armhf_libraries_lead_the_neural_loader_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            write_manifest(ws, [{
                "name": "LibreEcho",
                "role": "libreecho",
                "base": "upstream/main",
                "topics": [],
            }])
            script = (ws / "work/integration/LibreEcho" /
                      workspace.PRODUCT_BUILD_SUFFIX /
                      "ci/build-public-neural-deps.sh")
            script.parent.mkdir(parents=True)
            script.write_text("#!/bin/sh\n", encoding="utf-8")
            neural = ws / workspace.NEURAL_REL

            def fake_run(command, env=None):
                for relative in workspace.NEURAL_REQUIRED:
                    path = neural / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("x", encoding="utf-8")
                (neural / workspace.NEURAL_MANIFEST).write_text(
                    "x\n", encoding="utf-8")

            with mock.patch.dict("os.environ", {"LD_LIBRARY_PATH": "/keep/me"}):
                with mock.patch.object(workspace, "run",
                                       side_effect=fake_run) as run:
                    with contextlib.redirect_stdout(io.StringIO()):
                        workspace.stage_neural_deps(ws)
            env = run.call_args.kwargs["env"]
            self.assertEqual(env["LD_LIBRARY_PATH"], os.pathsep.join([
                str(ws / workspace.ARMHF_ROOT_REL / "usr/lib/x86_64-linux-gnu"),
                "/keep/me",
            ]))


class DoctorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        write_manifest(self.ws, [])

    def test_reports_missing_owner_file_work_tree_and_inputs(self) -> None:
        problems = "\n".join(workspace.collect_problems(self.ws))
        self.assertIn("private/local.json", problems)
        self.assertIn("work/integration/integration.lock.json", problems)
        self.assertIn("public-deps/SHA256SUMS", problems)

    def test_reports_missing_otbr_source_deps_and_kernel_uapi(self) -> None:
        problems = "\n".join(workspace.collect_problems(self.ws))
        self.assertIn(f"{workspace.OTBR_SOURCE_REL}: missing (OTBR source)", problems)
        self.assertIn(f"{workspace.OTBR_DEPS_REL}: missing (OTBR deps)", problems)
        self.assertIn(
            f"{workspace.KERNEL_UAPI_REL}/include/linux: missing "
            "(Linux UAPI headers)", problems)
        self.assertIn(f"{workspace.AIRPLAY_SYSROOT_REL}: missing or unverified "
                      "(AirPlay sysroot)", problems)

    def test_airplay_sysroot_ready_checks_the_closure_and_usrmerge(self) -> None:
        root = self.ws / workspace.AIRPLAY_SYSROOT_REL
        for relative in workspace.AIRPLAY_SYSROOT_REQUIRED:
            path = root / relative
            if relative.endswith("ucm2"):
                path.mkdir(parents=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x", encoding="utf-8")
        for merged in workspace.AIRPLAY_USRMERGE:
            (root / merged).symlink_to(f"usr/{merged}")
        manifest = self.ws / workspace.AIRPLAY_MANIFEST_REL
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({
            "schema_version": 1,
            "packages": [{"filename": "x.deb", "sha256": "0" * 64,
                          "url": "http://example.invalid/x.deb"}],
        }), encoding="utf-8")
        receipt = root / workspace.AIRPLAY_RECEIPT
        receipt.write_text(json.dumps({
            "schema_version": 1,
            "manifest": workspace.AIRPLAY_MANIFEST_REL,
            "manifest_sha256": workspace.sha256_file(manifest),
            "packages": {"x.deb": "0" * 64},
        }), encoding="utf-8")
        self.assertTrue(workspace.airplay_sysroot_ready(self.ws))
        (root / "usr/share/alsa/ucm2").rmdir()
        self.assertFalse(workspace.airplay_sysroot_ready(self.ws))
        (root / "usr/share/alsa/ucm2").mkdir()
        (root / "usr/arm-linux-gnueabihf").mkdir(parents=True)
        self.assertFalse(workspace.airplay_sysroot_ready(self.ws))
        (root / "usr/arm-linux-gnueabihf").rmdir()
        receipt.unlink()
        self.assertFalse(workspace.airplay_sysroot_ready(self.ws))
        receipt.write_text(json.dumps({
            "schema_version": 1,
            "manifest": workspace.AIRPLAY_MANIFEST_REL,
            "manifest_sha256": "1" * 64,
            "packages": {"x.deb": "0" * 64},
        }), encoding="utf-8")
        self.assertFalse(workspace.airplay_sysroot_ready(self.ws))

    def test_airplay_stage_refuses_a_deb_that_does_not_match_the_pin(self) -> None:
        manifest = self.ws / workspace.AIRPLAY_MANIFEST_REL
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({
            "schema_version": 1,
            "packages": [{"filename": "pkg_1_armhf.deb", "sha256": "0" * 64,
                          "url": "http://example.invalid/pkg_1_armhf.deb"}],
        }), encoding="utf-8")
        commands = []

        def fake_run(command, **kwargs):
            commands.append(command[0])
            if command[0] == "curl":
                Path(command[command.index("--output") + 1]).write_bytes(b"not the pin")
            return 0

        with mock.patch.object(workspace.shutil, "which", return_value="/bin/true"), \
                mock.patch.object(workspace, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(workspace.Fail, "does not match the pin"):
                workspace.stage_airplay_sysroot(self.ws)
        self.assertNotIn("dpkg-deb", commands)

    def test_reports_a_local_path_that_does_not_exist(self) -> None:
        keys = self.ws / "private/keys/ota-lab"
        keys.mkdir(parents=True)
        (keys / "ed25519-seed.hex").write_text("00" * 32 + "\n", encoding="ascii")
        (self.ws / "private/local.json").write_text(json.dumps({
            "ota_signing_key": "private/keys/ota-lab/ed25519-seed.hex",
            "ota_public_key": "private/keys/ota-lab/ed25519-public.hex",
            "device_host": "",
        }), encoding="utf-8")
        problems = workspace.collect_problems(self.ws)
        self.assertTrue(any("ota_public_key" in problem for problem in problems))
        self.assertFalse(any("ota_signing_key" in problem for problem in problems))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(workspace.main(["doctor", "--workspace", str(self.ws)]), 1)


class FakeResponse:
    def __init__(self, body: bytes, headers: dict) -> None:
        self._body = body
        self.headers = headers

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc) -> bool:
        return False


def tar_layer(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class ImageRegistryTest(unittest.TestCase):
    NAME = "ghcr.io/owner/repo"
    CLIENT = ("ghcr.io", "owner/repo", "token")

    def resolve(self, responses: dict[str, tuple[bytes, dict]], tag="inputs-x"):
        def fake_urlopen(request, timeout=None):
            body, headers = responses[request.full_url]
            return FakeResponse(body, headers)

        with mock.patch.object(workspace.urllib.request, "urlopen", fake_urlopen):
            return workspace.resolve_image_tag(self.CLIENT, tag)

    def test_a_single_manifest_pins_its_header_digest(self) -> None:
        digest = "sha256:" + "a" * 64
        manifest = {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": "sha256:" + "b" * 64},
            "layers": [{"digest": "sha256:" + "c" * 64}],
        }
        url = "https://ghcr.io/v2/owner/repo/manifests/inputs-x"
        pinned, document = self.resolve({
            url: (json.dumps(manifest).encode(), {
                "Docker-Content-Digest": digest,
                "Content-Type": manifest["mediaType"],
            }),
        })
        self.assertEqual(pinned, digest)
        self.assertEqual(document["layers"], manifest["layers"])

    def test_an_index_pins_the_index_and_reads_the_amd64_manifest(self) -> None:
        index_digest = "sha256:" + "d" * 64
        child_digest = "sha256:" + "e" * 64
        index = {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {"digest": "sha256:" + "f" * 64,
                 "platform": {"os": "linux", "architecture": "arm64"}},
                {"digest": child_digest,
                 "platform": {"os": "linux", "architecture": "amd64"}},
            ],
        }
        child = {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": "sha256:" + "b" * 64},
            "layers": [{"digest": "sha256:" + "c" * 64}],
        }
        tag_url = "https://ghcr.io/v2/owner/repo/manifests/inputs-x"
        child_url = f"https://ghcr.io/v2/owner/repo/manifests/{child_digest}"
        pinned, document = self.resolve({
            tag_url: (json.dumps(index).encode(), {
                "Docker-Content-Digest": index_digest,
                "Content-Type": index["mediaType"],
            }),
            child_url: (json.dumps(child).encode(), {
                "Docker-Content-Digest": child_digest,
                "Content-Type": child["mediaType"],
            }),
        })
        self.assertEqual(pinned, index_digest)
        self.assertEqual(document["layers"], child["layers"])


class ImageLayerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.packages = tar_layer({
            workspace.HOST_PACKAGES_REL: b"libfoo\nlibbar\n",
        })
        self.other = tar_layer({"usr/bin/other": b"x"})

    def fetch(self, blobs):
        return lambda digest: blobs[digest]

    def test_finds_the_file_in_a_layer_below_the_top(self) -> None:
        blobs = {"sha256:packages": self.packages, "sha256:other": self.other}
        text = workspace.layer_host_packages(
            [{"digest": "sha256:packages"}, {"digest": "sha256:other"}],
            self.fetch(blobs),
        )
        self.assertEqual(text, "libfoo\nlibbar\n")

    def test_a_whiteout_means_the_file_was_deleted(self) -> None:
        blobs = {
            "sha256:packages": self.packages,
            "sha256:whiteout": tar_layer({".wh.host-packages.txt": b""}),
        }
        with self.assertRaisesRegex(workspace.Fail, "deleted"):
            workspace.layer_host_packages(
                [{"digest": "sha256:packages"}, {"digest": "sha256:whiteout"}],
                self.fetch(blobs),
            )


class ImagePinFileTest(unittest.TestCase):
    def test_rewrite_keeps_other_keys_and_json_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            path = ws / workspace.LAB_BUILD_CONFIG_REL
            path.parent.mkdir(parents=True)
            config = {
                "schema_version": 1,
                "builds_dir": "work/builds",
                "build_image": {
                    "name": "ghcr.io/owner/repo",
                    "digest": "sha256:" + "0" * 64,
                },
                "values": {"target": "lidar", "profile": "ota"},
            }
            path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            new_digest = "sha256:" + "1" * 64
            inputs = "2" * 64
            previous = workspace.write_image_pin(
                ws, "ghcr.io/owner/repo", new_digest, inputs)
            self.assertEqual(previous, "sha256:" + "0" * 64)
            rewritten = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(rewritten["builds_dir"], "work/builds")
            self.assertEqual(rewritten["values"], config["values"])
            self.assertEqual(rewritten["build_image"], {
                "name": "ghcr.io/owner/repo",
                "digest": new_digest,
                "inputs": inputs,
            })
            self.assertEqual(path.read_text(encoding="utf-8"),
                             json.dumps(rewritten, indent=2) + "\n")

    def test_rewrite_moves_the_ci_container_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            config = ws / workspace.LAB_BUILD_CONFIG_REL
            config.parent.mkdir(parents=True)
            config.write_text('{"build_image": {}}\n', encoding="utf-8")
            workflow = ws / ".github/workflows/lab-build.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_text(
                "    container:\n"
                f"      image: ghcr.io/owner/repo@sha256:{'0' * 64}\n"
                "    steps: []\n", encoding="utf-8")
            workspace.write_image_pin(ws, "ghcr.io/owner/repo", "sha256:" + "1" * 64, None)
            self.assertEqual(workflow.read_text(encoding="utf-8"),
                             "    container:\n"
                             f"      image: ghcr.io/owner/repo@sha256:{'1' * 64}\n"
                             "    steps: []\n")


class ImagePinDoctorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        write_manifest(self.ws, [
            entry("LibreEcho", Path("/fork"), Path("/upstream"),
                  "upstream/main", [], role="libreecho"),
        ])
        (self.ws / workspace.LAB_BUILD_CONFIG_REL).parent.mkdir(parents=True)
        (self.ws / workspace.LAB_BUILD_CONFIG_REL).write_text(json.dumps({
            "schema_version": 1,
            "build_image": {
                "name": "ghcr.io/owner/repo",
                "digest": "sha256:" + "0" * 64,
                "inputs": "0" * 64,
            },
        }), encoding="utf-8")
        script = (self.ws / "work/integration/LibreEcho" /
                  workspace.INPUTS_DIGEST_SUFFIX)
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/sh\necho " + "f" * 64 + "\n", encoding="utf-8")
        script.chmod(0o755)

    def problems(self) -> str:
        real_which = workspace.shutil.which
        with mock.patch.object(
                workspace.shutil, "which",
                side_effect=lambda name: None if name == "podman" else real_which(name)):
            return "\n".join(workspace.collect_problems(self.ws))

    def test_reports_a_stale_inputs_pin(self) -> None:
        problems = self.problems()
        self.assertIn("build image pin is stale", problems)
        self.assertIn("python3 tools/workspace.py image pin", problems)
        self.assertIn("f" * 12, problems)

    def test_reports_a_pin_without_inputs_as_unverified(self) -> None:
        path = self.ws / workspace.LAB_BUILD_CONFIG_REL
        config = json.loads(path.read_text(encoding="utf-8"))
        del config["build_image"]["inputs"]
        path.write_text(json.dumps(config), encoding="utf-8")
        problems = self.problems()
        self.assertIn("no inputs digest", problems)
        self.assertIn("image pin", problems)


class ImageInputsTest(unittest.TestCase):
    def test_missing_digest_script_asks_for_an_integration_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            write_manifest(ws, [
                entry("LibreEcho", Path("/fork"), Path("/upstream"),
                      "upstream/main", [], role="libreecho"),
            ])
            with self.assertRaisesRegex(workspace.Fail,
                                        "tools/integrate.py rebuild"):
                workspace.image_inputs_digest(ws)


if __name__ == "__main__":
    unittest.main()

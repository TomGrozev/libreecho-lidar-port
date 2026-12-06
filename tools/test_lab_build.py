#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for tools/lab_build.py. Run with python3 tools/check.py."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import lab_build
import test_lab_release as release_fixtures

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
HEADS = {
    'LibreEcho': 'a' * 40,
    'LibreEcho-Platform': 'b' * 40,
    'LibreEcho-Linux': 'c' * 40,
    'LibreEcho-UI': 'd' * 40,
    'LibreEcho-Installer-Web': 'e' * 40,
}


def manifest_doc(extra_repos=()) -> dict:
    """A schema-2 manifest fixture matching HEADS."""
    repos = [
        {'name': name, 'role': role, 'base': 'main', 'in_ota': in_ota,
         'topics': []}
        for name, role, in_ota in (
            ('LibreEcho-Platform', 'platform', True),
            ('LibreEcho-UI', 'ui', True),
            ('LibreEcho-Linux', 'linux', True),
            ('LibreEcho', 'libreecho', True),
            *extra_repos,
        )
    ]
    return {'schema_version': 2, 'history_since': '2026-08-01', 'repos': repos}

# The sandbox git shim asks a grant server for every commit; tests run real git
# with signing pinned off, so drop the shim from PATH for child processes.
GIT_ENV = dict(
    os.environ,
    PATH=':'.join(part for part in os.environ.get('PATH', '').split(':')
                  if 'git-bot-identity' not in part),
    GIT_CONFIG_COUNT='3',
    GIT_CONFIG_KEY_0='commit.gpgsign', GIT_CONFIG_VALUE_0='false',
    GIT_CONFIG_KEY_1='user.name', GIT_CONFIG_VALUE_1='Test',
    GIT_CONFIG_KEY_2='user.email', GIT_CONFIG_VALUE_2='test@example.invalid',
)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FakeSource:
    def __init__(self, path: Path):
        self.path = path
        self.role = 'test'
        self.name = path.name
        self.entry = {'integration_path': str(path)}
        self.head = 'f' * 40
        self.dirty: list[str] = []

    def record(self) -> dict:
        return {'role': self.role, 'integration_path': str(self.path),
                'head': self.head, 'dirty': self.dirty}


class FakeLog:
    def __init__(self) -> None:
        self.runs: list[tuple[list[str], Path | None, dict | None]] = []
        self.handle = None

    def write(self, text: str) -> None:
        if self.handle is not None:
            self.handle.write(text)
            self.handle.flush()

    def line(self, kind: str, text: str) -> None:
        self.write(f'{kind} {text}\n')

    def phase(self, title: str) -> None:
        self.write(f'\n== {title}\n')

    def run(self, cmd, cwd=None, env=None, step_log=None) -> int:
        self.runs.append(([str(item) for item in cmd], cwd, env))
        if step_log:
            Path(step_log).write_text(
                'building\nrun=' + str(env['_FAKE_RUN']) + '\n', encoding='utf-8')
        return 0

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()


class ReleaseTagTest(unittest.TestCase):
    def setUp(self) -> None:
        self.lab_build = lab_build

    def lock(self) -> dict:
        return {'repos': {name: {'head': head} for name, head in HEADS.items()}}

    def test_tag_shape_and_product_commit(self) -> None:
        tag = self.lab_build.release_tag(self.lock(), '0.2.46', manifest_doc())
        self.assertRegex(tag, r'^radar-puffin-build-[0-9a-f]{7}-'
                              r'[0-9a-f]{16}-[0-9a-f]{16}$')
        self.assertTrue(tag.startswith('radar-puffin-build-' + 'a' * 7))

    def test_tag_changes_with_version_and_source_set(self) -> None:
        first = self.lab_build.release_tag(self.lock(), '0.2.46', manifest_doc())
        self.assertNotEqual(
            first, self.lab_build.release_tag(self.lock(), '0.2.47', manifest_doc()))
        changed = self.lock()
        changed['repos']['LibreEcho-UI']['head'] = '9' * 40
        self.assertNotEqual(
            first, self.lab_build.release_tag(changed, '0.2.46', manifest_doc()))

    def test_tag_requires_every_build_source(self) -> None:
        lock = self.lock()
        del lock['repos']['LibreEcho-Linux']
        with self.assertRaisesRegex(self.lab_build.Fail, 'LibreEcho-Linux'):
            self.lab_build.release_tag(lock, '0.2.46', manifest_doc())


class NextVersionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.builds = self.root / 'builds'
        self.builds.mkdir()

    def test_highest_build_plus_one_patch(self) -> None:
        for name in ('v0.2.9', 'v0.2.45', 'cache', 'v0.1.99'):
            (self.builds / name).mkdir()
        self.assertEqual(self.lab_build.next_version(self.builds), '0.2.46')

    def test_failed_attempts_do_not_advance_the_version(self) -> None:
        for name in ('v0.2.68', '20261128-110926-v0.2.69-052979deac517e07',
                     '20261128-205033-v0.2.70-ba4063d23416b89e'):
            (self.builds / name).mkdir()
        self.assertEqual(self.lab_build.next_version(self.builds), '0.2.69')

    def test_empty_builds_dir_needs_an_explicit_version(self) -> None:
        with self.assertRaisesRegex(self.lab_build.Fail, '--version'):
            self.lab_build.next_version(self.builds)

    def test_other_directories_are_not_scanned(self) -> None:
        (self.root / 'elsewhere/v9.9.9').mkdir(parents=True)
        with self.assertRaises(self.lab_build.Fail):
            self.lab_build.next_version(self.builds)


class SourceAttemptTest(unittest.TestCase):
    """A failed attempt is skipped; a successful build of the same sources reused."""

    SID = 'a' * 16

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.builds = Path(self.temporary.name) / 'builds'
        self.builds.mkdir()

    def make_attempt(self, name: str, intact: bool, sid: str | None = None) -> Path:
        attempt = self.builds / name
        attempt.mkdir()
        output = attempt / 'run/boot.img'
        output.parent.mkdir()
        output.write_bytes(b'boot')
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        if not intact:
            digest = '0' * 64
        write_json(attempt / 'provenance.json', {
            'source_id': sid or self.SID,
            'outputs': {'run/boot.img': digest},
        })
        (attempt / 'SHA256SUMS').write_text('', encoding='utf-8')
        return attempt

    def test_failed_attempt_is_skipped(self) -> None:
        failed = self.make_attempt(f'20260101-000000-v0.2.99-{self.SID}', False)
        good = self.make_attempt(f'20260102-000000-v0.2.99-{self.SID}', True)
        self.assertEqual(self.lab_build.source_attempt(self.builds, self.SID), good)
        self.assertNotEqual(failed, good)

    def test_nothing_is_reused_without_a_matching_source_id(self) -> None:
        self.make_attempt('20260102-000000-v0.2.99-' + 'b' * 16, True, 'b' * 16)
        self.assertIsNone(self.lab_build.source_attempt(self.builds, self.SID))


class LocalConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.local = self.root / 'private/local.json'
        self.patch = mock.patch.object(self.lab_build, 'ROOT', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_missing_file_points_at_keygen(self) -> None:
        with self.assertRaisesRegex(self.lab_build.Fail, 'workspace.py keygen'):
            self.lab_build.load_local()

    def test_missing_owner_entry_points_at_doctor(self) -> None:
        write_json(self.local, {'ota_signing_key': 'k', 'ota_public_key': ''})
        with self.assertRaisesRegex(self.lab_build.Fail, 'ota_public_key.*doctor'):
            self.lab_build.load_local()

    def test_complete_file_resolves_workspace_relative_paths(self) -> None:
        (self.root / 'private').mkdir()
        for name in ('seed.hex', 'public.hex'):
            (self.root / 'private' / name).write_text(name, encoding='utf-8')
        write_json(self.local, {
            'ota_signing_key': 'private/seed.hex',
            'ota_public_key': 'private/public.hex',
            'device_host': 'lidar.local:5555',
        })
        local = self.lab_build.load_local()
        self.assertEqual(local['ota_signing_key'], self.root / 'private/seed.hex')
        self.assertEqual(local['device_host'], 'lidar.local:5555')

    def test_deploy_reads_device_host_without_owner_files(self) -> None:
        write_json(self.local, {'device_host': 'lidar.local:5555'})
        local = self.lab_build.load_local(require_owner_inputs=False)
        self.assertEqual(local['device_host'], 'lidar.local:5555')


class ProductEnvTest(unittest.TestCase):
    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.signing = root / 'seed.hex'
        self.public = root / 'public.hex'
        for path, data in ((self.signing, b'seed'),
                           (self.public, b'public')):
            path.write_bytes(data)
        self.local = {'ota_signing_key': self.signing,
                      'ota_public_key': self.public, 'device_host': ''}
        self.sources = {role: FakeSource(self.lab_build.ROOT / 'work/integration' / name)
                        for role, name in (('platform', 'LibreEcho-Platform'),
                                           ('linux', 'LibreEcho-Linux'),
                                           ('ui', 'LibreEcho-UI'),
                                           ('libreecho', 'LibreEcho'))}

    def test_local_and_work_paths_map_to_the_product_contract(self) -> None:
        env = self.lab_build.product_env(self.local, '0.2.46',
                                         'radar-puffin-build-test', self.sources,
                                         Path('/tmp/venv/bin/python'), None)
        self.assertEqual(env['LIBREECHO_OTA_SIGNING_KEY'], str(self.signing))
        self.assertEqual(env['LIBREECHO_OTA_PUBLIC_KEY'], str(self.public))
        self.assertEqual(env['LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256'],
                         sha256(self.public))
        self.assertEqual(env['LIBREECHO_BUILD_ROOT'],
                         str(self.lab_build.ROOT / 'work/product-build'))
        self.assertEqual(env['LIBREECHO_KERNEL_OUT'],
                         str(self.lab_build.ROOT / 'work/product-build/kernel'))
        self.assertEqual(env['LIBREECHO_INPUTS_ROOT'],
                         str(self.lab_build.ROOT / 'work/inputs/public-deps'))
        self.assertEqual(env['LIBREECHO_TOOLING_SRC'], str(self.sources['platform'].path))
        self.assertEqual(env['LIBREECHO_KERNEL_SRC'], str(self.sources['linux'].path))
        self.assertEqual(env['LIBREECHO_UI_SRC'], str(self.sources['ui'].path))
        self.assertEqual(env['LIBREECHO_PRODUCT_SRC'],
                         str(self.sources['libreecho'].path))
        self.assertEqual(env['LIBREECHO_OTA_RELEASE'], '0.2.46')
        self.assertEqual(env['LIBREECHO_TARGET_RELEASE_TAG'],
                         'radar-puffin-build-test')
        self.assertEqual(env['LIBREECHO_OTA_FORMAT'], 'v3')
        self.assertNotIn('PYTHONPATH', env)

    def test_the_staged_toolchain_libraries_lead_the_loader_path(self) -> None:
        with mock.patch.dict('os.environ', {'LD_LIBRARY_PATH': '/keep/me'},
                             clear=True):
            env = self.lab_build.product_env(self.local, '0.2.46',
                                             'radar-puffin-build-test', self.sources,
                                             Path('/tmp/venv/bin/python'), None)
        self.assertEqual(env['LD_LIBRARY_PATH'], os.pathsep.join([
            str(self.lab_build.ROOT /
                'work/inputs/armhf-root/usr/lib/x86_64-linux-gnu'),
            str(self.lab_build.ROOT /
                'work/inputs/aarch64-root/usr/lib/x86_64-linux-gnu'),
            str(self.lab_build.ROOT /
                'work/inputs/public-deps/host-tools/lib'),
            '/keep/me',
        ]))

    def test_the_gate_wheel_closure_leads_pythonpath(self) -> None:
        gate = self.lab_build.ROOT / 'work/product-build/ota-gate-python'
        with mock.patch.dict('os.environ', {'PYTHONPATH': '/keep/me'}, clear=True):
            env = self.lab_build.product_env(self.local, '0.2.46',
                                             'radar-puffin-build-test', self.sources,
                                             Path('/tmp/venv/bin/python'), gate)
        self.assertEqual(env['PYTHONPATH'], f'{gate}:/keep/me')


class ContainerTest(unittest.TestCase):
    """The build re-execs inside the pinned image unless told otherwise."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.root = Path('/workspace/libreecho')

    def test_podman_argv_runs_the_build_inside_the_workspace(self) -> None:
        with mock.patch.dict('os.environ', {}, clear=True):
            argv = self.lab_build.container_argv(
                ('podman', '/usr/bin/podman'), self.root, 'libreecho-build',
                1000, 1000, ['--version', '0.2.99'])
        self.assertEqual(argv[:3], ['/usr/bin/podman', 'run', '--rm'])
        self.assertIn('--userns=keep-id', argv)
        self.assertIn('--network=host', argv)
        self.assertIn(f'{self.root}:{self.root}:Z', argv)
        self.assertIn('LIBREECHO_CONTAINER=1', argv)
        self.assertIn('HOME=/home/builder', argv)
        self.assertEqual(argv[argv.index('-w') + 1], str(self.root))
        self.assertEqual(argv[-4:], ['python3',
                                     str(self.root / 'tools/lab_build.py'),
                                     '--version', '0.2.99'])

    def test_docker_argv_maps_the_host_user_instead_of_userns(self) -> None:
        with mock.patch.dict('os.environ', {}, clear=True):
            argv = self.lab_build.container_argv(
                ('docker', '/usr/bin/docker'), self.root, 'libreecho-build',
                1000, 1000, [])
        self.assertEqual(argv[argv.index('--user') + 1], '1000:1000')
        self.assertNotIn('--userns=keep-id', argv)
        self.assertIn('HOME=/tmp', argv)
        self.assertEqual(argv[-2:], ['python3',
                                     str(self.root / 'tools/lab_build.py')])

    def test_image_name_from_environment(self) -> None:
        with mock.patch.dict('os.environ',
                             {'LIBREECHO_BUILD_IMAGE': 'lab-image'}, clear=True):
            self.assertEqual(self.lab_build.container_image(), 'lab-image')

    def test_image_pin_uses_the_digest_or_the_local_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json(root / 'tools/lab-build.json', {
                'schema_version': 1,
                'build_image': {'name': 'ghcr.io/x/build', 'digest': 'sha256:abc'},
            })
            with mock.patch.object(self.lab_build, 'ROOT', root), \
                    mock.patch.dict('os.environ', {}, clear=True):
                self.assertEqual(self.lab_build.container_image(),
                                 'ghcr.io/x/build@sha256:abc')
            write_json(root / 'tools/lab-build.json', {
                'schema_version': 1,
                'build_image': {'name': 'ghcr.io/x/build', 'digest': None},
            })
            with mock.patch.object(self.lab_build, 'ROOT', root), \
                    mock.patch.dict('os.environ', {}, clear=True):
                self.assertEqual(self.lab_build.container_image(),
                                 self.lab_build.LOCAL_IMAGE)

    def test_host_libreecho_variables_are_forwarded_by_name(self) -> None:
        with mock.patch.dict('os.environ',
                             {'LIBREECHO_BUILD_IMAGE': 'lab-image',
                              'LIBREECHO_EXTRA': 'value'}, clear=True):
            argv = self.lab_build.container_argv(
                ('podman', '/usr/bin/podman'), self.root, 'lab-image', 1000, 1000, [])
        names = [argv[index + 1] for index, item in enumerate(argv) if item == '-e']
        self.assertIn('LIBREECHO_EXTRA', names)
        self.assertIn('LIBREECHO_BUILD_IMAGE', names)
        self.assertEqual(names.count('LIBREECHO_CONTAINER=1'), 1)

    def test_build_lock_refuses_a_concurrent_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / 'work/builds/.build.lock'
            with mock.patch.object(self.lab_build, 'ROOT', Path(tmp)), \
                    mock.patch.dict('os.environ', {}, clear=True):
                handle = self.lab_build.open_build_lock()
                try:
                    self.assertEqual(lock.read_text().strip(), str(os.getpid()))
                    with self.assertRaises(self.lab_build.Fail) as caught:
                        self.lab_build.open_build_lock()
                    self.assertIn('another lab build', str(caught.exception))
                finally:
                    self.lab_build.close_build_lock(handle)

    def test_build_lock_is_released_by_closing_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.lab_build, 'ROOT', Path(tmp)), \
                    mock.patch.dict('os.environ', {}, clear=True):
                handle = self.lab_build.open_build_lock()
                self.lab_build.close_build_lock(handle)
                # A dead owner's lock is gone with its file handle, so the
                # next build takes it over without waiting.
                again = self.lab_build.open_build_lock()
                self.lab_build.close_build_lock(again)

    def test_mbedtls_venv_is_staged_under_the_build_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / 'work/product-build/mbedtls-build-venv'
            calls = []
            stage = mock.Mock(side_effect=lambda path, wheels: calls.append(
                (path, wheels)))
            with mock.patch.object(self.lab_build, 'ROOT', root), \
                    mock.patch.object(self.lab_build.workspace,
                                      'stage_mbedtls_venv', stage):
                python = self.lab_build.ensure_mbedtls_venv()
        self.assertEqual(python, venv / 'bin/python')
        self.assertEqual(calls, [(venv, root / 'work/inputs/public-deps/python-wheels')])

    def test_cross_tool_preflight_names_the_missing_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / 'work/inputs/toolchain/usr/bin/armv7-alpine-linux-musleabihf-ar'
            tool.parent.mkdir(parents=True)
            tool.write_text('')
            failed = subprocess.CompletedProcess(
                [str(tool)], 127, '',
                'libfl.so.2: cannot open shared object file: No such file\n')
            with mock.patch.object(self.lab_build, 'ROOT', Path(tmp)), \
                    mock.patch.object(self.lab_build.subprocess, 'run',
                                      return_value=failed):
                with self.assertRaises(self.lab_build.Fail) as caught:
                    self.lab_build.check_cross_tools()
        self.assertIn('libfl.so.2', str(caught.exception))
        self.assertIn('libfl2', str(caught.exception))

    def test_cross_tool_preflight_skips_unstaged_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(self.lab_build, 'ROOT', Path(tmp)):
            self.lab_build.check_cross_tools()

    def test_reexec_passes_the_subcommand_first(self) -> None:
        args = SimpleNamespace(version='0.2.99', no_integrate=True, lock=None)
        self.assertEqual(self.lab_build.build_script_args(args),
                         ['build', '--version', '0.2.99', '--no-integrate'])

    def test_integration_merges_use_a_neutral_identity(self) -> None:
        with mock.patch.dict('os.environ', {}, clear=True):
            identity = self.lab_build.container_git_identity()
            argv = self.lab_build.container_argv(
                ('podman', '/usr/bin/podman'), self.root, 'libreecho-build',
                1000, 1000, [], identity)
        passed = [argv[index + 1] for index, item in enumerate(argv) if item == '-e']
        self.assertIn('GIT_AUTHOR_NAME=LibreEcho build', passed)
        self.assertIn('GIT_COMMITTER_EMAIL=build@libreecho.invalid', passed)
        self.assertNotIn('GIT_AUTHOR_NAME=Tom Grozev', passed)

    def test_ssh_remotes_are_rewritten_for_credential_free_fetch(self) -> None:
        with mock.patch.dict('os.environ', {}, clear=True):
            argv = self.lab_build.container_argv(
                ('podman', '/usr/bin/podman'), self.root, 'libreecho-build',
                1000, 1000, [])
        passed = [argv[index + 1] for index, item in enumerate(argv) if item == '-e']
        self.assertIn('GIT_CONFIG_KEY_0=url.https://github.com/.insteadOf', passed)
        self.assertIn('GIT_CONFIG_VALUE_0=git@github.com:', passed)
        self.assertIn('GIT_CONFIG_COUNT=1', passed)

    def test_guard_does_not_reexec_inside_the_container(self) -> None:
        with mock.patch.dict('os.environ', {'LIBREECHO_CONTAINER': '1'}, clear=True):
            self.assertFalse(self.lab_build.container_enabled(
                SimpleNamespace(no_container=False)))

    def test_guard_reexecs_on_the_host_unless_disabled(self) -> None:
        with mock.patch.dict('os.environ', {}, clear=True):
            self.assertTrue(self.lab_build.container_enabled(
                SimpleNamespace(no_container=False)))
            self.assertFalse(self.lab_build.container_enabled(
                SimpleNamespace(no_container=True)))


class PruneAttemptsTest(unittest.TestCase):
    """prune_plan keeps recent builds and live staging trees only."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.builds = Path(self.temporary.name)
        self.lab_build = lab_build

    def attempt(self, stamp: str, sid: str = '0' * 16) -> Path:
        path = self.builds / f'{stamp}-v0.2.1-{sid}'
        path.mkdir()
        return path

    def prune(self, keep: int = lab_build.ATTEMPT_KEEP,
              current: Path | None = None) -> list[Path]:
        return [path for path, _size in self.lab_build.remove_paths(
            self.lab_build.prune_plan(self.builds, current=current, keep=keep))]

    def test_keeps_the_newest_attempts(self) -> None:
        attempts = [self.attempt(f'2026112{index}-000000', f'{index:016x}')
                    for index in range(1, 8)]
        self.prune(keep=5)
        self.assertEqual(sorted(path.name for path in self.builds.iterdir()),
                         sorted(path.name for path in attempts[-5:]))

    def test_current_attempt_survives_even_when_old(self) -> None:
        oldest = self.attempt('20261120-000000', '0' * 16)
        for index in range(1, 7):
            self.attempt(f'2026112{index}-000000', f'{index:016x}')
        self.prune(keep=2, current=oldest)
        self.assertTrue(oldest.is_dir())

    def test_live_staging_tree_is_kept_and_dead_one_removed(self) -> None:
        live = self.builds / f'.staging-{os.getpid()}'
        live.mkdir()
        proc = subprocess.Popen(['true'])
        proc.wait()
        dead = self.builds / f'.staging-{proc.pid}'
        dead.mkdir()
        superseded = self.builds / 'v0.2.1.superseded-20261120'
        superseded.mkdir()
        self.prune(keep=5)
        self.assertTrue(live.is_dir())
        self.assertFalse(dead.exists())
        self.assertFalse(superseded.exists())

    def test_current_build_and_marker_files_are_untouched(self) -> None:
        current = self.builds / 'v0.2.1'
        current.mkdir()
        for index in range(1, 4):
            self.attempt(f'2026112{index}-000000', f'{index:016x}')
        lock = self.builds / '.build.lock'
        lock.write_text('lock\n', encoding='utf-8')
        last = self.builds / '.last-build'
        last.write_text('work/builds/v0.2.1\n', encoding='utf-8')
        self.prune(keep=1, current=current)
        self.assertTrue(current.is_dir())
        self.assertEqual(lock.read_text(encoding='utf-8'), 'lock\n')
        self.assertEqual(last.read_text(encoding='utf-8'), 'work/builds/v0.2.1\n')

    def test_keeps_the_newest_promoted_builds_and_the_last_build_target(self) -> None:
        builds = [self.builds / f'v0.2.{patch}' for patch in range(1, 7)]
        for build in builds:
            build.mkdir()
        (self.builds / '.last-build').write_text(
            f'{builds[0]}\n', encoding='utf-8')
        removed = self.prune()
        self.assertEqual(sorted(path.name for path in removed),
                         ['v0.2.2', 'v0.2.3'])
        self.assertTrue(builds[0].is_dir())
        self.assertEqual(sorted(path.name for path in self.builds.iterdir()
                                if path.name.startswith('v')),
                         ['v0.2.1', 'v0.2.4', 'v0.2.5', 'v0.2.6'])


class ProductRunPruneTest(unittest.TestCase):
    """Failed product runs beyond the newest five under out/runs are deleted."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        patcher = mock.patch.object(self.lab_build, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runs = self.root / 'work/product-build/out/runs'
        self.runs.mkdir(parents=True)

    def make_run(self, index: int) -> Path:
        path = self.runs / f'run-{index}'
        path.mkdir()
        stamp = 1_700_000_000_000_000_000 + index * 1_000_000
        os.utime(path, ns=(stamp, stamp))
        return path

    def test_only_the_newest_five_runs_remain(self) -> None:
        runs = [self.make_run(index) for index in range(1, 9)]
        plan = self.lab_build.product_runs_plan()
        self.assertEqual(plan, runs[:3])
        self.lab_build.remove_paths(plan)
        self.assertEqual(sorted(path.name for path in self.runs.iterdir()),
                         ['run-4', 'run-5', 'run-6', 'run-7', 'run-8'])


class CollectRunTest(unittest.TestCase):
    """A successful product run is moved into the build, not copied."""

    def test_run_is_moved_into_the_build_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = root / 'out/runs/run-1'
            run.mkdir(parents=True)
            (run / 'boot.img').write_bytes(b'boot')
            build = root / 'build'
            build.mkdir()
            destination = lab_build.collect_run(run, build)
            self.assertEqual(destination, build / 'run')
            self.assertFalse(run.exists())
            self.assertEqual((destination / 'boot.img').read_bytes(), b'boot')


class HardlinkDuplicatesTest(unittest.TestCase):
    """Recorded duplicate files share one inode; a lying digest links nothing."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.builds = Path(self.temporary.name)

    def build(self, name: str, rel: str, data: bytes,
              digest: str | None = None) -> Path:
        root = self.builds / name
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        write_json(root / 'provenance.json',
                   {'outputs': {rel: digest or sha256(path)}})
        return path

    def test_identical_bytes_end_on_one_inode(self) -> None:
        newest = self.build('v0.2.2', 'run/boot.img', b'same')
        older = self.build('v0.2.1', 'run/boot.img', b'same')
        saved, linked = self.lab_build.hardlink_duplicates(self.builds, apply=True)
        self.assertEqual((saved, linked), (4, 1))
        self.assertEqual(os.stat(newest).st_ino, os.stat(older).st_ino)
        # Idempotent: the pair already shares an inode.
        self.assertEqual(self.lab_build.hardlink_duplicates(self.builds, apply=True),
                         (0, 0))

    def test_matching_recorded_digest_with_different_bytes_is_not_linked(self) -> None:
        canonical = self.build('v0.2.2', 'run/boot.img', b'same')
        different = self.build('v0.2.1', 'run/boot.img', b'diff',
                               digest=sha256(canonical))
        saved, linked = self.lab_build.hardlink_duplicates(self.builds, apply=True)
        self.assertEqual((saved, linked), (0, 0))
        self.assertNotEqual(os.stat(canonical).st_ino,
                            os.stat(different).st_ino)
        self.assertEqual(different.read_bytes(), b'diff')


class PruneCommandTest(unittest.TestCase):
    """`prune` without --apply lists the redundant paths and deletes nothing."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        patcher = mock.patch.object(self.lab_build, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        inputs = mock.patch.object(self.lab_build.workspace, 'prune_inputs',
                                   return_value=[])
        inputs.start()
        self.addCleanup(inputs.stop)
        write_json(self.root / 'tools/lab-build.json',
                   {'schema_version': 1, 'builds_dir': 'work/builds'})
        self.builds = self.root / 'work/builds'
        self.builds.mkdir(parents=True)
        self.old = self.builds / 'v0.2.1'
        for patch in range(1, 5):
            build = self.builds / f'v0.2.{patch}'
            build.mkdir()
            (build / 'boot.img').write_bytes(b'x' * patch)

    def test_dry_run_removes_nothing(self) -> None:
        stdout = io.StringIO()
        with mock.patch('sys.stdout', stdout):
            self.assertEqual(
                self.lab_build.cmd_prune(SimpleNamespace(apply=False)), 0)
        self.assertTrue(self.old.is_dir())
        self.assertIn('would remove', stdout.getvalue())
        self.assertIn('would be freed', stdout.getvalue())

    def test_apply_removes_the_old_promoted_build(self) -> None:
        self.assertEqual(
            self.lab_build.cmd_prune(SimpleNamespace(apply=True)), 0)
        self.assertFalse(self.old.exists())
        self.assertTrue((self.builds / 'v0.2.4').is_dir())


class BuildCommandTest(unittest.TestCase):
    """cmd_build hands build.sh the mapped local.json and work/ environment."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        # The host steps read work/inputs, which only a real workspace has;
        # CI checks out the bare port repo.
        overlay = mock.patch.multiple(
            self.lab_build,
            ROOT=self.root,
            ensure_mbedtls_venv=mock.Mock(return_value=Path('/venv/bin/python')),
            ensure_ota_gate_python=mock.Mock(return_value=Path('/gate/bin/python')),
            check_cross_tools=mock.Mock(),
        )
        overlay.start()
        self.addCleanup(overlay.stop)
        qemu = mock.patch.object(self.lab_build.workspace, 'stage_qemu_arm',
                                 return_value=Path('/qemu/bin'))
        qemu.start()
        self.addCleanup(qemu.stop)

        self.product = self.root / 'work/integration/LibreEcho'
        (self.product / 'build').mkdir(parents=True)
        (self.product / 'build/build.sh').write_text('#!/bin/sh\n', encoding='utf-8')
        # The release test's stub product modules let cmd_build run the real
        # lab_release.assemble, so the source-key contract is exercised.
        ci = self.product / 'build/ci'
        ci.mkdir(parents=True)
        (self.product / 'tools').mkdir()
        (self.product / 'release').mkdir()
        (ci / 'prepare-dev-release.py').write_text(
            release_fixtures.PREPARE.replace(
                release_fixtures.KEY,
                hashlib.sha256(release_fixtures.KEY.encode('ascii')).hexdigest()),
            encoding='utf-8')
        (ci / 'target_registry.py').write_text(
            release_fixtures.REGISTRY, encoding='utf-8')
        (self.product / 'tools/libreecho-install.py').write_text(
            release_fixtures.INSTALLER, encoding='utf-8')
        (self.product / 'release/amonet-pins.json').write_text(
            json.dumps({'targets': {'radar_puffin': {'archive': 'pinned.zip'}}}),
            encoding='utf-8')
        write_json(self.root / 'tools/lab-build.json', {
            'schema_version': 1,
            'builds_dir': 'work/builds',
            'values': {'target': 'lidar', 'profile': 'ota'},
        })
        write_json(self.root / 'integration.json', manifest_doc())
        private = self.root / 'private'
        private.mkdir()
        self.signing = private / 'seed.hex'
        self.public = private / 'public.hex'
        self.signing.write_bytes(b'seed-secret')
        self.public.write_bytes(release_fixtures.KEY.encode('ascii'))
        self.key_sha256 = hashlib.sha256(self.public.read_bytes()).hexdigest()
        write_json(private / 'local.json', {
            'ota_signing_key': 'private/seed.hex',
            'ota_public_key': 'private/public.hex',
            'device_host': 'lidar.local:5555',
        })
        write_json(self.root / 'lock.json', {
            'schema_version': 1,
            'generated': '2026-11-26T00:00:00Z',
            'repos': {name: {'head': head} for name, head in HEADS.items()},
        })
        self.run_dir = self.root / 'work/product-build/out/runs/run-1'
        self.run_dir.mkdir(parents=True)
        (self.run_dir / 'boot.img').write_bytes(b'boot')
        (self.run_dir / 'libreecho-run-1.ota.tar').write_bytes(b'ota')
        (self.run_dir / 'CURRENT.candidate').write_text(
            'board=lidar\nstatus=PREPARED_NOT_FLASHED\nota_format=v3\n'
            'ota_signing_mode=local\nota_release=0.2.99\nupdate_channel=dev\n'
            f'ota_expected_public_key_sha256={self.key_sha256}\n',
            encoding='utf-8')
        (self.run_dir / 'provenance.txt').write_text(
            'kernel_git_head=' + 'e' * 12 + '\n', encoding='utf-8')
        (self.run_dir / 'verify.log').write_text(
            'lidar_recovery_image_contract=PASS\nstatus=PREPARED_NOT_FLASHED\n',
            encoding='utf-8')
        (self.run_dir / 'ota-public-key.hex').write_text(
            release_fixtures.KEY + '\n', encoding='ascii')
        (self.run_dir / 'feature-plan.json').write_text(json.dumps({
            'schema': 'libreecho-product-target-plan-v3', 'board': 'lidar',
            'transaction_id': 'txn-test',
            'release': release_fixtures.TAG, 'version': '0.2.99'}),
            encoding='utf-8')
        assets = []
        for feature in release_fixtures.FEATURES:
            payload = (f'libreecho-lidar-base-{feature}-' + feature[0] * 63
                       + '.payload.squashfs')
            manifest = (f'libreecho-lidar-base-{feature}-' + feature[1] * 63
                        + '.manifest.json')
            assets += [{'name': payload, 'sha256': feature[0] * 64, 'size': 1},
                       {'name': manifest, 'sha256': feature[1] * 64, 'size': 1}]
            (self.run_dir / 'ota-assets').mkdir(exist_ok=True)
            (self.run_dir / 'ota-assets' / payload).write_bytes(b'asset')
            (self.run_dir / 'ota-assets' / manifest).write_bytes(b'asset')
            (self.run_dir / 'features').mkdir(exist_ok=True)
            (self.run_dir / 'features' / f'{feature}.squashfs').write_bytes(b'asset')
            (self.run_dir / 'features' / f'{feature}.manifest.json').write_bytes(b'asset')
        (self.run_dir / 'feature-assets.json').write_text(
            json.dumps({'assets': assets}), encoding='utf-8')
        (self.run_dir / 'libreecho-lidar-release-completeness.json').write_text(
            json.dumps({'target': 'lidar'}), encoding='utf-8')
        (self.run_dir / 'manifest.json').write_text(
            json.dumps({'target': 'lidar'}), encoding='utf-8')

        self.log = FakeLog()
        self.log.runs_env = None

        def build_log(path: Path) -> FakeLog:
            self.log.handle = open(path, 'a', encoding='utf-8')
            return self.log

        self.lab_build.BuildLog = mock.Mock(side_effect=build_log)
        sources = {role: FakeSource(self.root / f'work/integration/{name}')
                   for role, name in (('platform', 'LibreEcho-Platform'),
                                      ('linux', 'LibreEcho-Linux'),
                                      ('ui', 'LibreEcho-UI'),
                                      ('libreecho', 'LibreEcho'))}
        self.sources = sources
        self.lab_build.load_sources = mock.Mock(return_value=sources)
        inputs = mock.patch.object(self.lab_build.workspace, 'prune_inputs',
                                   return_value=[])
        inputs.start()
        self.addCleanup(inputs.stop)

    def run_build(self, rebuild: bool = False) -> int:
        original_run = self.log.run
        run_dir = self.run_dir

        def run(cmd, cwd=None, env=None, step_log=None) -> int:
            env = dict(env or {})
            env['_FAKE_RUN'] = run_dir
            return original_run(cmd, cwd=cwd, env=env, step_log=step_log)

        self.log.run = run
        args = SimpleNamespace(version='0.2.99', no_integrate=True,
                               lock='lock.json', no_container=True,
                               rebuild=rebuild,
                               ota_signing_key=None, ota_public_key=None)
        return self.lab_build.cmd_build(args)

    def test_environment_and_outputs(self) -> None:
        self.assertEqual(self.run_build(), 0)
        command, cwd, env = self.log.runs[0]
        self.assertEqual(command[0], str(self.product / 'build/build.sh'))
        self.assertEqual(command[1:], ['--target', 'lidar', '--profile', 'ota',
                                       '--no-publish'])
        self.assertEqual(cwd, self.product)
        self.assertEqual(env['LIBREECHO_OTA_SIGNING_KEY'], str(self.signing))
        self.assertEqual(env['LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256'],
                         sha256(self.public))
        self.assertEqual(env['LIBREECHO_BUILD_ROOT'],
                         str(self.root / 'work/product-build'))
        self.assertEqual(env['LIBREECHO_INPUTS_ROOT'],
                         str(self.lab_build.public_deps_root()))
        self.assertTrue(env['LIBREECHO_TARGET_RELEASE_TAG'].startswith(
            'radar-puffin-build-'))

        build_dir = self.root / 'work/builds/v0.2.99'
        self.assertTrue((build_dir / 'run/boot.img').is_file())
        sums = (build_dir / 'SHA256SUMS').read_text(encoding='utf-8')
        self.assertIn('run/boot.img', sums)
        provenance = json.loads((build_dir / 'provenance.json').read_text(encoding='utf-8'))
        self.lab_build.verify_deliverables(build_dir, provenance)
        self.assertEqual(provenance['local']['ota_signing_key']['sha256'],
                         sha256(self.signing))
        self.assertEqual(provenance['lock']['heads']['LibreEcho'], 'a' * 40)
        self.assertEqual(provenance['ota']['transaction_id'], 'txn-test')
        calls = json.loads((build_dir / 'run/calls.json').read_text(encoding='utf-8'))
        self.assertEqual(calls['prepare']['target'], 'lidar')
        self.assertEqual(set(calls['prepare']['sources']),
                         {'product', 'platform', 'linux', 'ui'})
        self.assertEqual(provenance['release_assets']['tag'], release_fixtures.TAG)
        self.assertEqual(provenance['release_assets']['dir'], 'release')
        self.assertTrue((build_dir / 'release/installer-prepared.txt').is_file())
        self.assertNotIn('seed-secret',
                         (build_dir / 'provenance.json').read_text(encoding='utf-8'))
        marker = self.root / 'work/builds/.last-build'
        self.assertEqual(marker.read_text(encoding='utf-8').strip(),
                         'work/builds/v0.2.99')

    def test_release_assembly_failure_fails_the_build(self) -> None:
        (self.product / 'build/ci/prepare-dev-release.py').unlink()
        with self.assertRaisesRegex(self.lab_build.Fail, 'product release producer'):
            self.run_build()
        self.assertFalse((self.root / 'work/builds/v0.2.99').exists())

    def test_same_sources_are_reused_unless_rebuild_is_asked(self) -> None:
        self.assertEqual(self.run_build(), 0)
        self.assertEqual(len(self.log.runs), 1)
        build_dir = self.root / 'work/builds/v0.2.99'
        stamp = (build_dir / 'provenance.json').read_text(encoding='utf-8')
        self.assertEqual(self.run_build(), 0)
        # No second build.sh run, and the promoted build is untouched.
        self.assertEqual(len(self.log.runs), 1)
        self.assertEqual(
            (build_dir / 'provenance.json').read_text(encoding='utf-8'), stamp)
        self.assertEqual(
            (self.root / 'work/builds/.last-build').read_text(encoding='utf-8').strip(),
            'work/builds/v0.2.99')
        with self.assertRaisesRegex(self.lab_build.Fail, 'already exists'):
            self.run_build(rebuild=True)


class DeployChecksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.build_dir = Path(self.temporary.name)

    def test_host_precedence(self) -> None:
        with mock.patch.dict('os.environ', {'LAB_DEVICE_HOST': 'env-host:5555'},
                             clear=False):
            local = {'device_host': 'local-host:5555'}
            self.assertEqual(self.lab_build.device_host(
                SimpleNamespace(host='flag-host:5555'), local), 'flag-host:5555')
            self.assertEqual(self.lab_build.device_host(
                SimpleNamespace(host=None), local), 'local-host:5555')
            self.assertEqual(self.lab_build.device_host(
                SimpleNamespace(host=None), {}), 'env-host:5555')

    def test_deliverable_digest_mismatch_is_refused(self) -> None:
        artifact = self.build_dir / 'run/boot.img'
        artifact.parent.mkdir()
        artifact.write_bytes(b'boot')
        provenance = {'outputs': {'run/boot.img': sha256(artifact)}}
        self.lab_build.verify_deliverables(self.build_dir, provenance)
        artifact.write_bytes(b'tampered')
        with self.assertRaisesRegex(self.lab_build.Fail, 'run/boot.img'):
            self.lab_build.verify_deliverables(self.build_dir, provenance)


class CiSetupTest(unittest.TestCase):
    """`work` is a symlink to the runner cache, so every derived path follows it."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache = self.root / 'lab-cache'

    def test_work_symlink_redirects_build_paths(self) -> None:
        self.assertEqual(self.lab_build.main(
            ['ci-setup', '--work-root', str(self.cache),
             '--workspace', str(self.root)]), 0)
        self.assertTrue((self.root / 'work').is_symlink())
        (self.root / 'work/builds').mkdir(parents=True)
        self.assertTrue((self.cache / 'builds').is_dir())

    def test_existing_symlink_is_accepted(self) -> None:
        (self.root / 'work').symlink_to(self.cache)
        self.assertEqual(self.lab_build.main(
            ['ci-setup', '--work-root', str(self.cache),
             '--workspace', str(self.root)]), 0)

    def test_real_work_directory_with_content_is_refused(self) -> None:
        (self.root / 'work/builds').mkdir(parents=True)
        self.assertEqual(self.lab_build.main(
            ['ci-setup', '--work-root', str(self.cache),
             '--workspace', str(self.root)]), 1)
        self.assertFalse((self.root / 'work').is_symlink())


def run_git(path: Path, *args: str) -> str:
    proc = subprocess.run(['git', '-C', str(path), *args], check=True,
                          capture_output=True, text=True, env=GIT_ENV)
    return proc.stdout.strip()


def configure_repo(path: Path) -> None:
    run_git(path, 'config', 'user.name', 'Test')
    run_git(path, 'config', 'user.email', 'test@example.invalid')
    run_git(path, 'config', 'commit.gpgsign', 'false')


def init_repo(path: Path) -> None:
    path.mkdir(parents=True)
    run_git(path, 'init', '-q', '-b', 'main')
    configure_repo(path)
    (path / 'README').write_text('base\n', encoding='utf-8')
    run_git(path, 'add', 'README')
    run_git(path, 'commit', '-q', '-m', 'base')


def commit_file(path: Path, name: str, text: str, message: str) -> str:
    (path / name).write_text(text, encoding='utf-8')
    run_git(path, 'add', name)
    run_git(path, 'commit', '-q', '-m', message)
    return run_git(path, 'rev-parse', 'HEAD')


FAKE_GH = '''#!/usr/bin/env python3
import json
import os
import shutil
import sys

args = sys.argv[1:]
log = os.environ.get("GH_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(" ".join(args) + "\\n")
if args[:2] == ["workflow", "run"]:
    state = os.environ.get("GH_STATE")
    if state:
        open(state, "w", encoding="utf-8").write("1")
elif args[:2] == ["run", "list"]:
    state = os.environ.get("GH_STATE")
    if state and os.path.exists(state):
        print(json.dumps([{"databaseId": 2, "url": "https://example.invalid/run/2"}]))
    elif "--status" in args:
        print(json.dumps([{"databaseId": 42}]))
    else:
        print(json.dumps([{"databaseId": 1, "url": "https://example.invalid/run/1"}]))
elif args[:2] == ["run", "download"]:
    destination = args[args.index("-D") + 1]
    shutil.copytree(os.environ["GH_ARTIFACT_SRC"], destination, dirs_exist_ok=True)
'''


def fake_gh(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / 'gh'
    path.write_text(FAKE_GH, encoding='utf-8')
    path.chmod(0o755)
    return path


class PushTest(unittest.TestCase):
    """push is fast-forward only unless --force leases the fetched head."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.ws = self.root / 'ws'
        init_repo(self.ws)
        self.port_bare = self.root / 'remotes/port.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(self.ws),
                        str(self.port_bare)], check=True, env=GIT_ENV)
        run_git(self.ws, 'remote', 'add', 'origin', str(self.port_bare))

        self.fork_bare = self.root / 'remotes/alpha.git'
        self.fork_bare.parent.mkdir(parents=True, exist_ok=True)
        run_git(self.ws, 'init', '-q', '--bare', str(self.fork_bare))
        seed = self.root / 'alpha-seed'
        init_repo(seed)
        run_git(seed, 'switch', '-q', '-c', 'feature/one')
        commit_file(seed, 'one.txt', 'one\n', 'feature one')
        run_git(seed, 'push', '-q', str(self.fork_bare), 'main', 'feature/one')
        self.fork = self.ws / 'work/forks/alpha'
        subprocess.run(['git', 'clone', '-q', str(self.fork_bare), str(self.fork)],
                       check=True, env=GIT_ENV)
        configure_repo(self.fork)
        run_git(self.fork, 'switch', '-q', 'feature/one')
        write_json(self.ws / 'integration.json', {
            'schema_version': 2, 'history_since': '2026-08-01', 'repos': [{
                'name': 'alpha', 'role': 'libreecho', 'base': 'main',
                'topics': [{'branch': 'feature/one'}],
            }]})
        self.bin = self.root / 'bin'
        fake_gh(self.bin)
        self.log = self.root / 'gh.log'
        self.env = mock.patch.dict('os.environ', {
            'PATH': f'{self.bin}:{os.environ["PATH"]}',
            'GH_LOG': str(self.log),
            'GH_STATE': str(self.root / 'gh.state'),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.patch = mock.patch.object(self.lab_build, 'ROOT', self.ws)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def push(self, force: bool = False) -> int:
        return self.lab_build.cmd_push(
            SimpleNamespace(force=force, version=None, workspace=str(self.ws)))

    def fork_sha(self, branch: str) -> str:
        return run_git(self.fork_bare, 'rev-parse', f'refs/heads/{branch}')

    def test_fast_forward_updates_the_fork_and_dispatches(self) -> None:
        local = commit_file(self.fork, 'local.txt', 'local\n', 'local change')
        self.assertEqual(self.push(), 0)
        self.assertEqual(self.fork_sha('feature/one'), local)
        self.assertEqual(run_git(self.port_bare, 'rev-parse', 'refs/heads/main'),
                         run_git(self.ws, 'rev-parse', 'main'))
        dispatched = self.log.read_text(encoding='utf-8')
        self.assertIn('workflow run lab-build.yml --ref main', dispatched)

    def test_diverged_branch_is_refused_without_force(self) -> None:
        local = commit_file(self.fork, 'local.txt', 'local\n', 'local change')
        other = self.root / 'other'
        subprocess.run(['git', 'clone', '-q', str(self.fork_bare), str(other)],
                       check=True, env=GIT_ENV)
        configure_repo(other)
        run_git(other, 'switch', '-q', 'feature/one')
        remote = commit_file(other, 'remote.txt', 'remote\n', 'remote change')
        run_git(other, 'push', '-q', 'origin', 'feature/one')
        self.assertNotEqual(local, remote)
        with self.assertRaisesRegex(self.lab_build.Fail, 'diverged.*--force'):
            self.push()
        self.assertEqual(self.fork_sha('feature/one'), remote)
        self.assertFalse(self.log.exists())

    def test_force_leases_the_fetched_head(self) -> None:
        local = commit_file(self.fork, 'local.txt', 'local\n', 'local change')
        other = self.root / 'other'
        subprocess.run(['git', 'clone', '-q', str(self.fork_bare), str(other)],
                       check=True, env=GIT_ENV)
        configure_repo(other)
        run_git(other, 'switch', '-q', 'feature/one')
        remote = commit_file(other, 'remote.txt', 'remote\n', 'remote change')
        run_git(other, 'push', '-q', 'origin', 'feature/one')
        calls: list[list[str]] = []
        real_run = subprocess.run

        def spy(*args, **kwargs):
            calls.append([str(part) for part in args[0]])
            return real_run(*args, **kwargs)

        with mock.patch.object(self.lab_build.subprocess, 'run', side_effect=spy):
            self.assertEqual(self.push(force=True), 0)
        self.assertEqual(self.fork_sha('feature/one'), local)
        self.assertNotEqual(local, remote)
        pushes = [call for call in calls if 'push' in call]
        self.assertTrue(any(f'--force-with-lease=refs/heads/feature/one:{remote}' in call
                            for call in pushes), pushes)

    def test_dirty_port_tree_is_refused(self) -> None:
        (self.ws / 'README').write_text('changed\n', encoding='utf-8')
        with self.assertRaisesRegex(self.lab_build.Fail, 'uncommitted changes'):
            self.push()

    def test_push_argv_only_leases_when_asked(self) -> None:
        plain = self.lab_build.push_argv(Path('/repo'), 'fork', 'feat/x')
        self.assertNotIn('--force', ' '.join(plain))
        leased = self.lab_build.push_argv(Path('/repo'), 'fork', 'feat/x', 'a' * 40)
        self.assertIn(f'--force-with-lease=refs/heads/feat/x:{"a" * 40}', leased)


class FetchTest(unittest.TestCase):
    """fetch downloads the public artifact, verifies SHA256SUMS and installs it."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        write_json(self.root / 'tools/lab-build.json', {
            'schema_version': 1, 'builds_dir': 'work/builds',
        })
        self.artifact = self.root / 'artifact'
        self.artifact.mkdir()
        build = self.root / 'build-tree'
        run = build / 'run'
        (run / 'ota-assets').mkdir(parents=True)
        (run / 'boot.img').write_bytes(b'boot')
        names = [f'asset-{index}.bin'
                 for index in range(2 * len(self.lab_build.FEATURE_ORDER))]
        for name in names:
            (run / 'ota-assets' / name).write_bytes(name.encode())
        write_json(run / 'feature-assets.json', {'assets': [
            {'name': name, 'sha256': hashlib.sha256(name.encode()).hexdigest(),
             'size': len(name)}
            for name in names]})
        write_json(run / 'manifest.json', {'schema': 1})
        bundle = run / 'libreecho-test.ota.tar'
        with tarfile.open(bundle, 'w') as archive:
            for member, payload in (('manifest', b'{}'), ('manifest.sig', b'sig')):
                info = tarfile.TarInfo(member)
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        (build / 'build.sh.log').write_text('run=\n', encoding='utf-8')
        provenance = {
            'version': '1.2.3',
            'ota': {'run_dir': 'run', 'bundle': 'run/libreecho-test.ota.tar',
                    'bundle_sha256': hashlib.sha256(bundle.read_bytes()).hexdigest()},
        }
        self.lab_build.write_build_identity(build, provenance)
        self.build = build
        self.bin = self.root / 'bin'
        fake_gh(self.bin)
        self.env = mock.patch.dict('os.environ', {
            'PATH': f'{self.bin}:{os.environ["PATH"]}',
            'GH_ARTIFACT_SRC': str(self.artifact),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        for key in ('GH_LOG', 'GH_STATE'):
            os.environ.pop(key, None)
        self.patch = mock.patch.object(self.lab_build, 'ROOT', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        inputs = mock.patch.object(self.lab_build.workspace, 'prune_inputs',
                                   return_value=[])
        inputs.start()
        self.addCleanup(inputs.stop)

    def publish(self, sums: str | None = None) -> None:
        # CI uploads the whole build directory: the deploy closure plus records.
        sums_text = sums if sums is not None else (self.build / 'SHA256SUMS').read_text(
            encoding='utf-8')
        (self.build / 'SHA256SUMS').write_text(sums_text, encoding='utf-8')
        # Rewrite provenance outputs for a tampered SHA256SUMS so deploy sees the
        # digest the artifact claims rather than the real one.
        if sums is not None:
            provenance = json.loads((self.build / 'provenance.json').read_text(
                encoding='utf-8'))
            provenance['outputs'] = dict(
                line.split('  ', 1)[::-1] for line in sums_text.splitlines() if line)
            write_json(self.build / 'provenance.json', provenance)
        shutil.copytree(self.build, self.artifact, dirs_exist_ok=True)

    def test_verify_and_install(self) -> None:
        self.publish()
        self.assertEqual(self.lab_build.cmd_fetch(SimpleNamespace(run='42')), 0)
        destination = self.root / 'work/builds/v1.2.3'
        self.assertEqual((destination / 'run/boot.img').read_bytes(), b'boot')
        self.assertTrue((destination / 'SHA256SUMS').is_file())
        self.assertTrue((destination / 'provenance.json').is_file())

    def test_fetched_build_passes_deploy_preflight(self) -> None:
        self.publish()
        self.assertEqual(self.lab_build.cmd_fetch(SimpleNamespace(run='42')), 0)
        destination = self.root / 'work/builds/v1.2.3'
        provenance = json.loads((destination / 'provenance.json').read_text(
            encoding='utf-8'))
        self.lab_build.verify_deliverables(destination, provenance)
        run = destination / provenance['ota']['run_dir']
        assets = json.loads((run / 'feature-assets.json').read_text(
            encoding='utf-8'))['assets']
        self.assertEqual(len(assets), 2 * len(self.lab_build.FEATURE_ORDER))
        for item in assets:
            self.assertTrue((run / 'ota-assets' / item['name']).is_file())
        with tarfile.open(destination / provenance['ota']['bundle']) as archive:
            self.assertIsNotNone(archive.extractfile('manifest'))

    def test_latest_resolves_the_newest_successful_run(self) -> None:
        self.publish()
        self.assertEqual(self.lab_build.cmd_fetch(SimpleNamespace(run='latest')), 0)
        self.assertTrue((self.root / 'work/builds/v1.2.3').is_dir())

    def test_checksum_mismatch_is_refused(self) -> None:
        self.publish(sums='0' * 64 + '  run/boot.img\n')
        with self.assertRaisesRegex(self.lab_build.Fail, 'does not match'):
            self.lab_build.cmd_fetch(SimpleNamespace(run='42'))
        self.assertFalse((self.root / 'work/builds/v1.2.3').exists())

    def test_artifact_without_a_bundle_is_refused(self) -> None:
        self.publish()
        for bundle in (self.artifact / 'run').glob('*.ota.tar'):
            bundle.unlink()
        with self.assertRaisesRegex(self.lab_build.Fail, 'missing from the fetched build'):
            self.lab_build.cmd_fetch(SimpleNamespace(run='42'))


class BootChainTest(unittest.TestCase):
    """boot-chain refuses bad donors and public output paths, and records its outputs."""

    def setUp(self) -> None:
        self.lab_build = lab_build
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.tmp = Path(self.temporary.name).resolve()
        self.root = self.tmp / 'port'
        self.root.mkdir()
        self.root_patch = mock.patch.object(self.lab_build, 'ROOT', self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        inputs = mock.patch.object(self.lab_build.workspace, 'prune_inputs',
                                   return_value=[])
        inputs.start()
        self.addCleanup(inputs.stop)
        self.backup = self.tmp / 'backup'
        self.backup.mkdir()
        (self.backup / 'lk_a.bin').write_bytes(b'stock lk')
        (self.backup / 'tee1.bin').write_bytes(b'stock tee')
        self.pin = mock.patch.object(self.lab_build, 'PRELOADER_SHA256',
                                     sha256_bytes(b'pinned'))
        self.pin.start()
        self.addCleanup(self.pin.stop)
        self.amonet = self.root / 'amonet'
        (self.amonet / 'modules').mkdir(parents=True)
        (self.amonet / 'modules' / 'common.py').write_text('x', encoding='utf-8')
        (self.amonet / 'bootrom-step.sh').write_text('#!/bin/bash\n', encoding='utf-8')
        payload = self.amonet / 'brom-payload/build/mt8167'
        payload.mkdir(parents=True)
        (payload / 'payload.bin').write_bytes(b'payload')
        (payload / 'stage1.bin').write_bytes(b'stage1')

    def write_manifest(self, **overrides: str) -> None:
        files = {area: {'file': f'{area}.bin', 'sha256': sha256(self.backup / f'{area}.bin')}
                 for area in ('lk_a', 'tee1')}
        for area, digest in overrides.items():
            files[area]['sha256'] = digest
        write_json(self.backup / 'backup-manifest.json', {'files': files})

    def allowlist(self) -> dict[str, set[str]]:
        return {area: {sha256(self.backup / f'{area}.bin')} for area in ('lk_a', 'tee1')}

    def test_missing_donor_is_refused(self) -> None:
        allowlist = self.allowlist()
        (self.backup / 'tee1.bin').unlink()
        with self.assertRaisesRegex(self.lab_build.Fail, 'tee1.bin is missing'):
            self.lab_build.verify_donors(self.backup, allowlist)

    def test_donor_digest_must_match_the_backup_manifest(self) -> None:
        self.write_manifest(lk_a='0' * 64)
        with self.assertRaisesRegex(self.lab_build.Fail, 'backup-manifest.json records'):
            self.lab_build.verify_donors(self.backup, self.allowlist())
        self.write_manifest()
        donors, manifest = self.lab_build.verify_donors(self.backup, self.allowlist())
        self.assertEqual(donors['tee1']['sha256'], sha256(self.backup / 'tee1.bin'))
        self.assertIsNotNone(manifest)

    def test_unreviewed_donor_is_refused(self) -> None:
        with self.assertRaisesRegex(self.lab_build.Fail, 'not a reviewed stock donor'):
            self.lab_build.verify_donors(
                self.backup, {area: {'0' * 64} for area in ('lk_a', 'tee1')})

    def test_donor_allowlist_is_read_from_the_product_table(self) -> None:
        product = self.tmp / 'product'
        write_json(product / self.lab_build.LIDAR_DONORS_REL, {
            'schema': 'libreecho-lidar-donors-v1',
            'donors': {area: [{'sha256': 'a' * 64, 'firmware': 'Fire OS 6 (test)'}]
                       for area in ('lk_a', 'tee1')}})
        with mock.patch.object(self.lab_build, 'integration_source',
                               return_value=FakeSource(product)):
            allowlist = self.lab_build.load_donor_allowlist({}, manifest_doc())
        self.assertEqual(allowlist, {area: {'a' * 64} for area in ('lk_a', 'tee1')})

    def test_out_inside_a_checkout_must_be_under_its_private_tree(self) -> None:
        run_git(self.tmp, 'init', '-q')
        with self.assertRaisesRegex(self.lab_build.Fail, 'inside the git checkout'):
            self.lab_build.check_boot_chain_out(self.tmp / 'out')
        allowed = self.lab_build.check_boot_chain_out(self.tmp / 'private' / 'boot-chain')
        self.assertEqual(allowed, self.tmp / 'private' / 'boot-chain')

    def test_missing_preloader_is_refused(self) -> None:
        with self.assertRaisesRegex(self.lab_build.Fail, 'no pinned 2019 preloader'):
            self.lab_build.resolve_preloader(self.backup)

    def test_boot0_with_another_preloader_is_refused(self) -> None:
        (self.backup / 'boot0.bin').write_bytes(b'a stock 2023 preloader')
        with self.assertRaisesRegex(self.lab_build.Fail, 'not the signed 2019 image'):
            self.lab_build.resolve_preloader(self.backup)

    def test_outputs_are_recorded_and_no_stale_flags_printed(self) -> None:
        write_json(self.root / 'work/integration/integration.lock.json',
                   {'schema_version': 1, 'repos': {}})
        write_json(self.root / 'integration.json', manifest_doc())

        def integration_source(lock, manifest, role):
            return sources[{'kaeru': 'kaeru', 'koboreru': 'amonet-koboreru',
                            'amonet': 'amonet'}[role]]

        sources = {name: FakeSource(self.root / name)
                   for name in ('kaeru', 'amonet-koboreru', 'amonet')}
        sources['amonet'].path = self.amonet
        for source in sources.values():
            source.validate = lambda: None

        (self.backup / 'boot0.bin').write_bytes(b'pinned')

        def build(pinned: bool) -> None:
            scratch = self.lab_build.boot_chain_root()
            for repo, name in (('kaeru', 'lidar-kaeru.bin'),
                               ('amonet-koboreru', 'tee-payload-lidar.img')):
                (scratch / repo).mkdir(parents=True, exist_ok=True)
                (scratch / repo / name).write_bytes(name.encode())

        out = self.tmp / 'out dir'
        stdout = io.StringIO()
        prepare = mock.Mock()
        with mock.patch.multiple(
                self.lab_build,
                host_toolchain_record=mock.Mock(return_value={}),
                integration_source=integration_source,
                load_donor_allowlist=lambda lock, manifest: {
                    'lk_a': {sha256(self.backup / 'lk_a.bin')},
                    'tee1': {sha256(self.backup / 'tee1.bin')}},
                prepare_boot_chain=prepare,
                build_boot_chain=build), \
                mock.patch.dict('os.environ', {}, clear=False), \
                mock.patch('sys.stdout', stdout):
            os.environ.pop('LIBREECHO_CONTAINER', None)
            rc = self.lab_build.cmd_boot_chain(SimpleNamespace(
                backup_dir=str(self.backup), out=str(out),
                no_container=True))
        self.assertEqual(rc, 0)
        self.assertNotIn('lidar_prepare', stdout.getvalue())
        sums = {line.split('  ', 1)[1]: line.split('  ', 1)[0]
                for line in (out / 'SHA256SUMS').read_text(encoding='utf-8').splitlines()}
        for name in ('lidar-kaeru.bin', 'tee-payload.bin', 'preloader.img',
                     'bootrom-step.sh', 'modules/common.py',
                     'brom-payload/build/mt8167/payload.bin',
                     'brom-payload/build/mt8167/stage1.bin'):
            self.assertEqual(sums[name], sha256(out / name))
        self.assertEqual((out / 'tee-payload.bin').read_bytes(), b'tee-payload-lidar.img')
        provenance = json.loads((out / 'provenance.json').read_text(encoding='utf-8'))
        self.assertEqual(provenance['donors']['lk_a']['sha256'], sha256(self.backup / 'lk_a.bin'))
        self.assertEqual(provenance['preloader']['source'], 'unit-boot0')
        self.assertEqual(provenance['preloader']['sha256'], sha256_bytes(b'pinned'))
        # The scratch tree and the record stay keyed by repo name, not role.
        self.assertEqual(set(prepare.call_args.args[0]),
                         {'kaeru', 'amonet-koboreru'})
        self.assertEqual(set(provenance['sources']),
                         {'kaeru', 'amonet-koboreru', 'amonet'})
        self.assertEqual(set(provenance['lock']['heads']),
                         {'kaeru', 'amonet-koboreru', 'amonet'})


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()



class AssetOnDeviceTest(unittest.TestCase):
    """A deploy pushes only the assets the device cannot assemble from."""

    ITEM = {'feature_id': 'tts', 'kind': 'payload', 'name': 'tts.payload.squashfs',
            'sha256': 'a' * 64, 'size': 160210944}

    def device(self, files: dict) -> SimpleNamespace:
        def shell(command, timeout=120, step_log=None):
            path = command.split()[-2] if command.startswith('stat') else command.split()[1]
            if path not in files:
                return ''
            size, digest = files[path]
            return str(size) if command.startswith('stat') else f'{digest}  {path}'
        return SimpleNamespace(shell=shell)

    def test_skips_an_asset_in_the_current_generation(self) -> None:
        adb = self.device({'/data/libreecho/generations/txn-1/features/tts/payload.squashfs':
                           (160210944, 'a' * 64)})
        self.assertTrue(lab_build.asset_on_device(adb, 'txn-1', self.ITEM))

    def test_pushes_when_the_current_generation_holds_other_bytes(self) -> None:
        adb = self.device({'/data/libreecho/generations/txn-1/features/tts/payload.squashfs':
                           (160210944, 'b' * 64)})
        self.assertFalse(lab_build.asset_on_device(adb, 'txn-1', self.ITEM))

    def test_falls_back_to_a_complete_cached_part(self) -> None:
        adb = self.device({f'/data/libreecho/update/asset-cache/{"a" * 64}.part':
                           (160210944, 'a' * 64)})
        self.assertTrue(lab_build.asset_on_device(adb, '', self.ITEM))


class WorkflowPinTest(unittest.TestCase):
    """The workflow's container image and the tool's pin cannot drift apart."""

    def test_workflow_runs_the_pinned_build_image(self) -> None:
        config = json.loads((ROOT / 'tools/lab-build.json').read_text(encoding='utf-8'))
        image = config['build_image']
        pinned = f'{image["name"]}@{image["digest"]}'
        workflow = (ROOT / '.github/workflows/lab-build.yml').read_text(encoding='utf-8')
        self.assertIn(f'image: {pinned}', workflow)
        self.assertIn('runs-on: arc-libreecho', workflow)
        self.assertIn('workflow_dispatch:', workflow)
        self.assertNotIn('pull_request:', workflow)


if __name__ == '__main__':
    unittest.main()

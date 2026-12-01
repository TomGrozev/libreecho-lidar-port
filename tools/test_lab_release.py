#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for tools/lab_release.py. Run with python3 tools/check.py."""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
KEY = 'ab' * 32
TAG = 'radar-puffin-build-aaaaaaa-0123456789abcdef-0123456789abcdef'
PREFIX = 'libreecho-lidar-build-aaaaaaa-0123456789abcdef-0123456789abcdef'
SOURCES = {'product': 'a' * 40, 'platform': 'b' * 40,
           'linux': 'c' * 40, 'ui': 'd' * 40}
FEATURES = ('airplay2', 'tts', 'wakeword', 'stt', 'assistant')

PREPARE = '''\
import json
CALLS = {}


def asset_prefix(tag, target="radar_puffin"):
    if target == "radar_puffin":
        return "libreecho-" + tag
    return "libreecho-" + target + "-" + tag.removeprefix("radar-puffin-")


def load_feature_contract(run, candidate):
    plan = json.loads((run / "feature-plan.json").read_text())
    inventory = json.loads((run / "feature-assets.json").read_text())
    return plan, inventory, run / "ota-assets", inventory["assets"]


def validate_control_tar(*args, **kwargs):
    CALLS["validate"] = {k: kwargs[k] for k in ("expected_target", "expected_key_sha256")}
    if kwargs.get("expected_key_sha256") != "__KEY__":
        raise RuntimeError("wrong key")


def amonet_record(target):
    if target != "radar_puffin":
        raise KeyError(target)
    return {"archive": "pinned.zip"}


def prepare_complete_initial_install(run, output, candidate, sources,
                                     verification, ota, sid, aid, kind, plan,
                                     assets, feature_assets, target, combined):
    CALLS["prepare"] = {
        "candidate": candidate, "sources": sources, "kind": kind,
        "plan": plan, "feature_assets": feature_assets, "target": target,
        "amonet": amonet_record(target),
    }
    prefix = asset_prefix(plan["release"], target)
    output.mkdir(parents=True, exist_ok=True)
    for name in (f"{prefix}-initial-install.tar", f"{prefix}-SHA256SUMS",
                 f"{prefix}-installer.py", f"{prefix}-boot.img",
                 f"{prefix}.ota.tar", f"{prefix}-ota-public-key.hex",
                 f"{prefix}-release-notes.md"):
        (output / name).write_bytes(b"asset")
    (run / "calls.json").write_text(json.dumps(CALLS))
    return plan["release"], 9
'''.replace('__KEY__', KEY)

INSTALLER = '''\
def _prepare(release_dir, cache_root, release_tag, target="radar_puffin"):
    if not release_tag.startswith("radar-puffin-build-"):
        raise RuntimeError("bad release")
    (release_dir / "installer-prepared.txt").write_text(target)
    return {}, release_dir / "bundle.tar"
'''

REGISTRY = '''\
def verification_contract(target="radar_puffin"):
    return "lidar_recovery_image_contract=PASS"
'''


def load_lab_release():
    spec = importlib.util.spec_from_file_location('lab_release', TOOLS / 'lab_release.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AssemblyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.release = load_lab_release()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.product = self.root / 'LibreEcho'
        self.run = self.root / 'run'
        self.output = self.root / 'release'
        ci = self.product / 'build/ci'
        ci.mkdir(parents=True)
        (self.product / 'tools').mkdir()
        (self.product / 'release').mkdir()
        (ci / 'prepare-dev-release.py').write_text(PREPARE, encoding='utf-8')
        (ci / 'target_registry.py').write_text(REGISTRY, encoding='utf-8')
        (self.product / 'tools/libreecho-install.py').write_text(
            INSTALLER, encoding='utf-8')
        (self.product / 'release/amonet-pins.json').write_text(
            json.dumps({'targets': {'radar_puffin': {'archive': 'pinned.zip'}}}),
            encoding='utf-8')
        self.make_run()

    def make_run(self, **overrides) -> None:
        run = self.run
        run.mkdir(parents=True, exist_ok=True)
        candidate = {
            'board': 'lidar', 'status': 'PREPARED_NOT_FLASHED',
            'ota_format': 'v3', 'ota_signing_mode': 'local',
            'ota_release': '0.2.74', 'update_channel': 'dev',
            'ota_expected_public_key_sha256': KEY,
            'boot_image_sha256': '1' * 64, 'ota_bundle_sha256': '2' * 64,
        }
        candidate.update(overrides)
        (run / 'CURRENT.candidate').write_text(
            ''.join(f'{key}={value}\n' for key, value in candidate.items()),
            encoding='utf-8')
        (run / 'provenance.txt').write_text('kernel_git_head=' + 'c' * 12 + '\n',
                                            encoding='utf-8')
        (run / 'verify.log').write_text(
            'lidar_recovery_image_contract=PASS\nstatus=PREPARED_NOT_FLASHED\n',
            encoding='utf-8')
        (run / 'boot.img').write_bytes(b'boot')
        (run / 'ota-public-key.hex').write_text(KEY + '\n', encoding='ascii')
        assets = []
        for feature in FEATURES:
            payload = f'libreecho-lidar-base-{feature}-' + feature[0] * 63 + '.payload.squashfs'
            manifest = f'libreecho-lidar-base-{feature}-' + feature[1] * 63 + '.manifest.json'
            assets += [{'name': payload, 'sha256': feature[0] * 64, 'size': 1},
                       {'name': manifest, 'sha256': feature[1] * 64, 'size': 1}]
            for name in (payload, manifest):
                (run / 'ota-assets').mkdir(exist_ok=True)
                (run / 'ota-assets' / name).write_bytes(b'asset')
            (run / 'features').mkdir(exist_ok=True)
            (run / 'features' / f'{feature}.squashfs').write_bytes(b'asset')
            (run / 'features' / f'{feature}.manifest.json').write_bytes(b'asset')
        (run / 'feature-plan.json').write_text(json.dumps({
            'schema': 'libreecho-product-target-plan-v3', 'board': 'lidar',
            'release': TAG, 'version': '0.2.74'}), encoding='utf-8')
        (run / 'feature-assets.json').write_text(
            json.dumps({'assets': assets}), encoding='utf-8')
        (run / 'libreecho-lidar-release-completeness.json').write_text(
            json.dumps({'target': 'lidar'}), encoding='utf-8')
        (run / 'libreecho-run.ota.tar').write_bytes(b'ota')

    def assemble(self, **kwargs):
        args = dict(target='lidar', sources=dict(SOURCES),
                    expected_key_sha256=KEY)
        args.update(kwargs)
        return self.release.assemble(
            self.product, self.run, self.output, **args)

    def prepare_calls(self) -> dict:
        return json.loads((self.run / 'calls.json').read_text())

    def test_writes_the_installable_set_and_accepts_it(self) -> None:
        result = self.assemble()
        self.assertEqual(result['tag'], TAG)
        self.assertEqual(result['prefix'], PREFIX)
        self.assertEqual(result['dir'], 'release')
        self.assertEqual(result['asset_count'], 9)
        self.assertTrue((self.output / 'installer-prepared.txt').is_file())
        calls = self.prepare_calls()
        self.assertEqual(calls['prepare']['target'], 'lidar')
        self.assertEqual(calls['prepare']['sources'], SOURCES)
        self.assertEqual(calls['prepare']['kind'], 'development')
        self.assertEqual(calls['prepare']['feature_assets'][0]['name'],
                         'libreecho-lidar-base-airplay2-' + 'a' * 63 + '.payload.squashfs')
        # Lidar has no pinned Amonet archive; the installer contract wants {}.
        self.assertEqual(calls['prepare']['amonet'], {})
        self.assertEqual(calls['validate']['expected_target'], 'lidar')
        self.assertEqual(calls['validate']['expected_key_sha256'], KEY)

    def test_pinned_target_keeps_its_amonet_record(self) -> None:
        self.make_run(board='radar_puffin')
        result = self.assemble(target='radar_puffin')
        self.assertEqual(result['tag'], TAG)
        self.assertEqual(self.prepare_calls()['prepare']['amonet'],
                         {'archive': 'pinned.zip'})

    def test_non_empty_output_is_refused(self) -> None:
        self.output.mkdir()
        (self.output / 'stale').write_bytes(b'x')
        with self.assertRaisesRegex(self.release.Fail, 'not empty'):
            self.assemble()

    def test_wrong_candidate_identity_is_refused(self) -> None:
        for field, value in (('board', 'biscuit'),
                             ('status', 'BUILDING'),
                             ('ota_format', 'v2'),
                             ('ota_signing_mode', 'github')):
            with self.subTest(field=field):
                self.make_run(**{field: value})
                with self.assertRaises(self.release.Fail):
                    self.assemble()
        self.make_run()

    def test_failed_installer_contract_is_refused(self) -> None:
        (self.product / 'tools/libreecho-install.py').write_text(
            'def _prepare(*args, **kwargs):\n    raise RuntimeError("missing asset")\n',
            encoding='utf-8')
        with self.assertRaisesRegex(self.release.Fail, 'missing asset'):
            self.assemble()

    def test_key_and_source_arguments_are_validated(self) -> None:
        with self.assertRaisesRegex(self.release.Fail, 'sha256'):
            self.assemble(expected_key_sha256='short')
        with self.assertRaisesRegex(self.release.Fail, 'four full commits'):
            self.assemble(sources={'product': 'a' * 40})
        with self.assertRaisesRegex(self.release.Fail, 'different OTA public key'):
            self.assemble(expected_key_sha256='cd' * 32)

    def test_extra_ota_bundle_is_refused(self) -> None:
        (self.run / 'second.ota.tar').write_bytes(b'ota')
        with self.assertRaisesRegex(self.release.Fail, 'one signed OTA'):
            self.assemble()


if __name__ == '__main__':
    unittest.main()

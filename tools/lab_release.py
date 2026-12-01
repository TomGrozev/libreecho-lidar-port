#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Assemble the installable release directory from a lab product run.

The product already defines every format a first install needs: the
`*-initial-install.tar` manifest, the content-addressed feature assets, the
release completeness record and the `*-SHA256SUMS` inventory. Hosted dev
releases build them with `build/ci/prepare-dev-release.py`; this module calls
the same function instead of repeating those formats. Only the admission
checks that describe a hosted public release are skipped, because a lab run is
not one (`public_release_mode=0`, an empty product git head and the `preserve`
feature policy by design).

The result is checked with the product installer's own `_prepare()`, so a
release directory that this tool accepts is one `libreecho-install.py
--release-dir` accepts.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

COMMIT = re.compile(r'[0-9a-f]{40}')
SOURCE_NAMES = ('product', 'platform', 'linux', 'ui')
# Product modules resolve each other by bare name, so a second product tree in
# one process must not keep the first tree's copies imported.
PRODUCT_MODULES = ('target_registry', 'ota_v2_product', 'ota_v3_product',
                   'release_completeness', 'amonet_pins')
FEATURES = ('airplay2', 'tts', 'wakeword', 'stt', 'assistant')


class Fail(RuntimeError):
    """The product run cannot become an installable release directory."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _regular(path: Path, label: str) -> Path:
    if path.is_symlink() or not path.is_file() or path.stat().st_size < 1:
        raise Fail(f'{label} is missing, empty or unsafe: {path}')
    return path


def _kv(path: Path) -> dict[str, str]:
    _regular(path, path.name)
    return dict(line.split('=', 1) for line in
                path.read_text(encoding='utf-8').splitlines() if '=' in line)


@contextmanager
def _product_path(ci: Path, extra: Path | None = None):
    saved = sys.path[:]
    displaced = {name: sys.modules.pop(name, None) for name in PRODUCT_MODULES}
    if extra is not None:
        sys.path.insert(0, str(extra))
    sys.path.insert(0, str(ci))
    try:
        yield
    finally:
        sys.path[:] = saved
        for name in PRODUCT_MODULES:
            sys.modules.pop(name, None)
        for name, module in displaced.items():
            if module is not None:
                sys.modules[name] = module


def _load(name: str, path: Path):
    _regular(path, path.name)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Fail(f'cannot load {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check_candidate(run: Path, target: str, verify_contract: str) -> dict[str, str]:
    candidate = _kv(run / 'CURRENT.candidate')
    candidate.update(_kv(run / 'provenance.txt'))
    if candidate.get('board') != target:
        raise Fail(f"product run is for {candidate.get('board')!r}, not {target!r}")
    if candidate.get('status') != 'PREPARED_NOT_FLASHED':
        raise Fail('product run is not PREPARED_NOT_FLASHED')
    if candidate.get('ota_format') != 'v3':
        raise Fail('lab release assembly needs the OTA v3 feature contract')
    if candidate.get('ota_signing_mode') != 'local':
        raise Fail('product run is not signed with the lab OTA key')
    verify = _regular(run / 'verify.log', 'verify.log').read_text(
        encoding='utf-8', errors='replace')
    for marker in (verify_contract, 'status=PREPARED_NOT_FLASHED'):
        if marker not in verify:
            raise Fail(f'product verification did not report {marker}')
    return candidate


def _product_tag_records(run: Path, plan: dict, assets: Path) -> list[dict]:
    names = ['boot.img', 'ota-public-key.hex', 'feature-plan.json',
             'feature-assets.json', f"libreecho-{plan['board']}-release-completeness.json"]
    names += [f'ota-assets/{path.name}' for path in sorted(assets.iterdir())]
    names += [f'features/{feature}.squashfs' for feature in FEATURES]
    names += [f'features/{feature}.manifest.json' for feature in FEATURES]
    names += [path.name for path in sorted(run.glob('*.ota.tar'))]
    records = []
    for name in names:
        path = run / name
        records.append({'name': name, 'size': path.stat().st_size,
                        'sha256': _sha256(path)})
    return records


def assemble(product_dir: Path, run_dir: Path, output_dir: Path, *, target: str,
             sources: dict[str, str], expected_key_sha256: str,
             ota_gate_python: Path | None = None) -> dict[str, object]:
    """Write the complete first-install asset set from `run_dir` into `output_dir`.

    `sources` maps product/platform/linux/ui to the integration heads; it lands
    in the release `build.json`. Returns the release tag, asset prefix and
    count. The output directory must not exist or be empty.
    """
    product_dir = product_dir.resolve()
    run = run_dir.resolve()
    output = output_dir.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise Fail(f'release directory is not empty: {output}')
    output.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch(r'[0-9a-f]{64}', expected_key_sha256 or ''):
        raise Fail('expected OTA public key sha256 is not a sha256 hex digest')
    if set(sources) != set(SOURCE_NAMES) or not all(
            isinstance(value, str) and COMMIT.fullmatch(value)
            for value in sources.values()):
        raise Fail('release sources are not four full commits')
    ci = product_dir / 'build/ci'
    _regular(ci / 'prepare-dev-release.py', 'product release producer')
    _regular(product_dir / 'tools/libreecho-install.py', 'product installer')

    with _product_path(ci, ota_gate_python):
        prepare = _load('libreecho_prepare_dev_release',
                        ci / 'prepare-dev-release.py')
        registry = _load('libreecho_target_registry', ci / 'target_registry.py')
        try:
            candidate = _check_candidate(
                run, target, registry.verification_contract(target))
            if candidate.get('ota_expected_public_key_sha256') not in (None, expected_key_sha256):
                raise Fail('product run was verified against a different OTA public key')
            key = _regular(run / 'ota-public-key.hex', 'OTA public key')
            bundles = sorted(run.glob('*.ota.tar'))
            if len(bundles) != 1:
                raise Fail(f'expected one signed OTA bundle, found {len(bundles)}')
            plan, inventory, assets, feature_assets = prepare.load_feature_contract(
                run, candidate)
            prepare.validate_control_tar(
                bundles[0], key, 'v3', candidate['ota_release'],
                expected_target=target, feature_plan=plan,
                feature_inventory=inventory, feature_asset_dir=assets,
                expected_channel=candidate['update_channel'],
                boot_path=run / 'boot.img',
                expected_key_sha256=expected_key_sha256)

            material = ''.join(sources[name] + '\n' for name in SOURCE_NAMES).encode()
            source_set_id = hashlib.sha256(material).hexdigest()[:16]
            artifact_set_id = hashlib.sha256(json.dumps(
                _product_tag_records(run, plan, assets), sort_keys=True,
                separators=(',', ':')).encode()).hexdigest()[:16]
            # The product producer predates a target without a pinned community
            # Amonet archive: Lidar reaches Kaeru through its own BROM chain and
            # the installer requires an empty record. Supply that record until
            # the producer itself accepts a target with no pin.
            pins = json.loads((product_dir / 'release/amonet-pins.json').read_text(
                encoding='utf-8')).get('targets', {})
            original = prepare.amonet_record
            prepare.amonet_record = (
                lambda name: original(name) if name in pins else {})

            output.parent.mkdir(parents=True, exist_ok=True)
            tag, count = prepare.prepare_complete_initial_install(
                run, output, candidate, sources, run / 'verify.log', bundles[0],
                source_set_id, artifact_set_id, 'development', plan, assets,
                feature_assets, target, None)
            prefix = prepare.asset_prefix(tag, target)

            installer = _load('libreecho_installer',
                              product_dir / 'tools/libreecho-install.py')
            with tempfile.TemporaryDirectory(prefix='lab-release-check-') as cache:
                installer._prepare(output, Path(cache), tag, target)
        except Fail:
            raise
        except SystemExit as exc:
            raise Fail(f'product release assembly failed: {exc}') from exc
        except Exception as exc:
            raise Fail(f'product release assembly failed: {exc}') from exc
    return {'tag': tag, 'prefix': prefix, 'asset_count': count,
            'dir': output.name}

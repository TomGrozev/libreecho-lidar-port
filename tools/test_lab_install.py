#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The lab gates run before the one-shot installer, in the reviewed order."""

import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("lab_install", ROOT / "tools/lab-install.py")
LAB = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LAB)
BUILD_SPEC = importlib.util.spec_from_file_location(
    "lab_build", ROOT / "tools/lab-build.py")
BUILD = importlib.util.module_from_spec(BUILD_SPEC)
BUILD_SPEC.loader.exec_module(BUILD)


def args(**overrides):
    values = {
        "release_dir": "/builds/v1", "release_tag": "lidar-build-abc1234",
        "published": None, "lidar_chain": "/private/session/chain", "preloader": None,
        "fastboot_serial": "auto", "slots": "both",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PrepareCommandTests(unittest.TestCase):
    def test_gates_run_identify_backup_drill_stock_boot(self):
        session = Path("/private/session")
        commands = LAB.prepare_commands(session)
        stages = [command[6] if command[6] != "--dry-run" else command[7]
                  for command in commands]
        self.assertEqual(stages, ["identify", "backup", "drill", "stock-boot"])
        for command in commands:
            self.assertEqual(command[:5], [
                LAB.sys.executable, str(LAB.LAB_TOOL),
                "--amonet", str(LAB.AMONET), "--log"])
        self.assertIn("--report", commands[2])
        self.assertIn("--yes", commands[2])
        self.assertEqual(commands[2][commands[2].index("--report") + 1],
                         str(session / "drill-report.json"))
        self.assertEqual(commands[3][commands[3].index("--report") + 1],
                         str(session / "stock-boot-report.json"))
        self.assertNotIn("--drill-report", commands[2])

    def test_dry_run_adds_the_prepare_dry_run_flag(self):
        commands = LAB.prepare_commands(Path("/private/session"), dry_run=True)
        for command in commands:
            self.assertIn("--dry-run", command)


class HandoffTests(unittest.TestCase):
    def test_local_handoff_installs_the_lab_build(self):
        command = LAB.installer_command(args())
        self.assertIn("one-shot", command)
        self.assertIn("--execute-hardware", command)
        self.assertIn("--target", command)
        self.assertEqual(command[command.index("--target") + 1], "lidar")
        self.assertEqual(command[command.index("--release-tag") + 1], "lidar-build-abc1234")
        self.assertTrue(command[command.index("--release-dir") + 1].endswith("/builds/v1"))
        self.assertEqual(command[command.index("--lidar-chain") + 1],
                         str(Path("/private/session/chain").resolve()))
        self.assertIn("--accept-unaccepted-target", command)
        self.assertNotIn("--amonet-zip", command)

    def test_published_handoff_uses_run_one_shot(self):
        command = LAB.published_command(args(published="lidar-build-abc1234"))
        self.assertEqual(command[0], str(LAB.RUN_ONE_SHOT))
        self.assertEqual(command[1], "lidar-build-abc1234")
        self.assertIn("--lidar-chain", command)
        self.assertIn("--accept-unaccepted-target", command)
        self.assertNotIn("--amonet-zip", command)


class PreloaderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.dir = Path(self.temporary.name)
        self.pin = LAB.PRELOADER_SHA256
        self.patcher = mock.patch.object(LAB, "PRELOADER_SHA256", sha256(b"pinned"))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_supplied_wrong_digest_is_refused(self):
        wrong = self.dir / "preloader.img"
        wrong.write_bytes(b"a stock 2023 preloader")
        with self.assertRaisesRegex(LAB.Fail, "not the pinned 2019 preloader"):
            LAB.check_preloader(wrong)

    def test_missing_preloader_is_refused(self):
        with self.assertRaisesRegex(LAB.Fail, "no pinned 2019 preloader"):
            LAB.resolve_preloader(self.dir / "backup", None)

    def test_backup_boot0_with_the_pin_is_used(self):
        backup = self.dir / "backup"
        backup.mkdir()
        (backup / "boot0.bin").write_bytes(b"pinned")
        path, source = LAB.resolve_preloader(backup, None)
        self.assertEqual(path, (backup / "boot0.bin").resolve())
        self.assertEqual(source, "unit-boot0")

    def test_supplied_preloader_wins_over_the_backup(self):
        supplied = self.dir / "preloader.img"
        supplied.write_bytes(b"pinned")
        path, source = LAB.resolve_preloader(self.dir / "nowhere", supplied)
        self.assertEqual(path, supplied.resolve())
        self.assertEqual(source, "operator-supplied")


class PreloaderPinTest(unittest.TestCase):
    def test_the_pin_matches_the_chain_builder(self):
        pin = "fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45"
        self.assertEqual(LAB.PRELOADER_SHA256, pin)
        self.assertEqual(BUILD.PRELOADER_SHA256, pin)


class ChainLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.chain = Path(self.temporary.name)
        self.patcher = mock.patch.object(LAB, "PRELOADER_SHA256", sha256(b"pinned"))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def populate(self, preloader: bytes = b"pinned") -> None:
        (self.chain / "lidar-kaeru.bin").write_bytes(b"kaeru")
        (self.chain / "tee-payload.bin").write_bytes(b"tee")
        (self.chain / "preloader.img").write_bytes(preloader)
        (self.chain / "modules").mkdir(exist_ok=True)
        (self.chain / "bootrom-step.sh").write_text("#!/bin/bash\n", encoding="utf-8")

    def test_complete_layout_is_accepted(self):
        self.populate()
        self.assertTrue(LAB.chain_populated(self.chain))
        LAB.validate_chain(self.chain)

    def test_missing_tree_is_refused(self):
        self.populate()
        (self.chain / "bootrom-step.sh").unlink()
        self.assertFalse(LAB.chain_populated(self.chain))
        with self.assertRaisesRegex(LAB.Fail, "bootrom-step.sh"):
            LAB.validate_chain(self.chain)

    def test_wrong_staged_preloader_is_refused(self):
        self.populate(b"a stock 2023 preloader")
        self.assertTrue(LAB.chain_populated(self.chain))
        with self.assertRaisesRegex(LAB.Fail, "not the pinned 2019 preloader"):
            LAB.validate_chain(self.chain)


class SessionLocationTests(unittest.TestCase):
    def test_outside_the_checkout_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(LAB.Fail, "private/"):
                LAB.require_private_output(Path(temporary))

    def test_private_inside_the_checkout_is_allowed(self):
        self.assertEqual(LAB.require_private_output(ROOT / "private" / "session"),
                         (ROOT / "private" / "session").resolve())

    def test_tracked_locations_are_refused(self):
        for relative in ("lab-notes/session", "local/session",
                         "local-firmware/session"):
            with self.assertRaisesRegex(LAB.Fail, "private/"):
                LAB.require_private_output(ROOT / relative)


class MainTests(unittest.TestCase):
    def test_dry_run_runs_nothing(self):
        calls = []
        original = LAB.subprocess.run
        LAB.subprocess.run = lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0)
        try:
            with tempfile.TemporaryDirectory() as temporary, mock.patch.object(
                    LAB, "require_private_output", side_effect=lambda path: path.resolve()):
                code = LAB.main([
                    temporary, "--release-dir", "/builds/v1",
                    "--release-tag", "lidar-build-abc1234",
                    "--lidar-chain", temporary, "--dry-run"])
        finally:
            LAB.subprocess.run = original
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])

    def test_write_stages_need_yes(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(
                LAB, "require_private_output", side_effect=lambda path: path.resolve()):
            code = LAB.main([
                temporary, "--release-dir", "/builds/v1",
                "--release-tag", "lidar-build-abc1234",
                "--lidar-chain", temporary])
        self.assertEqual(code, 1)

    def test_missing_preloader_stops_before_the_first_write(self):
        commands = []

        def fake_run(argv):
            commands.append(next(token for token in argv
                                 if token in ("identify", "backup", "drill", "stock-boot")))
            if "backup" in argv:
                backup = Path(argv[argv.index("--backup-dir") + 1])
                backup.mkdir(parents=True)
                (backup / "boot0.bin").write_bytes(b"a stock 2023 preloader")
            return 0

        with tempfile.TemporaryDirectory() as temporary:
            session = Path(temporary) / "session"
            chain = Path(temporary) / "chain"
            with mock.patch.object(LAB, "require_private_output",
                                   side_effect=lambda path: path.resolve()), \
                    mock.patch.object(LAB, "run", side_effect=fake_run):
                code = LAB.main([
                    str(session), "--release-dir", "/builds/v1",
                    "--release-tag", "lidar-build-abc1234",
                    "--lidar-chain", str(chain), "--yes"])
        self.assertEqual(code, 1)
        self.assertEqual(commands, ["identify", "backup"])


if __name__ == "__main__":
    unittest.main()

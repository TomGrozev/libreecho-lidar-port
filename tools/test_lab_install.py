#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The lab gates run before the one-shot installer, in the reviewed order."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import lab_install as LAB

ROOT = Path(__file__).resolve().parent.parent
PATHS = LAB.Paths(
    ws=ROOT,
    lab_tool=ROOT / "tools/lidar_lab.py",
    amonet=ROOT / "work/integration/amonet",
    installer=ROOT / "work/integration/LibreEcho/tools/libreecho-install.py",
    run_one_shot=ROOT / "work/integration/LibreEcho/tools/run-one-shot.sh",
    donor_table=ROOT / "work/integration/LibreEcho/release/lidar-donors.json",
)


def args(**overrides):
    values = {
        "release_dir": "/builds/v1", "release_tag": "lidar-build-abc1234",
        "published": None, "fastboot_serial": "auto", "slots": "both",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class PrepareCommandTests(unittest.TestCase):
    def test_gates_run_identify_backup_check_drill_stock_boot(self):
        session = Path("/private/session")
        backup = Path("/state/unit1/backup")
        commands = LAB.prepare_commands(session, backup, paths=PATHS)
        stages = [command[6] if command[6] != "--dry-run" else command[7]
                  for command in commands]
        self.assertEqual(stages, ["identify", "backup", "check", "drill", "stock-boot"])
        for command in commands:
            self.assertEqual(command[:5], [
                LAB.sys.executable, str(PATHS.lab_tool),
                "--amonet", str(PATHS.amonet), "--log"])
        self.assertEqual(commands[2][commands[2].index("--donor-table") + 1],
                         str(PATHS.donor_table))
        self.assertIn("--report", commands[3])
        self.assertIn("--yes", commands[3])
        self.assertEqual(commands[3][commands[3].index("--report") + 1],
                         str(session / "drill-report.json"))
        self.assertEqual(commands[4][commands[4].index("--report") + 1],
                         str(session / "stock-boot-report.json"))
        self.assertNotIn("--drill-report", commands[3])

    def test_dry_run_adds_the_prepare_dry_run_flag(self):
        commands = LAB.prepare_commands(Path("/private/session"),
                                        Path("/state/session/backup"),
                                        paths=PATHS, dry_run=True)
        for command in commands:
            self.assertIn("--dry-run", command)


class HandoffTests(unittest.TestCase):
    def test_local_handoff_installs_the_lab_build(self):
        backup = Path("/state/session/backup")
        command = LAB.installer_command(args(), backup, PATHS)
        self.assertIn("one-shot", command)
        self.assertIn("--execute-hardware", command)
        self.assertIn("--target", command)
        self.assertEqual(command[command.index("--target") + 1], "lidar")
        self.assertEqual(command[command.index("--release-tag") + 1], "lidar-build-abc1234")
        self.assertTrue(command[command.index("--release-dir") + 1].endswith("/builds/v1"))
        self.assertIn("--build-lidar-chain", command)
        self.assertEqual(command[command.index("--lidar-backup-dir") + 1],
                         str(backup.resolve()))
        self.assertIn("--accept-unaccepted-target", command)
        self.assertNotIn("--amonet-zip", command)
        self.assertNotIn("--lidar-chain", command)

    def test_published_handoff_uses_run_one_shot(self):
        backup = Path("/state/session/backup")
        command = LAB.published_command(args(published="lidar-build-abc1234"), backup,
                                        PATHS)
        self.assertEqual(command[0], str(PATHS.run_one_shot))
        self.assertEqual(command[1], "lidar-build-abc1234")
        self.assertIn("--build-lidar-chain", command)
        self.assertEqual(command[command.index("--lidar-backup-dir") + 1],
                         str(backup.resolve()))
        self.assertIn("--accept-unaccepted-target", command)
        self.assertNotIn("--amonet-zip", command)
        self.assertNotIn("--lidar-chain", command)


class SessionLocationTests(unittest.TestCase):
    def test_backup_defaults_outside_the_checkout(self):
        with mock.patch.dict(LAB.os.environ, {}, clear=True), \
                mock.patch.object(LAB.Path, "home", return_value=Path("/home/tester")):
            self.assertEqual(LAB.lab_backup_dir(Path("/private/unit1"), ROOT),
                             Path("/home/tester/.local/state/libreecho-lab/unit1/backup"))

    def test_backup_root_override_is_used(self):
        with mock.patch.dict(LAB.os.environ,
                             {"LIBREECHO_LAB_BACKUP_ROOT": "/srv/backups"}, clear=True):
            self.assertEqual(LAB.lab_backup_dir(Path("/private/unit1"), ROOT),
                             Path("/srv/backups/unit1/backup"))

    def test_backup_inside_the_checkout_is_refused(self):
        with mock.patch.dict(LAB.os.environ,
                             {"LIBREECHO_LAB_BACKUP_ROOT": str(ROOT / "work")},
                             clear=True):
            with self.assertRaisesRegex(LAB.Fail, "outside the checkout"):
                LAB.lab_backup_dir(Path("/private/unit1"), ROOT)

    def test_outside_the_checkout_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(LAB.Fail, "private/"):
                LAB.require_private_output(Path(temporary), ROOT)

    def test_private_inside_the_checkout_is_allowed(self):
        self.assertEqual(LAB.require_private_output(ROOT / "private" / "session", ROOT),
                         (ROOT / "private" / "session").resolve())

    def test_tracked_locations_are_refused(self):
        for relative in ("lab-notes/session", "local/session",
                         "local-firmware/session"):
            with self.assertRaisesRegex(LAB.Fail, "private/"):
                LAB.require_private_output(ROOT / relative, ROOT)


class MainTests(unittest.TestCase):
    def test_dry_run_runs_nothing(self):
        calls = []
        original = LAB.subprocess.run
        LAB.subprocess.run = lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0)
        try:
            with tempfile.TemporaryDirectory() as temporary, \
                    mock.patch.object(LAB, "workspace_paths", return_value=PATHS), \
                    mock.patch.object(LAB, "require_private_output",
                                      side_effect=lambda path, root=None: path.resolve()):
                code = LAB.main([
                    temporary, "--release-dir", "/builds/v1",
                    "--release-tag", "lidar-build-abc1234", "--dry-run"])
        finally:
            LAB.subprocess.run = original
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])

    def test_write_stages_need_yes(self):
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(LAB, "workspace_paths", return_value=PATHS), \
                mock.patch.object(LAB, "require_private_output",
                                  side_effect=lambda path, root=None: path.resolve()):
            code = LAB.main([
                temporary, "--release-dir", "/builds/v1",
                "--release-tag", "lidar-build-abc1234"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()

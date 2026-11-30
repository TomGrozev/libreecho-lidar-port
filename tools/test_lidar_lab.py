#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The Lidar lab gates identify, back up, drill and verify only reviewed areas."""

import hashlib
import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("lidar_lab", ROOT / "tools/lidar_lab.py")
LAB = importlib.util.module_from_spec(SPEC)
sys.modules["lidar_lab"] = LAB
SPEC.loader.exec_module(LAB)

IDENTITY = {
    "hwcode": "0x8167",
    "user_bytes": LAB.FLASH_BYTES,
    "boot1_bytes": LAB.BOOT_AREA_BYTES,
    "sector_bytes": 512,
}


def pattern(name, size):
    seed = hashlib.sha256(name.encode()).digest()
    return (seed * (size // len(seed) + 1))[:size]


def gpt_entries():
    entries = []
    for name, (offset, size) in LAB.REQUIRED_PARTITIONS.items():
        entry = bytearray(128)
        entry[0:16] = b"\x01" * 16
        first = offset // 512
        struct.pack_into("<QQ", entry, 32, first, first + size // 512 - 1)
        encoded = name.encode("utf-16-le")
        entry[56:56 + len(encoded)] = encoded
        entries.append(bytes(entry))
    while len(entries) < 32:
        entries.append(bytes(128))
    return b"".join(entries)


def gpt_images():
    entries = gpt_entries()
    last_lba = LAB.FLASH_BYTES // 512 - 1
    header = bytearray(512)
    header[0:8] = b"EFI PART"
    struct.pack_into("<I", header, 12, 92)
    struct.pack_into("<QQQQ", header, 24, 1, last_lba, 0, 0)
    struct.pack_into("<QII", header, 72, 2, 32, 128)
    backup_header = bytearray(header)
    struct.pack_into("<QQ", backup_header, 24, last_lba, 1)
    primary = (bytes(512) + bytes(header) + entries).ljust(LAB.GPT_PRIMARY_BYTES, b"\0")
    backup_data = (entries + bytes(backup_header)).ljust(LAB.GPT_BACKUP_BYTES, b"\0")
    return primary, backup_data


def device_files():
    primary, backup_data = gpt_images()
    files = {area.name: pattern(area.name, area.size) for area in LAB.BACKUP_SET}
    files["gpt"] = primary
    files["gpt_backup"] = backup_data
    return files


class FakeAmonet:
    """A stand-in for modules/lidar_brom.py over an in-memory device image."""

    def __init__(self, files, *, identity=None, mutate=None):
        self.files = dict(files)
        self.identity_value = dict(identity or IDENTITY)
        self.mutate = mutate
        self.calls = []
        self.writes = []

    def __call__(self, cmd, **_kwargs):
        self.calls.append(list(cmd))
        if "identity" in cmd:
            return self._done(cmd, json.dumps(self.identity_value))
        if "read" in cmd:
            area = cmd[cmd.index("--area") + 1]
            target = Path(cmd[cmd.index("--output") + 1])
            data = self.files.get(area)
            if data is None:
                return subprocess.CompletedProcess(cmd, 1, "", f"unknown area {area}")
            target.write_bytes(data)
            return self._done(cmd, f"PASS {area} {hashlib.sha256(data).hexdigest()}")
        if "write" in cmd:
            area = cmd[cmd.index("--area") + 1]
            offset = int(cmd[cmd.index("--offset") + 1], 0)
            data = Path(cmd[cmd.index("--input") + 1]).read_bytes()
            self.writes.append((area, offset, data))
            current = bytearray(self.files[area])
            current[offset:offset + len(data)] = data
            self.files[area] = bytes(current)
            if self.mutate is not None:
                self.mutate(self)
            return self._done(cmd, f"WROTE {area} {len(data)}")
        return subprocess.CompletedProcess(cmd, 1, "", "unknown command")

    @staticmethod
    def _done(cmd, stdout):
        return subprocess.CompletedProcess(cmd, 0, stdout, "")


def checkout(directory):
    modules = Path(directory) / "modules"
    modules.mkdir(parents=True)
    (modules / "lidar_brom.py").write_text("")
    return Path(directory)


def adapter(tmp, runner, *, dry_run=False):
    return LAB.Amonet(checkout(Path(tmp) / "amonet"), runner=runner, dry_run=dry_run)


def write_backup(directory, files):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    records = {}
    for area in LAB.BACKUP_SET:
        path = directory / f"{area.name}.bin"
        path.write_bytes(files[area.name])
        records[area.name] = {
            "file": path.name,
            "size": area.size,
            "sha256": hashlib.sha256(files[area.name]).hexdigest(),
        }
    manifest = {
        "schema": LAB.SCHEMA_BACKUP,
        "device": {"hwcode": "0x8167", "flash_bytes": LAB.FLASH_BYTES,
                   "boot_area_bytes": LAB.BOOT_AREA_BYTES},
        "files": records,
    }
    (directory / "backup-manifest.json").write_text(json.dumps(manifest))
    return directory / "backup-manifest.json"


class GptTests(unittest.TestCase):
    def test_parse_and_check_the_lidar_geometry(self):
        primary, backup_data = gpt_images()
        geometry = LAB.parse_gpt(primary, backup_data)
        identity = {"hwcode": 0x8167, "flash_bytes": LAB.FLASH_BYTES,
                    "boot_area_bytes": LAB.BOOT_AREA_BYTES, "sector_bytes": 512}
        LAB.check_geometry(identity, geometry)
        self.assertEqual(geometry["expdb"], (0xF00000, 0xA00000))
        self.assertEqual(geometry["tee1"], (0x400000, 0x500000))

    def test_backup_table_must_match(self):
        primary, backup_data = gpt_images()
        tampered = bytearray(backup_data)
        tampered[32] ^= 1
        with self.assertRaisesRegex(LAB.Refusal, "backup GPT entries differ"):
            LAB.parse_gpt(primary, bytes(tampered))

    def test_wrong_hwcode_is_refused(self):
        primary, backup_data = gpt_images()
        geometry = LAB.parse_gpt(primary, backup_data)
        identity = {"hwcode": 0x8163, "flash_bytes": LAB.FLASH_BYTES,
                    "boot_area_bytes": LAB.BOOT_AREA_BYTES, "sector_bytes": 512}
        with self.assertRaisesRegex(LAB.Refusal, "not an Echo Plus 2nd Gen"):
            LAB.check_geometry(identity, geometry)

    def test_wrong_partition_offset_is_refused(self):
        primary, backup_data = gpt_images()
        geometry = LAB.parse_gpt(primary, backup_data)
        geometry["expdb"] = (0xF10000, 0xA00000)
        identity = {"hwcode": 0x8167, "flash_bytes": LAB.FLASH_BYTES,
                    "boot_area_bytes": LAB.BOOT_AREA_BYTES, "sector_bytes": 512}
        with self.assertRaisesRegex(LAB.Refusal, "reviewed Lidar layout"):
            LAB.check_geometry(identity, geometry)


class AdapterTests(unittest.TestCase):
    def test_identity_is_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = adapter(tmp, FakeAmonet({}))
            self.assertEqual(client.identity()["hwcode"], 0x8167)

    def test_short_read_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = adapter(tmp, FakeAmonet({"gpt": b"short"}))
            with self.assertRaisesRegex(LAB.LabError, "wanted exactly"):
                client.read_area(LAB.BY_NAME["gpt"])

    def test_boot1_write_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = adapter(tmp, FakeAmonet(device_files()))
            with self.assertRaisesRegex(LAB.Refusal, "never written"):
                client.write_area("boot1", 0, bytes(512))

    def test_a_refused_command_is_a_refusal(self):
        def refuse(cmd, **_kwargs):
            return subprocess.CompletedProcess(cmd, 2, "", "refused: nope")
        with tempfile.TemporaryDirectory() as tmp:
            client = adapter(tmp, refuse)
            with self.assertRaisesRegex(LAB.Refusal, "exit 2"):
                client.identity()


class BackupTests(unittest.TestCase):
    def test_backup_writes_and_verifies_every_area(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeAmonet(device_files())
            client = adapter(tmp, runner)
            log = LAB.JsonlLog(Path(tmp) / "lab.jsonl")
            backup = Path(tmp) / "backup"
            manifest = LAB.stage_backup(
                client, log, backup, backup / "backup-manifest.json")
            parsed = json.loads(manifest.read_text())
            self.assertEqual(parsed["schema"], LAB.SCHEMA_BACKUP)
            self.assertEqual(set(parsed["files"]), set(LAB.BY_NAME))
            self.assertEqual((backup / "boot0.bin").read_bytes(),
                             device_files()["boot0"])
            self.assertEqual((backup / "lk_a.bin").read_bytes(),
                             device_files()["lk_a"])
            for area in LAB.BACKUP_SET:
                self.assertEqual(runner.files[area.name],
                                 (backup / f"{area.name}.bin").read_bytes())

    def test_kaeru_expdb_is_refused(self):
        files = device_files()
        files["expdb"] = LAB.KAERU_EXPDB_MAGIC + files["expdb"][4:]
        with tempfile.TemporaryDirectory() as tmp:
            backup = Path(tmp) / "backup"
            client = adapter(tmp, FakeAmonet(files))
            with self.assertRaisesRegex(LAB.Refusal, "Kaeru magic"):
                LAB.stage_backup(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                 backup, backup / "backup-manifest.json")
            self.assertFalse((backup / "backup-manifest.json").exists())

    def test_drill_refuses_a_kaeru_expdb_image(self):
        files = device_files()
        files["expdb"] = LAB.KAERU_EXPDB_MAGIC + files["expdb"][4:]
        with tempfile.TemporaryDirectory() as tmp:
            backup = write_backup(Path(tmp) / "backup", files).parent
            runner = FakeAmonet(files)
            client = adapter(tmp, runner)
            with self.assertRaisesRegex(LAB.Refusal, "Kaeru magic"):
                LAB.stage_drill(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                backup, backup / "backup-manifest.json",
                                Path(tmp) / "drill-report.json")
            self.assertFalse([w for w in runner.writes if w[0] == "expdb"])

    def test_existing_manifest_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            backup = Path(tmp) / "backup"
            manifest = write_backup(backup, device_files())
            client = adapter(tmp, FakeAmonet(device_files()))
            with self.assertRaisesRegex(LAB.Refusal, "never overwritten"):
                LAB.stage_backup(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                 backup, manifest)

    def test_a_changed_second_read_refuses_the_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = device_files()
            reads = {"tee1": 0}

            class Flaky(FakeAmonet):
                def __call__(self, cmd, **kwargs):
                    if "read" in cmd and cmd[cmd.index("--area") + 1] == "tee1":
                        reads["tee1"] += 1
                        if reads["tee1"] == 2:
                            self.files["tee1"] = b"\x01" * len(self.files["tee1"])
                    return super().__call__(cmd, **kwargs)

            client = adapter(tmp, Flaky(files))
            backup = Path(tmp) / "backup"
            with self.assertRaisesRegex(LAB.Refusal, "not trustworthy"):
                LAB.stage_backup(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                 backup, backup / "backup-manifest.json")
            self.assertFalse((backup / "backup-manifest.json").exists())


class DrillTests(unittest.TestCase):
    def test_drill_rewrites_with_the_backup_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = device_files()
            backup = write_backup(Path(tmp) / "backup", files).parent
            runner = FakeAmonet(files)
            client = adapter(tmp, runner)
            report = Path(tmp) / "drill-report.json"
            LAB.stage_drill(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                            backup, backup / "backup-manifest.json", report)
            self.assertEqual(
                [(name, offset) for name, offset, _data in runner.writes],
                [("gpt", 0), ("gpt_backup", 0), ("expdb", 0), ("tee1", 0),
                 ("boot0", 512), ("boot0", 0)])
            self.assertFalse([write for write in runner.writes if write[0] == "boot1"])
            value = json.loads(report.read_text())
            self.assertEqual(value["areas"], list(LAB.DRILL_ORDER))
            self.assertEqual(value["boot1"], "verified-unchanged")

    def test_drill_refuses_a_changed_area_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = device_files()
            backup = write_backup(Path(tmp) / "backup", files).parent
            files["expdb"] = b"\x02" * len(files["expdb"])
            runner = FakeAmonet(files)
            client = adapter(tmp, runner)
            with self.assertRaisesRegex(LAB.Refusal, "drill pre-check expdb"):
                LAB.stage_drill(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                backup, backup / "backup-manifest.json",
                                Path(tmp) / "drill-report.json")
            self.assertFalse([write for write in runner.writes if write[0] == "expdb"])

    def test_drill_refuses_a_boot1_change(self):
        def change_boot1(runner):
            runner.files["boot1"] = b"\x03" * len(runner.files["boot1"])
        with tempfile.TemporaryDirectory() as tmp:
            files = device_files()
            backup = write_backup(Path(tmp) / "backup", files).parent
            runner = FakeAmonet(files, mutate=change_boot1)
            client = adapter(tmp, runner)
            with self.assertRaisesRegex(LAB.Refusal, "drill boot1 after the drill"):
                LAB.stage_drill(client, LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                backup, backup / "backup-manifest.json",
                                Path(tmp) / "drill-report.json")
            self.assertFalse((Path(tmp) / "drill-report.json").exists())

    def test_drill_without_yes_is_refused_by_the_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = adapter(tmp, FakeAmonet(device_files()))
            code = LAB.main([
                "--amonet", str(client.checkout), "--log", str(Path(tmp) / "log.jsonl"),
                "drill", "--backup-dir", str(Path(tmp) / "backup")])
            self.assertEqual(code, 2)


class StockBootTests(unittest.TestCase):
    def test_the_operator_token_is_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "stock-boot-report.json"
            with self.assertRaisesRegex(LAB.Refusal, "not confirmed"):
                LAB.stage_stock_boot(LAB.JsonlLog(Path(tmp) / "log.jsonl"),
                                     report, dry_run=False, prompt=lambda _: "no")
            self.assertFalse(report.exists())

    def test_confirmation_writes_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "stock-boot-report.json"
            LAB.stage_stock_boot(LAB.JsonlLog(Path(tmp) / "log.jsonl"), report,
                                 dry_run=False, prompt=lambda _: LAB.STOCK_BOOT_TOKEN)
            self.assertEqual(json.loads(report.read_text())["schema"],
                             LAB.SCHEMA_STOCK_BOOT)


class ManifestTests(unittest.TestCase):
    def test_a_missing_entry_is_refused(self):
        records = {area.name: {"file": f"{area.name}.bin", "size": area.size,
                               "sha256": "0" * 64} for area in LAB.BACKUP_SET}
        records.pop("boot1")
        manifest = {"schema": LAB.SCHEMA_BACKUP,
                    "device": {"hwcode": "0x8167", "flash_bytes": LAB.FLASH_BYTES,
                               "boot_area_bytes": LAB.BOOT_AREA_BYTES},
                    "files": records}
        with self.assertRaisesRegex(LAB.Refusal, "missing backup entries"):
            LAB.parse_manifest(manifest)

    def test_a_changed_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = write_backup(Path(tmp) / "backup", device_files())
            (Path(tmp) / "backup" / "tee1.bin").write_bytes(b"\0" * LAB.BY_NAME["tee1"].size)
            with self.assertRaisesRegex(LAB.Refusal, "manifest pins"):
                LAB.verify_backup(Path(tmp) / "backup", manifest)


class CheckTests(unittest.TestCase):
    def tool(self, pin, allowlist):
        return SimpleNamespace(PRELOADER_SHA256=pin, read_donor_table=lambda _path: allowlist,
                               Fail=LAB.Refusal, DONOR_AREAS=LAB.build_tool().DONOR_AREAS,
                               LIDAR_DONOR_REPORT="https://example.invalid/report")

    def run_check(self, files, tool):
        with tempfile.TemporaryDirectory() as tmp:
            backup = write_backup(Path(tmp) / "backup", files).parent
            log = LAB.JsonlLog(Path(tmp) / "log.jsonl")
            with mock.patch.object(LAB, "build_tool", return_value=tool):
                return LAB.stage_check(backup, backup / "backup-manifest.json",
                                       Path(tmp) / "donors.json", log)

    def donor_allowlist(self, files):
        areas = LAB.build_tool().DONOR_AREAS
        return {area: {hashlib.sha256(files[area]).hexdigest()} for area in areas}

    def test_the_pinned_preloader_and_reviewed_donors_pass(self):
        files = device_files()
        report = self.run_check(files, self.tool(
            hashlib.sha256(files["boot0"]).hexdigest(), self.donor_allowlist(files)))
        self.assertEqual(report["schema"], LAB.SCHEMA_CHECK)
        self.assertTrue(report["ok"])

    def test_another_preloader_is_refused(self):
        files = device_files()
        with self.assertRaisesRegex(LAB.Refusal, "not the pinned 2019 preloader"):
            self.run_check(files, self.tool("0" * 64, self.donor_allowlist(files)))

    def test_an_unreviewed_donor_is_refused(self):
        files = device_files()
        allowlist = self.donor_allowlist(files)
        allowlist["lk_a"] = {"0" * 64}
        with self.assertRaisesRegex(LAB.Refusal, "not a reviewed stock donor"):
            self.run_check(files, self.tool(
                hashlib.sha256(files["boot0"]).hexdigest(), allowlist))


class MainTests(unittest.TestCase):
    def test_dry_run_runs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = checkout(Path(tmp) / "amonet")
            code = LAB.main([
                "--amonet", str(root), "--dry-run",
                "--log", str(Path(tmp) / "log.jsonl"), "identify"])
            self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()

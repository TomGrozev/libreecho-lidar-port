#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Lab-only boot-chain gates for the Echo Plus 2nd Gen (Lidar, MT8167).

The fresh-unit install builds the chain from the unit's own backup with the
product installer's ``--build-lidar-chain`` route.  These stages are the extra lab
work that needs an operator: a read-only identity and stock backup, a check of
the pinned BOOT0 preloader and the reviewed donors, the same-byte restore drill
and the stock-boot power-cycle check.  Every device command goes through
``modules/lidar_brom.py`` in an Amonet checkout (``--amonet`` or ``AMONET``);
this tool only decides what to read, write and verify.

    identify   BROM identity is MT8167 and the GPT is the Lidar geometry
    backup     read the backup set, write it with a manifest, verify a second read
    check      refuse a BOOT0 that is not the pinned 2019 preloader and an
               lk_a/tee1 outside the reviewed donor table, before the drill writes
    drill      rewrite each boot-chain area with its own bytes and read it back
    stock-boot the operator confirms the stock device still boots

Every failure closes the run: no later stage starts and no further write is
issued.  ``--dry-run`` prints every device command instead of running it.
BOOT1 (eMMC boot area 2) is read for verification and never written.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

SECTOR_BYTES = 512
FLASH_BYTES = 0x1C8000000  # 7650410496 bytes
BOOT_AREA_BYTES = 0x200000  # 2 MiB per eMMC boot area
GPT_PRIMARY_BYTES = 0x16000  # header plus 32 entry sectors
GPT_BACKUP_OFFSET = 0x1C7FFBE00  # flash_bytes - 0x4200
GPT_BACKUP_BYTES = 0x4200  # 33 sectors: 32 entry sectors + header

SCHEMA_BACKUP = "libreecho-lidar-lab-backup-v1"
SCHEMA_DRILL = "libreecho-lidar-drill-v1"
SCHEMA_CHECK = "libreecho-lidar-check-v1"
SCHEMA_STOCK_BOOT = "libreecho-lidar-stock-boot-v1"
STOCK_BOOT_TOKEN = "stock-boot-ok"
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
# The two stock areas the chain is built from; the reviewed digests live in the
# product's donor table, not here.
DONOR_AREAS = ("lk_a", "tee1")
# expdb on a unit with Kaeru carries this header.  Restoring or rewriting it
# would overwrite the chain the port installs, so both stages refuse it.
KAERU_EXPDB_MAGIC = b"\x88\x16\x88\x58"


@dataclass(frozen=True)
class BackupArea:
    """One area read before any chain write, in the Amonet area naming."""

    name: str
    size: int


# boot0 is boot area 1 and boot1 is boot area 2.  ``lk_a`` is the stock LK
# donor that ``tools/lab-build.py boot-chain`` patches; the rest are the
# boot-chain state the drill rewrites and the installer checks.
BACKUP_SET = (
    BackupArea("boot0", BOOT_AREA_BYTES),
    BackupArea("boot1", BOOT_AREA_BYTES),
    BackupArea("gpt", GPT_PRIMARY_BYTES),
    BackupArea("gpt_backup", GPT_BACKUP_BYTES),
    BackupArea("lk_a", 0x100000),
    BackupArea("tee1", 0x500000),
    BackupArea("expdb", 0xA00000),
)
BY_NAME = {area.name: area for area in BACKUP_SET}

# boot0 is last and its sector 0 is written after its body.  boot1 is
# verified and never written.
DRILL_ORDER = ("gpt", "gpt_backup", "expdb", "tee1", "boot0")
NEVER_WRITE = frozenset({"boot1"})
REQUIRED_PARTITIONS = {
    "lk_a": (0x300000, 0x100000),
    "tee1": (0x400000, 0x500000),
    "expdb": (0xF00000, 0xA00000),
}


class LabError(RuntimeError):
    """A stage failed; later stages do not run."""


class Refusal(LabError):
    """The request is unsafe or the unit is not what the reviewed flow expects."""


# --------------------------------------------------------------------- utils
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def write_json_atomic(path: Path, value) -> None:
    write_bytes_atomic(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode())


def utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


class JsonlLog:
    """Append-only JSON-lines log.  One open per event, never truncated."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def event(self, stage: str, action: str, **fields) -> None:
        record = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "stage": stage,
            "action": action,
            **fields,
        }
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True) + "\n")


# ------------------------------------------------------------------- amonet
class Amonet:
    """The commands of ``modules/lidar_brom.py`` this tool uses."""

    def __init__(self, checkout: Path | str, *, python: Path | str | None = None,
                 simulate: Path | str | None = None, dry_run: bool = False,
                 runner=None, timeout: int = 600) -> None:
        self.checkout = Path(checkout).expanduser().resolve()
        self.cli = self.checkout / "modules" / "lidar_brom.py"
        if not self.cli.is_file():
            raise LabError(f"amonet checkout not found at {self.cli}")
        self.python = Path(python).expanduser() if python else Path(sys.executable)
        self.simulate = (Path(simulate).expanduser().resolve()
                         if simulate is not None else None)
        self.dry_run = dry_run
        self.runner = runner or subprocess.run
        self.timeout = timeout

    def identity(self) -> dict | None:
        cmd = self._base() + ["identity"]
        if self.dry_run:
            self._print(cmd)
            return None
        out = self._run(cmd).stdout or ""
        try:
            value = json.loads(out)
            hwcode = int(value["hwcode"], 0)
            flash_bytes = int(value["user_bytes"])
            boot_area_bytes = int(value["boot1_bytes"])
            sector_bytes = int(value["sector_bytes"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            excerpt = " | ".join(out.strip().splitlines()[-3:])
            raise LabError(
                f"amonet identity output is not the documented JSON ({error}): {excerpt}"
            ) from error
        if sector_bytes <= 0 or flash_bytes % sector_bytes:
            raise LabError(
                f"eMMC USER size {flash_bytes} is not divisible by {sector_bytes}")
        return {"hwcode": hwcode, "flash_bytes": flash_bytes,
                "boot_area_bytes": boot_area_bytes, "sector_bytes": sector_bytes}

    def read_area(self, area: BackupArea) -> bytes | None:
        cmd = self._base() + ["read", "--area", area.name, "--output", "<file>"]
        if self.dry_run:
            self._print(cmd)
            return None
        with tempfile.TemporaryDirectory(prefix="lidar-lab-") as temporary:
            target = Path(temporary) / "read.bin"
            self._run([str(target) if part == "<file>" else part for part in cmd])
            try:
                data = target.read_bytes()
            except OSError as error:
                raise LabError(f"amonet did not produce {target}: {error}") from error
        if len(data) != area.size:
            raise LabError(
                f"read from {area.name!r}: wanted exactly {area.size} bytes, got {len(data)}")
        return data

    def write_area(self, name: str, offset: int, data: bytes) -> None:
        if name in NEVER_WRITE:
            raise Refusal(f"{name} (eMMC boot area 2) is never written")
        area = BY_NAME.get(name)
        if area is None:
            raise Refusal(f"unknown backup area {name!r}")
        if not data or len(data) % SECTOR_BYTES:
            raise Refusal(f"{name}: the write is {len(data)} bytes, not 512-byte aligned")
        if offset % SECTOR_BYTES or offset + len(data) > area.size:
            raise Refusal(f"{name}: the write at 0x{offset:x} overruns the area")
        cmd = self._base() + [
            "write", "--area", name, "--offset", hex(offset),
            "--input", "<file>", "--approve-write"]
        if self.dry_run:
            self._print(cmd, size=len(data), digest=sha256_bytes(data))
            return
        with tempfile.TemporaryDirectory(prefix="lidar-lab-") as temporary:
            source = Path(temporary) / "write.bin"
            source.write_bytes(data)
            self._run([str(source) if part == "<file>" else part for part in cmd])

    def _base(self) -> list[str]:
        cmd = [str(self.python), str(self.cli)]
        if self.simulate is not None:
            cmd += ["--simulate", str(self.simulate)]
        return cmd

    def _run(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            proc = self.runner(cmd, capture_output=True, text=True, timeout=self.timeout)
        except OSError as error:
            raise LabError(f"cannot run amonet: {error}") from error
        except subprocess.TimeoutExpired as error:
            raise LabError(f"amonet timed out after {self.timeout}s") from error
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        tail = " | ".join((stdout + stderr).strip().splitlines()[-3:])
        if proc.returncode != 0:
            rendered = " ".join(cmd)
            message = f"amonet command failed (exit {proc.returncode}): {rendered}: {tail}"
            if proc.returncode == 2:
                raise Refusal(message)
            raise LabError(message)
        return proc

    @staticmethod
    def _print(cmd: list[str], size: int | None = None, digest: str | None = None) -> None:
        suffix = f"  # {size} bytes" if size is not None else ""
        if digest is not None:
            suffix += f" sha256:{digest}"
        print("+ " + " ".join(cmd) + suffix, flush=True)


# ---------------------------------------------------------------------- gpt
def _gpt_header(block: bytes, where: str) -> dict:
    if len(block) < 512:
        raise Refusal(f"{where}: GPT header is {len(block)} bytes, expected 512")
    if block[:8] != b"EFI PART":
        raise Refusal(f"{where}: no EFI PART signature")
    header_size = struct.unpack_from("<I", block, 12)[0]
    if header_size < 92 or header_size > 512:
        raise Refusal(f"{where}: GPT header size {header_size} is not 92..512")
    my_lba, alternate_lba, _first_usable, last_usable = struct.unpack_from(
        "<QQQQ", block, 24)
    entry_lba, entry_count, entry_size = struct.unpack_from("<QII", block, 72)
    if entry_size < 128 or entry_size % 8:
        raise Refusal(f"{where}: GPT entry size {entry_size} is not valid")
    if not 0 < entry_count <= 1024:
        raise Refusal(f"{where}: GPT entry count {entry_count} is not valid")
    return {
        "my_lba": my_lba,
        "alternate_lba": alternate_lba,
        "last_usable": last_usable,
        "entry_lba": entry_lba,
        "entry_count": entry_count,
        "entry_size": entry_size,
    }


def parse_gpt(primary: bytes, backup_data: bytes) -> dict[str, tuple[int, int]]:
    """Parse the Lidar GPT and require the backup table to agree.

    Returns ``name -> (absolute offset, bytes)`` for the used entries.
    """
    header = _gpt_header(primary[512:1024], "primary GPT")
    entries_bytes = header["entry_count"] * header["entry_size"]
    start = header["entry_lba"] * SECTOR_BYTES
    entries = primary[start:start + entries_bytes]
    if len(entries) != entries_bytes:
        raise Refusal("primary GPT is shorter than its entry array")

    backup_entries = backup_data[:entries_bytes]
    if len(backup_entries) != entries_bytes:
        raise Refusal("backup GPT is shorter than its entry array")
    if backup_entries != entries:
        raise Refusal("backup GPT entries differ from the primary entries")
    backup_header = _gpt_header(backup_data[entries_bytes:entries_bytes + 512],
                                "backup GPT")
    if backup_header["my_lba"] != header["alternate_lba"]:
        raise Refusal("backup GPT my_lba disagrees with the primary alternate_lba")
    if backup_header["alternate_lba"] != 1:
        raise Refusal("backup GPT alternate_lba is not the primary header LBA 1")
    if backup_header["last_usable"] != header["last_usable"]:
        raise Refusal("backup GPT last_usable differs from the primary")
    if header["my_lba"] != 1:
        raise Refusal("primary GPT my_lba is not 1")

    geometry: dict[str, tuple[int, int]] = {}
    for index in range(header["entry_count"]):
        entry = entries[index * header["entry_size"]:(index + 1) * header["entry_size"]]
        if entry[:16] == b"\0" * 16:
            continue
        first_lba, last_lba = struct.unpack_from("<QQ", entry, 32)
        if last_lba < first_lba:
            raise Refusal(f"GPT entry {index}: last LBA precedes first LBA")
        name = entry[56:128].decode("utf-16-le", errors="replace").rstrip("\0")
        if not name:
            raise Refusal(f"GPT entry {index}: empty partition name")
        if name in geometry:
            raise Refusal(f"GPT repeats partition name {name!r}")
        geometry[name] = (first_lba * SECTOR_BYTES,
                          (last_lba - first_lba + 1) * SECTOR_BYTES)
    return geometry


def check_geometry(identity: dict, geometry: dict[str, tuple[int, int]]) -> None:
    """Require the measured BROM identity and GPT to be the Lidar geometry."""
    if identity["hwcode"] != 0x8167:
        raise Refusal(
            f"BROM reports hwcode 0x{identity['hwcode']:x}, expected 0x8167; this is "
            "not an Echo Plus 2nd Gen (Lidar)")
    if identity["flash_bytes"] != FLASH_BYTES:
        raise Refusal(
            f"eMMC user area is {identity['flash_bytes']} bytes, expected {FLASH_BYTES}")
    if identity["boot_area_bytes"] != BOOT_AREA_BYTES:
        raise Refusal(
            f"eMMC boot area is {identity['boot_area_bytes']} bytes, expected "
            f"{BOOT_AREA_BYTES}")
    if identity["sector_bytes"] != SECTOR_BYTES:
        raise Refusal("eMMC logical sector size is not 512")

    for name, (offset, size) in REQUIRED_PARTITIONS.items():
        if name not in geometry:
            raise Refusal(f"GPT has no partition {name!r}")
        if geometry[name] != (offset, size):
            raise Refusal(
                f"GPT partition {name!r} is 0x{geometry[name][0]:x}+0x{geometry[name][1]:x}, "
                f"expected 0x{offset:x}+0x{size:x}; this is not the reviewed Lidar layout")
    for name, (offset, size) in geometry.items():
        if offset + size > identity["flash_bytes"]:
            raise Refusal(f"GPT partition {name!r} extends past the eMMC user area")


def measure(adapter: Amonet) -> dict | None:
    """Read the identity and both GPTs and require the Lidar geometry."""
    identity = adapter.identity()
    if adapter.dry_run:
        adapter.read_area(BY_NAME["gpt"])
        adapter.read_area(BY_NAME["gpt_backup"])
        return None
    if identity is None:
        raise LabError("BROM identity returned no value")
    primary = adapter.read_area(BY_NAME["gpt"])
    backup_data = adapter.read_area(BY_NAME["gpt_backup"])
    if primary is None or backup_data is None:
        raise LabError("GPT reads returned no data")
    geometry = parse_gpt(primary, backup_data)
    check_geometry(identity, geometry)
    return {"identity": identity, "geometry": geometry}


# ------------------------------------------------------------------ backup
def _safe_name(name) -> str:
    if (not isinstance(name, str) or not name or len(name) > 200
            or "/" in name or "\\" in name or name.startswith(".")):
        raise Refusal(f"manifest: refusing unsafe file name {name!r}")
    return name


def _sha256_hex(value) -> str:
    if not isinstance(value, str) or not HEX64.fullmatch(value):
        raise Refusal("manifest: expected a lowercase hex64 sha256")
    return value


def parse_manifest(value) -> dict[str, dict]:
    """Validate the manifest shape and return its ``files`` map."""
    if not isinstance(value, dict):
        raise Refusal("manifest: expected a JSON object")
    if set(value) != {"schema", "device", "files"}:
        raise Refusal("manifest: expected exactly schema, device and files")
    if value["schema"] != SCHEMA_BACKUP:
        raise Refusal(f"manifest: schema must be {SCHEMA_BACKUP!r}")
    device = value["device"]
    if not isinstance(device, dict) or set(device) != {
            "hwcode", "flash_bytes", "boot_area_bytes"}:
        raise Refusal("manifest: device must name hwcode, flash_bytes and boot_area_bytes")
    if device["hwcode"] != "0x8167":
        raise Refusal("manifest: hwcode must be 0x8167")
    if device["flash_bytes"] != FLASH_BYTES or device["boot_area_bytes"] != BOOT_AREA_BYTES:
        raise Refusal("manifest: device geometry is not the Lidar geometry")

    files = value["files"]
    if not isinstance(files, dict):
        raise Refusal("manifest: files must be an object")
    unknown = set(files) - set(BY_NAME)
    if unknown:
        raise Refusal("manifest: unknown backup entries: " + ", ".join(sorted(unknown)))
    missing = set(BY_NAME) - set(files)
    if missing:
        raise Refusal("manifest: missing backup entries: " + ", ".join(sorted(missing)))

    parsed: dict[str, dict] = {}
    for area in BACKUP_SET:
        record = files[area.name]
        if not isinstance(record, dict) or set(record) != {"file", "size", "sha256"}:
            raise Refusal(f"manifest: {area.name} must name file, size and sha256")
        if record["size"] != area.size:
            raise Refusal(
                f"manifest: {area.name} size {record['size']} does not match "
                f"the backup set size {area.size}")
        parsed[area.name] = {
            "file": _safe_name(record["file"]),
            "size": area.size,
            "sha256": _sha256_hex(record["sha256"]),
        }
    return parsed


def load_manifest(path: Path) -> dict[str, dict]:
    try:
        with Path(path).open("r", encoding="utf-8") as stream:
            return parse_manifest(json.load(stream))
    except OSError as error:
        raise Refusal(f"cannot read manifest {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise Refusal(f"manifest {path} is not JSON: {error}") from error


def verify_backup(backup_dir: Path, manifest_path: Path) -> dict[str, dict]:
    """Check presence, exact size and sha256 of every backup-set file."""
    files = load_manifest(manifest_path)
    findings: list[str] = []
    for area in BACKUP_SET:
        record = files[area.name]
        path = Path(backup_dir) / record["file"]
        try:
            stat = path.stat()
        except OSError:
            findings.append(f"{area.name}: {record['file']} is not present")
            continue
        if not path.is_file():
            findings.append(f"{area.name}: {record['file']} is not a regular file")
            continue
        if stat.st_size != record["size"]:
            findings.append(
                f"{area.name}: {record['file']} is {stat.st_size} bytes, "
                f"expected {record['size']}")
            continue
        actual = sha256_file(path)
        if actual != record["sha256"]:
            findings.append(
                f"{area.name}: {record['file']} is {actual}, manifest pins "
                f"{record['sha256']}")
    if findings:
        raise Refusal("backup set is not usable: " + "; ".join(findings))
    return files


def build_tool():
    """The sibling ``tools/lab-build.py`` module, loaded once.

    It owns the pinned 2019 preloader digest and the donor-table parser, so the
    lab gate reads the same pins the chain build does instead of copying them.
    """
    global _BUILD_TOOL
    if _BUILD_TOOL is None:
        path = Path(__file__).resolve().with_name("lab-build.py")
        spec = importlib.util.spec_from_file_location("lidar_lab_build_tool", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BUILD_TOOL = module
    return _BUILD_TOOL


_BUILD_TOOL = None


def stage_check(backup_dir: Path, manifest_path: Path, donor_table: Path,
                log: JsonlLog, *, dry_run: bool = False) -> dict:
    """Refuse an unsupported unit before the drill's first write.

    The backup must hold the pinned 2019 preloader in BOOT0 and a reviewed
    ``lk_a``/``tee1`` donor.  A unit that fails here is unsupported, and the
    restore drill never runs.
    """
    tool = build_tool()
    pin = tool.PRELOADER_SHA256
    if dry_run:
        print(f"DRY-RUN check: require boot0 sha256 {pin} and lk_a/tee1 in "
              f"{donor_table}", flush=True)
        log.event("check", "planned", preloader_sha256=pin,
                  donor_table=str(donor_table))
        return {"schema": SCHEMA_CHECK, "ok": True}

    files = verify_backup(backup_dir, manifest_path)
    boot0 = Path(backup_dir) / files["boot0"]["file"]
    digest = sha256_file(boot0)
    if digest != pin:
        raise Refusal(
            f"BOOT0 sha256 {digest} is not the pinned 2019 preloader {pin}; this port "
            "supports only a unit whose own BOOT0 holds it, so the drill is refused")
    try:
        allowlist = tool.read_donor_table(donor_table)
    except tool.Fail as error:
        raise Refusal(str(error)) from error
    donors = {}
    for area in DONOR_AREAS:
        digest = files[area]["sha256"]
        if digest not in allowlist[area]:
            raise Refusal(
                f"{area} sha256 {digest} is not a reviewed stock donor build; "
                "the drill is refused. To have a new firmware version reviewed, open an "
                f"issue at {tool.LIDAR_DONOR_REPORT} with the firmware version and this "
                "digest; never attach the dump, a path or a serial number")
        donors[area] = digest
    report = {
        "schema": SCHEMA_CHECK,
        "ok": True,
        "preloader_sha256": files["boot0"]["sha256"],
        "donors": donors,
    }
    log.event("check", "ok", preloader_sha256=report["preloader_sha256"],
              donors=donors)
    return report


def stage_identify(adapter: Amonet, log: JsonlLog) -> None:
    result = measure(adapter)
    if result is None:
        log.event("identify", "planned", check="hwcode/GPT geometry")
        return
    identity = result["identity"]
    log.event(
        "identify", "ok", hwcode=f"0x{identity['hwcode']:x}",
        flash_bytes=identity["flash_bytes"],
        boot_area_bytes=identity["boot_area_bytes"],
        partitions=len(result["geometry"]))


def stage_backup(adapter: Amonet, log: JsonlLog, backup_dir: Path,
                 manifest_path: Path) -> Path:
    if manifest_path.exists():
        raise Refusal(f"{manifest_path} already exists; a backup is never overwritten")
    if not adapter.dry_run:
        backup_dir.mkdir(parents=True, exist_ok=True)
        for area in BACKUP_SET:
            if (backup_dir / f"{area.name}.bin").exists():
                raise Refusal(
                    f"{backup_dir / (area.name + '.bin')} exists; use a new backup directory")

    result = measure(adapter)
    records: dict[str, dict] = {}
    for area in BACKUP_SET:
        path = backup_dir / f"{area.name}.bin"
        if adapter.dry_run:
            adapter.read_area(area)
            print(f"DRY-RUN backup: write {path} and record its sha256", flush=True)
            adapter.read_area(area)
            print("DRY-RUN backup: require the second read to hash to the first",
                  flush=True)
            continue
        first = adapter.read_area(area)
        if first is None:
            raise LabError(f"backup read of {area.name!r} returned no data")
        refuse_kaeru_expdb(area.name, first)
        write_bytes_atomic(path, first)
        second = adapter.read_area(area)
        if second is None or sha256_bytes(first) != sha256_bytes(second):
            raise Refusal(
                f"{area.name}: a fresh second readback does not hash to the first "
                "read; the backup is not trustworthy")
        records[area.name] = {
            "file": path.name,
            "size": area.size,
            "sha256": sha256_bytes(first),
        }
        log.event("backup", "wrote", area=area.name, bytes=area.size,
                  sha256=records[area.name]["sha256"])

    if adapter.dry_run:
        print(f"DRY-RUN backup: write manifest {manifest_path}", flush=True)
        return manifest_path
    if result is None:
        raise LabError("BROM identity returned no value")
    manifest = {
        "schema": SCHEMA_BACKUP,
        "device": {
            "hwcode": "0x8167",
            "flash_bytes": FLASH_BYTES,
            "boot_area_bytes": BOOT_AREA_BYTES,
        },
        "files": records,
    }
    write_json_atomic(manifest_path, manifest)
    verify_backup(backup_dir, manifest_path)
    log.event("backup", "manifest", path=str(manifest_path),
              sha256=sha256_file(manifest_path))
    return manifest_path


# ------------------------------------------------------------------- drill
def refuse_kaeru_expdb(name: str, data: bytes | None) -> None:
    """Refuse an expdb image whose start is a Kaeru header."""
    if name == "expdb" and data is not None and data.startswith(KAERU_EXPDB_MAGIC):
        raise Refusal(
            "expdb starts with the Kaeru magic; this unit already runs Kaeru, "
            "so neither backup nor drill may touch expdb")


def expect(data: bytes | None, expected: bytes, what: str) -> bytes:
    if data is None:
        raise LabError(f"{what}: read returned no data")
    if data != expected:
        raise Refusal(f"{what}: readback does not match the verified backup")
    return data


def stage_drill(adapter: Amonet, log: JsonlLog, backup_dir: Path,
                manifest_path: Path, report_path: Path) -> None:
    measure(adapter)
    if adapter.dry_run:
        for name in DRILL_ORDER:
            area = BY_NAME[name]
            adapter.read_area(area)
            if name == "boot0":
                adapter.write_area("boot0", SECTOR_BYTES,
                                   bytes(area.size - SECTOR_BYTES))
                adapter.read_area(area)
                adapter.write_area("boot0", 0, bytes(SECTOR_BYTES))
            else:
                adapter.write_area(name, 0, bytes(area.size))
            adapter.read_area(area)
            print(f"DRY-RUN drill: {name} is rewritten with the backup bytes "
                  "and read back", flush=True)
        adapter.read_area(BY_NAME["boot1"])
        print("DRY-RUN drill: verify boot1 only; never write it", flush=True)
        print(f"DRY-RUN drill: write report {report_path}", flush=True)
        return

    files = verify_backup(backup_dir, manifest_path)
    contents = {name: (Path(backup_dir) / record["file"]).read_bytes()
                for name, record in files.items()}
    refuse_kaeru_expdb("expdb", contents["expdb"])

    expect(adapter.read_area(BY_NAME["boot1"]), contents["boot1"],
           "drill boot1 (never_write)")

    for name in DRILL_ORDER:
        expected = contents[name]
        area = BY_NAME[name]
        expect(adapter.read_area(area), expected, f"drill pre-check {name}")
        if name == "boot0":
            adapter.write_area("boot0", SECTOR_BYTES, expected[SECTOR_BYTES:])
            expect(adapter.read_area(area)[SECTOR_BYTES:], expected[SECTOR_BYTES:],
                   "drill boot0 body")
            adapter.write_area("boot0", 0, expected[:SECTOR_BYTES])
            expect(adapter.read_area(area), expected, "drill boot0 sector 0 last")
        else:
            adapter.write_area(name, 0, expected)
            expect(adapter.read_area(area), expected, f"drill {name}")
        log.event("drill", "wrote", area=name, bytes=len(expected), same_byte=True)

    expect(adapter.read_area(BY_NAME["boot1"]), contents["boot1"],
           "drill boot1 after the drill")
    report = {
        "schema": SCHEMA_DRILL,
        "ok": True,
        "manifest_sha256": sha256_file(manifest_path),
        "areas": list(DRILL_ORDER),
        "boot1": "verified-unchanged",
    }
    write_json_atomic(report_path, report)
    log.event("drill", "ok", report=str(report_path), areas=list(DRILL_ORDER))


# --------------------------------------------------------------- stock boot
def stage_stock_boot(log: JsonlLog, report_path: Path, *, dry_run: bool,
                     prompt=input) -> None:
    print("Stock-boot check:")
    print("  1. Power the unit off and remove power.")
    print("  2. Apply power without USB and watch for a normal stock startup.")
    print("  3. Remove power again, then hold the Action button and apply power")
    print("     to re-enter BROM for the install stage.")
    if dry_run:
        print(f"DRY-RUN stock-boot: require the operator token {STOCK_BOOT_TOKEN!r} "
              f"and write {report_path}", flush=True)
        log.event("stock-boot", "planned", token=STOCK_BOOT_TOKEN)
        return
    answer = prompt(f"Type {STOCK_BOOT_TOKEN!r} after the stock unit started "
                    "normally: ").strip()
    if answer != STOCK_BOOT_TOKEN:
        raise Refusal("stock boot was not confirmed; no chain write is authorized")
    report = {"schema": SCHEMA_STOCK_BOOT, "ok": True, "confirmed_at": utc_stamp()}
    write_json_atomic(report_path, report)
    log.event("stock-boot", "ok", report=str(report_path))


# --------------------------------------------------------------------- cli
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the lab-only boot-chain gates for a Lidar unit in BROM.",
        allow_abbrev=False)
    parser.add_argument("--amonet", type=Path,
                        help="amonet checkout (required here or in the AMONET "
                             "environment variable)")
    parser.add_argument("--amonet-python", type=Path,
                        help="python for the amonet tool (default: this interpreter)")
    parser.add_argument("--simulate", type=Path,
                        help="drive the simulated BROM built from a backup directory")
    parser.add_argument("--log", type=Path, help="JSON-lines log path")
    parser.add_argument("--dry-run", action="store_true",
                        help="print every device operation without running it")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("identify", help="check BROM hwcode and the Lidar GPT geometry")

    backup_cmd = sub.add_parser("backup", help="read the boot-chain backup set")
    backup_cmd.add_argument("--backup-dir", required=True, type=Path)

    check = sub.add_parser(
        "check", help="refuse a BOOT0 preloader or donors the chain cannot use")
    check.add_argument("--backup-dir", required=True, type=Path)
    check.add_argument("--donor-table", required=True, type=Path,
                       help="the product's reviewed release/lidar-donors.json")

    drill = sub.add_parser("drill",
                           help="same-byte restore drill over the boot-chain areas")
    drill.add_argument("--backup-dir", required=True, type=Path)
    drill.add_argument("--report", type=Path)
    drill.add_argument("--yes", action="store_true", help="confirm the same-byte writes")

    stock = sub.add_parser("stock-boot", help="record the operator's stock-boot check")
    stock.add_argument("--report", required=True, type=Path)
    return parser


def _default_log(args) -> Path:
    if args.log:
        return args.log
    return Path("lidar-lab-logs") / f"lab-{utc_stamp()}.jsonl"


def _make_adapter(args) -> Amonet:
    checkout = args.amonet or os.environ.get("AMONET")
    if not checkout:
        raise LabError("amonet checkout not found: pass --amonet or set AMONET")
    return Amonet(checkout, python=args.amonet_python, simulate=args.simulate,
                  dry_run=args.dry_run)


def main(argv=None, *, adapter_factory=None, prompt=input) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    log = JsonlLog(_default_log(args))
    log.event("cli", "start", command=args.command,
              argv=list(sys.argv[1:] if argv is None else argv))
    try:
        if args.command == "stock-boot":
            stage_stock_boot(log, args.report, dry_run=args.dry_run, prompt=prompt)
        elif args.command == "check":
            stage_check(args.backup_dir, args.backup_dir / "backup-manifest.json",
                        args.donor_table, log, dry_run=args.dry_run)
        else:
            factory = adapter_factory or _make_adapter
            adapter = factory(args)
            if args.command == "identify":
                stage_identify(adapter, log)
            elif args.command == "backup":
                stage_backup(adapter, log, args.backup_dir,
                             args.backup_dir / "backup-manifest.json")
            elif args.command == "drill":
                if not args.yes and not args.dry_run:
                    raise Refusal(
                        "the drill writes same-byte data; pass --yes after approval")
                report = args.report or args.backup_dir / "drill-report.json"
                stage_drill(adapter, log, args.backup_dir,
                            args.backup_dir / "backup-manifest.json", report)
        log.event("cli", "ok", command=args.command)
        return 0
    except Refusal as error:
        log.event("cli", "refused", command=args.command, error=str(error))
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except LabError as error:
        log.event("cli", "failed", command=args.command, error=str(error))
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    finally:
        print(f"log: {log.path}")


if __name__ == "__main__":
    sys.exit(main())

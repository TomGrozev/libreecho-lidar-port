#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run the lab-only boot-chain gates, then the one-shot Lidar installer.

The upstream installer matches the other targets: identify, backup, install
the chain, wait for Kaeru fastboot, confirm the LIDAR product, and flash.  The
restore drill and the stock-boot power-cycle check are lab gates, so this tool
runs them from this repository against the unit in BROM and only then hands
off to the one-shot installer.

The chain is built on this machine, not unpacked from a vendor archive. After
the gates, this tool hands off to the one-shot installer with
``--build-lidar-chain`` and ``--lidar-backup-dir``: the installer verifies the
session's backup (or takes one), copies the unit's own BOOT0 area 1 as the
pinned 2019 preloader, and builds Kaeru and Koboreru from the backup's own
``lk_a`` and ``tee1``. A unit whose BOOT0 holds any other preloader is
unsupported.

The lab gates live in this repository (``tools/lidar_lab.py``) and drive the
Amonet Lidar BROM tool for every read and write.  The session directory holds
the lab backup, the drill report, the stock-boot report and the lab log.  It
contains Amazon firmware read from the unit, so it must sit outside this
checkout or under `private/`.

    python3 tools/lab-install.py private/lidar-session \\
        --release-dir work/builds/v0.2.69/release \\
        --release-tag radar-puffin-build-abc1234-0123456789abcdef-0123456789abcdef --yes

The session directory keeps the reports. The stock backup is taken outside the
checkout instead, under `~/.local/state/libreecho-lab/<session>/backup` by
default (`LIBREECHO_LAB_BACKUP_ROOT` overrides it), because the product
installer refuses a backup inside a git checkout.

The drill rewrites the boot-chain areas with their own bytes, and the handoff
flashes LibreEcho, so both need `--yes` after your approval.  The stock-boot
stage still prompts on the terminal for its operator token.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
LAB_TOOL = ROOT / "tools/lidar_lab.py"
AMONET = WORK / "integration/amonet"
INSTALLER = WORK / "integration/LibreEcho/tools/libreecho-install.py"
RUN_ONE_SHOT = WORK / "integration/LibreEcho/tools/run-one-shot.sh"


def build_tool():
    """The sibling ``tools/lab-build.py`` module, loaded once.

    It owns the donor-table path, so this tool and the chain build read the
    same file instead of naming it twice.
    """
    global _BUILD_TOOL
    if _BUILD_TOOL is None:
        path = ROOT / "tools" / "lab-build.py"
        spec = importlib.util.spec_from_file_location("lab_install_build_tool", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BUILD_TOOL = module
    return _BUILD_TOOL


_BUILD_TOOL = None
DONOR_TABLE = WORK / "integration/LibreEcho" / build_tool().LIDAR_DONORS_REL


class Fail(RuntimeError):
    """The request is unsafe or a required input is missing."""


def require_private_output(path: Path, root: Path = ROOT) -> Path:
    """Require the session under private/: it holds unit bytes that never publish."""
    resolved = path.resolve()
    try:
        resolved.relative_to((root / "private").resolve())
    except ValueError:
        raise Fail(f"{path} is not under {root / 'private'}; use private/<session>") from None
    return resolved


def backup_root() -> Path:
    """Host-side parent for the stock backup, outside the checkout by default."""
    override = os.environ.get("LIBREECHO_LAB_BACKUP_ROOT")
    if override:
        return Path(override).expanduser()
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state).expanduser() if state else Path.home() / ".local/state"
    return base / "libreecho-lab"


def lab_backup_dir(session: Path) -> Path:
    """Where the gates take the stock backup, and the installer reuses it.

    The session under private/ keeps the reports, but the product installer refuses a
    backup directory inside a git checkout because it holds Amazon boot-chain bytes.
    """
    path = (backup_root() / session.name / "backup").resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError:
        return path
    raise Fail(f"{path} is inside {ROOT}; set LIBREECHO_LAB_BACKUP_ROOT to a "
               "directory outside the checkout")


def prepare_commands(session: Path, backup: Path, *,
                     dry_run: bool = False) -> list[list[str]]:
    """The lab gates in order; each item is one argv for lidar_lab.py."""
    common = [
        sys.executable, str(LAB_TOOL),
        "--amonet", str(AMONET), "--log", str(session / "prepare.jsonl")]
    if dry_run:
        common.append("--dry-run")
    return [
        [*common, "identify"],
        [*common, "backup", "--backup-dir", str(backup)],
        [*common, "check", "--backup-dir", str(backup),
         "--donor-table", str(DONOR_TABLE)],
        [*common, "drill", "--backup-dir", str(backup),
         "--report", str(session / "drill-report.json"), "--yes"],
        [*common, "stock-boot", "--report", str(session / "stock-boot-report.json")],
    ]


def installer_command(args, backup: Path) -> list[str]:
    """The local one-shot install of a lab build, after the gates."""
    return [
        sys.executable, str(INSTALLER), "one-shot",
        "--execute-hardware", "--target", "lidar",
        "--accept-unaccepted-target",
        "--release-dir", str(Path(args.release_dir).resolve()),
        "--release-tag", args.release_tag,
        "--build-lidar-chain",
        "--lidar-backup-dir", str(backup.resolve()),
        "--fastboot-serial", args.fastboot_serial,
        "--slots", args.slots,
    ]


def published_command(args, backup: Path) -> list[str]:
    """The published-release entry point, for a released Lidar tag."""
    return [
        str(RUN_ONE_SHOT), args.published,
        "--target", "lidar",
        "--accept-unaccepted-target",
        "--build-lidar-chain",
        "--lidar-backup-dir", str(backup.resolve()),
        "--fastboot-serial", args.fastboot_serial,
        "--slots", args.slots,
    ]


def run(argv: list[str]) -> int:
    print("+ " + " ".join(argv), flush=True)
    return subprocess.run(argv, cwd=ROOT).returncode


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the lab boot-chain gates, then the Lidar one-shot installer.",
        allow_abbrev=False)
    parser.add_argument("session", type=Path,
                        help="private session directory for the lab backup and reports")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--release-dir",
                        help="lab build directory from tools/lab-build.py")
    source.add_argument("--published", metavar="TAG",
                        help="run the published release through run-one-shot.sh instead")
    parser.add_argument("--release-tag", help="release tag recorded in provenance.json")
    parser.add_argument("--fastboot-serial", default="auto")
    parser.add_argument("--slots", default="both", choices=("a", "b", "both"))
    parser.add_argument("--yes", action="store_true",
                        help="approve the drill writes and the LibreEcho flash")
    parser.add_argument("--dry-run", action="store_true",
                        help="print every stage and the handoff without running it")
    args = parser.parse_args(argv)

    try:
        session = require_private_output(args.session)
        if args.release_dir and not args.release_tag:
            raise Fail("--release-dir needs --release-tag from the build provenance")
        targets = [LAB_TOOL, INSTALLER if args.release_dir else RUN_ONE_SHOT,
                   DONOR_TABLE]
        for path in targets:
            if not path.is_file():
                raise Fail(f"missing integration file: {path}; run tools/workspace.py init")
        if not args.dry_run and not args.yes:
            raise Fail("the drill writes and the flash need --yes after your approval")
        session.mkdir(parents=True, exist_ok=True)
        backup = lab_backup_dir(session)

        commands = prepare_commands(session, backup, dry_run=args.dry_run)
        if args.dry_run:
            for command in commands:
                print("+ " + " ".join(command), flush=True)
            handoff = published_command(args, backup) if args.published \
                else installer_command(args, backup)
            print("+ " + " ".join(handoff), flush=True)
            return 0

        # Each stage stops the run on failure. identify and backup only read, and
        # check refuses a unit whose BOOT0 is not the pinned 2019 preloader or whose
        # lk_a/tee1 are unreviewed, all before the drill's first write.
        for command in commands:
            status = run(command)
            if status != 0:
                print(f"ERROR: stage failed with exit {status}; nothing was installed",
                      file=sys.stderr)
                return status

        handoff = published_command(args, backup) if args.published \
            else installer_command(args, backup)
        print("Lab gates passed; handing off to the one-shot installer.", flush=True)
        return run(handoff)
    except Fail as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

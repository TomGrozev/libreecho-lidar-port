#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run the lab-only boot-chain gates, then the one-shot Lidar installer.

The upstream installer matches the other targets: identify, backup, install
the chain, wait for Kaeru fastboot, confirm the LIDAR product, and flash.  The
restore drill and the stock-boot power-cycle check are lab gates, so this tool
runs them from this repository against the unit in BROM and only then hands
off to the one-shot installer.

The lab gates live in this repository (``tools/lidar_lab.py``) and drive the
Amonet Lidar BROM tool for every read and write.  The session directory holds
the lab backup, the drill report, the stock-boot report and the lab log.  It
contains Amazon firmware read from the unit, so it must sit outside this
checkout or under `private/`.

    python3 tools/lab-install.py private/lidar-session \\
        --release-dir work/builds/v0.2.69 --release-tag lidar-build-abc1234 \\
        --amonet-zip ~/Downloads/amonet-lidar-v1.0.0.zip --yes

The drill rewrites the boot-chain areas with their own bytes, and the handoff
flashes LibreEcho, so both need `--yes` after your approval.  The stock-boot
stage still prompts on the terminal for its operator token.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
LAB_TOOL = ROOT / "tools/lidar_lab.py"
AMONET = WORK / "integration/amonet"
INSTALLER = WORK / "integration/LibreEcho/tools/libreecho-install.py"
RUN_ONE_SHOT = WORK / "integration/LibreEcho/tools/run-one-shot.sh"
TRACKED_DIRS = ("private", "local", "local-firmware")


class Fail(RuntimeError):
    """The request is unsafe or a required input is missing."""


def require_private_output(path: Path, root: Path = ROOT) -> Path:
    """Refuse a session that would write unit bytes into the published tree."""
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return resolved
    if not relative.parts or relative.parts[0] not in TRACKED_DIRS:
        raise Fail(
            f"{path} is inside the checkout; use private/ or a path outside {root}")
    return resolved


def prepare_commands(session: Path, *, dry_run: bool = False) -> list[list[str]]:
    """The lab gates in order; each item is one argv for lidar_lab.py."""
    backup = session / "backup"
    common = [
        sys.executable, str(LAB_TOOL),
        "--amonet", str(AMONET), "--log", str(session / "prepare.jsonl")]
    if dry_run:
        common.append("--dry-run")
    return [
        [*common, "identify"],
        [*common, "backup", "--backup-dir", str(backup)],
        [*common, "drill", "--backup-dir", str(backup),
         "--report", str(session / "drill-report.json"), "--yes"],
        [*common, "stock-boot", "--report", str(session / "stock-boot-report.json")],
    ]


def installer_command(args) -> list[str]:
    """The local one-shot install of a lab build, after the gates."""
    return [
        sys.executable, str(INSTALLER), "one-shot",
        "--execute-hardware", "--target", "lidar",
        "--release-dir", str(Path(args.release_dir).resolve()),
        "--release-tag", args.release_tag,
        "--amonet-zip", str(Path(args.amonet_zip).resolve()),
        "--fastboot-serial", args.fastboot_serial,
        "--slots", args.slots,
    ]


def published_command(args) -> list[str]:
    """The published-release entry point, for a released Lidar tag."""
    return [
        str(RUN_ONE_SHOT), args.published,
        "--target", "lidar",
        "--amonet-zip", str(Path(args.amonet_zip).resolve()),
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
    parser.add_argument("--amonet-zip", required=True,
                        help="pinned amonet-lidar-v1.0.0.zip")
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
        if not Path(args.amonet_zip).is_file():
            raise Fail(f"Amonet ZIP not found: {args.amonet_zip}")
        targets = [LAB_TOOL, INSTALLER if args.release_dir else RUN_ONE_SHOT]
        for path in targets:
            if not path.is_file():
                raise Fail(f"missing integration file: {path}; run tools/workspace.py init")
        if not args.dry_run and not args.yes:
            raise Fail("the drill writes and the flash need --yes after your approval")
        session.mkdir(parents=True, exist_ok=True)

        for command in prepare_commands(session, dry_run=args.dry_run):
            if args.dry_run:
                print("+ " + " ".join(command), flush=True)
                continue
            status = run(command)
            if status != 0:
                print(f"ERROR: stage failed with exit {status}; nothing was installed",
                      file=sys.stderr)
                return status

        handoff = (published_command(args) if args.published
                   else installer_command(args))
        if args.dry_run:
            print("+ " + " ".join(handoff), flush=True)
            return 0
        print("Lab gates passed; handing off to the one-shot installer.", flush=True)
        return run(handoff)
    except Fail as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

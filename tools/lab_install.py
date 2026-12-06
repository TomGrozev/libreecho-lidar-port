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

    python3 tools/lab_install.py private/lidar-session \\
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
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import lab_build
import repo

LAB_TOOL_REL = "tools/lidar_lab.py"


class Fail(RuntimeError):
    """The request is unsafe or a required input is missing."""


@dataclass(frozen=True)
class Paths:
    """The workspace paths the gates and the handoff use."""

    ws: Path
    lab_tool: Path
    amonet: Path
    installer: Path
    run_one_shot: Path
    donor_table: Path


def workspace_paths(ws: Path) -> Paths:
    """Resolve the tools from the manifest roles, not from repository names."""
    ws = Path(ws)
    manifest = repo.load_manifest(ws)
    product = repo.repo_by_role(manifest, "libreecho")
    amonet = repo.repo_by_role(manifest, "amonet")
    if product is None or amonet is None:
        raise Fail("integration.json needs the 'libreecho' and 'amonet' roles")
    product_dir = repo.integration_path(ws, product)
    return Paths(
        ws=ws,
        lab_tool=ws / LAB_TOOL_REL,
        amonet=repo.integration_path(ws, amonet),
        installer=product_dir / "tools/libreecho-install.py",
        run_one_shot=product_dir / "tools/run-one-shot.sh",
        # The chain build owns the donor-table path, so both read the same file.
        donor_table=product_dir / lab_build.LIDAR_DONORS_REL,
    )


def require_private_output(path: Path, root: Path | None = None) -> Path:
    """Require the session under private/: it holds unit bytes that never publish."""
    root = repo.workspace_from() if root is None else Path(root)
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


def lab_backup_dir(session: Path, root: Path | None = None) -> Path:
    """Where the gates take the stock backup, and the installer reuses it.

    The session under private/ keeps the reports, but the product installer refuses a
    backup directory inside a git checkout because it holds Amazon boot-chain bytes.
    """
    root = repo.workspace_from() if root is None else Path(root)
    path = (backup_root() / session.name / "backup").resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return path
    raise Fail(f"{path} is inside {root}; set LIBREECHO_LAB_BACKUP_ROOT to a "
               "directory outside the checkout")


def prepare_commands(session: Path, backup: Path, *,
                     paths: Paths, dry_run: bool = False) -> list[list[str]]:
    """The lab gates in order; each item is one argv for lidar_lab.py."""
    common = [
        sys.executable, str(paths.lab_tool),
        "--amonet", str(paths.amonet), "--log", str(session / "prepare.jsonl")]
    if dry_run:
        common.append("--dry-run")
    return [
        [*common, "identify"],
        [*common, "backup", "--backup-dir", str(backup)],
        [*common, "check", "--backup-dir", str(backup),
         "--donor-table", str(paths.donor_table)],
        [*common, "drill", "--backup-dir", str(backup),
         "--report", str(session / "drill-report.json"), "--yes"],
        [*common, "stock-boot", "--report", str(session / "stock-boot-report.json")],
    ]


def installer_command(args, backup: Path, paths: Paths) -> list[str]:
    """The local one-shot install of a lab build, after the gates."""
    return [
        sys.executable, str(paths.installer), "one-shot",
        "--execute-hardware", "--target", "lidar",
        "--accept-unaccepted-target",
        "--release-dir", str(Path(args.release_dir).resolve()),
        "--release-tag", args.release_tag,
        "--build-lidar-chain",
        "--lidar-backup-dir", str(backup.resolve()),
        "--fastboot-serial", args.fastboot_serial,
        "--slots", args.slots,
    ]


def published_command(args, backup: Path, paths: Paths) -> list[str]:
    """The published-release entry point, for a released Lidar tag."""
    return [
        str(paths.run_one_shot), args.published,
        "--target", "lidar",
        "--accept-unaccepted-target",
        "--build-lidar-chain",
        "--lidar-backup-dir", str(backup.resolve()),
        "--fastboot-serial", args.fastboot_serial,
        "--slots", args.slots,
    ]


def run(argv: list[str], cwd: Path) -> int:
    print("+ " + " ".join(argv), flush=True)
    return subprocess.run(argv, cwd=cwd).returncode


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the lab boot-chain gates, then the Lidar one-shot installer.",
        allow_abbrev=False)
    parser.add_argument("session", type=Path,
                        help="private session directory for the lab backup and reports")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--release-dir",
                        help="lab build directory from tools/lab_build.py")
    source.add_argument("--published", metavar="TAG",
                        help="run the published release through run-one-shot.sh instead")
    parser.add_argument("--release-tag", help="release tag recorded in provenance.json")
    parser.add_argument("--fastboot-serial", default="auto")
    parser.add_argument("--slots", default="both", choices=("a", "b", "both"))
    parser.add_argument("--yes", action="store_true",
                        help="approve the drill writes and the LibreEcho flash")
    parser.add_argument("--dry-run", action="store_true",
                        help="print every stage and the handoff without running it")
    parser.add_argument("--workspace", default=None,
                        help="workspace root (default: parent of tools/, or $LIBREECHO_WORKSPACE)")
    args = parser.parse_args(argv)

    try:
        ws = repo.workspace_from(args)
        paths = workspace_paths(ws)
        session = require_private_output(args.session, ws)
        if args.release_dir and not args.release_tag:
            raise Fail("--release-dir needs --release-tag from the build provenance")
        targets = [paths.lab_tool,
                   paths.installer if args.release_dir else paths.run_one_shot,
                   paths.donor_table]
        for path in targets:
            if not path.is_file():
                raise Fail(f"missing integration file: {path}; run tools/workspace.py init")
        if not args.dry_run and not args.yes:
            raise Fail("the drill writes and the flash need --yes after your approval")
        session.mkdir(parents=True, exist_ok=True)
        backup = lab_backup_dir(session, ws)

        commands = prepare_commands(session, backup, paths=paths, dry_run=args.dry_run)
        if args.dry_run:
            for command in commands:
                print("+ " + " ".join(command), flush=True)
            handoff = published_command(args, backup, paths) if args.published \
                else installer_command(args, backup, paths)
            print("+ " + " ".join(handoff), flush=True)
            return 0

        # Each stage stops the run on failure. identify and backup only read, and
        # check refuses a unit whose BOOT0 is not the pinned 2019 preloader or whose
        # lk_a/tee1 are unreviewed, all before the drill's first write.
        for command in commands:
            status = run(command, ws)
            if status != 0:
                print(f"ERROR: stage failed with exit {status}; nothing was installed",
                      file=sys.stderr)
                return status

        handoff = published_command(args, backup, paths) if args.published \
            else installer_command(args, backup, paths)
        print("Lab gates passed; handing off to the one-shot installer.", flush=True)
        return run(handoff, ws)
    except (Fail, repo.Fail) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

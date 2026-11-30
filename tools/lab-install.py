#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run the lab-only boot-chain gates, then the one-shot Lidar installer.

The upstream installer matches the other targets: identify, backup, install
the chain, wait for Kaeru fastboot, confirm the LIDAR product, and flash.  The
restore drill and the stock-boot power-cycle check are lab gates, so this tool
runs them from this repository against the unit in BROM and only then hands
off to the one-shot installer.

The chain is built on this machine, not unpacked from a vendor archive. The
chain directory holds Kaeru, Koboreru, the pinned 2019 preloader and the
Amonet chain-writer tree, and the installer takes it as ``--lidar-chain DIR``.
When the directory is not yet populated, this tool builds it with
``tools/lab-build.py boot-chain`` from the session's verified backup. The
preloader is the unit's own BOOT0 only when that matches the pinned 2019
digest; otherwise the operator supplies it with ``--preloader``.

The lab gates live in this repository (``tools/lidar_lab.py``) and drive the
Amonet Lidar BROM tool for every read and write.  The session directory holds
the lab backup, the drill report, the stock-boot report and the lab log.  It
contains Amazon firmware read from the unit, so it must sit outside this
checkout or under `private/`.

    python3 tools/lab-install.py private/lidar-session \\
        --release-dir work/builds/v0.2.69 --release-tag lidar-build-abc1234 \\
        --lidar-chain private/lidar-session/chain --yes

The drill rewrites the boot-chain areas with their own bytes, and the handoff
flashes LibreEcho, so both need `--yes` after your approval.  The stock-boot
stage still prompts on the terminal for its operator token.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
LAB_TOOL = ROOT / "tools/lidar_lab.py"
BUILD_TOOL = ROOT / "tools/lab-build.py"
AMONET = WORK / "integration/amonet"
INSTALLER = WORK / "integration/LibreEcho/tools/libreecho-install.py"
RUN_ONE_SHOT = WORK / "integration/LibreEcho/tools/run-one-shot.sh"

# The Amazon-signed 2019 preloader. The chain writer and lab-build pin the same
# digest; a chain misspelled here would be refused later, so test_lab_install
# checks the three copies agree.
PRELOADER_SHA256 = "fb987ad9cd2af5e4d86e6476f1f154e555795d915d247a23110b80ed0363de45"
PRELOADER = "preloader.img"
CHAIN_IMAGES = ("lidar-kaeru.bin", "tee-payload.bin", PRELOADER)
CHAIN_TREE = ("bootrom-step.sh", "modules")


class Fail(RuntimeError):
    """The request is unsafe or a required input is missing."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def require_private_output(path: Path, root: Path = ROOT) -> Path:
    """Require the session under private/: it holds unit bytes that never publish."""
    resolved = path.resolve()
    try:
        resolved.relative_to((root / "private").resolve())
    except ValueError:
        raise Fail(f"{path} is not under {root / 'private'}; use private/<session>") from None
    return resolved


def check_preloader(path: Path) -> str:
    """Return the digest of a supplied preloader, refusing anything but the pin."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise Fail(f"preloader not found: {path}")
    digest = sha256_file(path)
    if digest != PRELOADER_SHA256:
        raise Fail(f"{path} is sha256 {digest}, not the pinned 2019 preloader "
                   f"{PRELOADER_SHA256}; use the unit's own 2019 preloader, not a "
                   "stock or newer image")
    return digest


def resolve_preloader(backup_dir: Path, supplied) -> tuple[Path, str]:
    """The pinned preloader from --preloader, or the backup's own boot0.

    Returns the path and its source label. The caller runs this before the
    first write, so a missing preloader stops the run while the unit is still
    untouched.
    """
    if supplied:
        path = Path(supplied).expanduser().resolve()
        check_preloader(path)
        return path, "operator-supplied"
    boot0 = Path(backup_dir).expanduser().resolve() / "boot0.bin"
    if boot0.is_file() and sha256_file(boot0) == PRELOADER_SHA256:
        return boot0, "unit-boot0"
    raise Fail("no pinned 2019 preloader: the backup's boot0 is not the signed 2019 "
               "image, so pass --preloader with a copy checked against the pin")


def chain_populated(chain_dir: Path) -> bool:
    """True when the directory already holds the chain and its writer tree."""
    chain_dir = Path(chain_dir)
    return (all((chain_dir / name).is_file() for name in CHAIN_IMAGES)
            and all((chain_dir / name).exists() for name in CHAIN_TREE))


def validate_chain(chain_dir: Path) -> None:
    """Refuse a chain directory that is not exactly what --lidar-chain expects."""
    chain_dir = Path(chain_dir)
    missing = [name for name in CHAIN_IMAGES + CHAIN_TREE
               if not (chain_dir / name).is_file()
               and not (chain_dir / name).is_dir()]
    if missing:
        raise Fail(f"{chain_dir} is missing {', '.join(missing)}; "
                   "let this tool build the chain or point --lidar-chain at one")
    digest = sha256_file(chain_dir / PRELOADER)
    if digest != PRELOADER_SHA256:
        raise Fail(f"{chain_dir / PRELOADER} is sha256 {digest}, not the pinned 2019 "
                   f"preloader {PRELOADER_SHA256}")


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


def chain_build_command(session: Path, chain_dir: Path, preloader: Path) -> list[str]:
    """Build the chain directory from the session's verified backup."""
    return [
        sys.executable, str(BUILD_TOOL), "boot-chain",
        "--backup-dir", str(session / "backup"),
        "--out", str(chain_dir),
        "--preloader", str(preloader),
    ]


def installer_command(args) -> list[str]:
    """The local one-shot install of a lab build, after the gates."""
    return [
        sys.executable, str(INSTALLER), "one-shot",
        "--execute-hardware", "--target", "lidar",
        "--accept-unaccepted-target",
        "--release-dir", str(Path(args.release_dir).resolve()),
        "--release-tag", args.release_tag,
        "--lidar-chain", str(Path(args.lidar_chain).resolve()),
        "--fastboot-serial", args.fastboot_serial,
        "--slots", args.slots,
    ]


def published_command(args) -> list[str]:
    """The published-release entry point, for a released Lidar tag."""
    return [
        str(RUN_ONE_SHOT), args.published,
        "--target", "lidar",
        "--accept-unaccepted-target",
        "--lidar-chain", str(Path(args.lidar_chain).resolve()),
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
    parser.add_argument("--lidar-chain", required=True,
                        help="chain directory, built here when it is not already populated")
    parser.add_argument("--preloader",
                        help="the pinned 2019 preloader, used when the chain directory "
                             "has no preloader.img and the backup's boot0 does not match")
    parser.add_argument("--fastboot-serial", default="auto")
    parser.add_argument("--slots", default="both", choices=("a", "b", "both"))
    parser.add_argument("--yes", action="store_true",
                        help="approve the drill writes and the LibreEcho flash")
    parser.add_argument("--dry-run", action="store_true",
                        help="print every stage and the handoff without running it")
    args = parser.parse_args(argv)

    try:
        session = require_private_output(args.session)
        chain_dir = Path(args.lidar_chain).expanduser().resolve()
        if args.release_dir and not args.release_tag:
            raise Fail("--release-dir needs --release-tag from the build provenance")
        if args.preloader:
            # A wrong supplied file is refused before any gate reads or writes.
            check_preloader(Path(args.preloader))
        targets = [LAB_TOOL, INSTALLER if args.release_dir else RUN_ONE_SHOT]
        for path in targets:
            if not path.is_file():
                raise Fail(f"missing integration file: {path}; run tools/workspace.py init")
        if not args.dry_run and not args.yes:
            raise Fail("the drill writes and the flash need --yes after your approval")
        session.mkdir(parents=True, exist_ok=True)

        commands = prepare_commands(session, dry_run=args.dry_run)
        if args.dry_run:
            for command in commands:
                print("+ " + " ".join(command), flush=True)
            if not chain_populated(chain_dir):
                planned = Path(args.preloader) if args.preloader else \
                    session / "backup/boot0.bin"
                print("+ " + " ".join(chain_build_command(session, chain_dir, planned)),
                      flush=True)
            handoff = published_command(args) if args.published else installer_command(args)
            print("+ " + " ".join(handoff), flush=True)
            return 0

        # identify and backup only read. The preloader is resolved after the
        # backup and before the first write, so a missing input stops here.
        for command in commands[:2]:
            status = run(command)
            if status != 0:
                print(f"ERROR: stage failed with exit {status}; nothing was installed",
                      file=sys.stderr)
                return status

        preloader, _source = resolve_preloader(session / "backup", args.preloader)
        if chain_populated(chain_dir):
            validate_chain(chain_dir)

        for command in commands[2:]:
            status = run(command)
            if status != 0:
                print(f"ERROR: stage failed with exit {status}; nothing was installed",
                      file=sys.stderr)
                return status

        if not chain_populated(chain_dir):
            status = run(chain_build_command(session, chain_dir, preloader))
            if status != 0:
                print(f"ERROR: chain build failed with exit {status}; nothing was installed",
                      file=sys.stderr)
                return status
            validate_chain(chain_dir)

        handoff = published_command(args) if args.published else installer_command(args)
        print("Lab gates passed; handing off to the one-shot installer.", flush=True)
        return run(handoff)
    except Fail as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Shared workspace, manifest, lock and git helpers for the tools.

Every tool resolves the workspace root the same way (`--workspace`, else
`$LIBREECHO_WORKSPACE`, else the checkout above `tools/`), reads the manifest
and the lock through this module, and runs git through one wrapper. Fork and
integration worktrees are derived from the manifest name, so the manifest
carries no paths: `work/forks/<name>` and `work/integration/<name>`.

The manifest schema is version 2. Each repo has a unique `role` naming what it
is (the product, a platform or UI tree, the kernel, the installer web tree, or
a boot-chain component); code that needs a particular repository looks it up
by role instead of by a name suffix or a hard-coded path.
"""

import datetime
import hashlib
import json
import os
import subprocess
from pathlib import Path

SCHEMA_VERSION = 2
INTEGRATION_BRANCH = "integration"
LOCK_REL = "work/integration/integration.lock.json"
ROLES = (
    "libreecho",
    "platform",
    "ui",
    "linux",
    "installer-web",
    "kaeru",
    "amonet",
    "koboreru",
)


class Fail(Exception):
    """A workspace-scoped failure: report it and exit."""


def workspace_from(args=None):
    """The workspace root: `args.workspace`, `$LIBREECHO_WORKSPACE`, or this checkout."""
    ws = getattr(args, "workspace", None) or os.environ.get("LIBREECHO_WORKSPACE")
    if ws:
        return Path(ws).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


def fork_path(ws, repo):
    """The gitignored clone of one manifest repo."""
    return Path(ws) / "work" / "forks" / repo["name"]


def integration_path(ws, repo):
    """The generated integration worktree of one manifest repo."""
    return Path(ws) / "work" / "integration" / repo["name"]


def repo_by_role(manifest, role):
    """The manifest repo with `role`, or None."""
    for repo in manifest.get("repos", []):
        if repo.get("role") == role:
            return repo
    return None


def upstream_pr_numbers(repo):
    """Every upstream PR head a repo merges, deduplicated, in merge order.

    The repo's own `upstream_prs` come first, then each declared base's. Both
    fetch paths need the whole list: `workspace.py init` primes the clone and
    `rebuild` regenerates the bases, which merge the same heads.
    """
    return list(dict.fromkeys([
        *repo.get("upstream_prs", []),
        *(number for spec in repo.get("bases", {}).values()
          for number in spec.get("upstream_prs", [])),
    ]))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise Fail(f"missing file: {path}") from None
    except json.JSONDecodeError as exc:
        raise Fail(f"invalid JSON in {path}: {exc}") from exc


def read_lock(ws, missing_message=None):
    """The integration lock, with a caller-specific message when it is absent."""
    path = Path(ws) / LOCK_REL
    if not path.is_file():
        raise Fail(missing_message or f"missing file: {path}")
    return load_json(path)


def git(repo, *args, check=True):
    """Run git in `repo`; raise Fail with stderr when check is set."""
    # The only commits made here are generated integration merges of already-signed
    # topic commits; they are never pushed, so they are not signed.
    proc = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        text=True,
        capture_output=True,
    )
    if check and proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise Fail(f"git {' '.join(args)}: {detail}")
    return proc


def git_out(repo, *args):
    return git(repo, *args).stdout.strip()


def rev(repo, revish):
    proc = git(repo, "rev-parse", "--verify", "--quiet", revish, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


def is_git_repo(path):
    if not path.is_dir():
        return False
    return git(path, "rev-parse", "--git-dir", check=False).returncode == 0


def rel_to_ws(ws, path):
    try:
        return str(Path(path).resolve().relative_to(Path(ws).resolve()))
    except ValueError:
        return str(path)


def load_manifest(ws):
    """Read and validate `integration.json`; raise Fail with the reason."""
    path = Path(ws) / "integration.json"
    doc = load_json(path)
    version = doc.get("schema_version")
    if version != SCHEMA_VERSION:
        if version == 1:
            raise Fail(
                f"{path}: schema_version 1 is no longer supported; upgrade the "
                "manifest to schema_version 2 (each repo needs a unique role; "
                "path and integration_path are derived from the name)"
            )
        raise Fail(f"{path}: unsupported schema_version {version!r}")
    default_since = doc.get("history_since")
    if not isinstance(default_since, str) or not default_since:
        raise Fail(f"{path}: missing top-level \"history_since\" date")
    try:
        datetime.date.fromisoformat(default_since)
    except ValueError:
        raise Fail(f"{path}: history_since {default_since!r} is not YYYY-MM-DD") from None
    seen = set()
    roles = set()
    for repo in doc.get("repos", []):
        for key in ("name", "role", "base", "topics"):
            if key not in repo:
                raise Fail(f"{path}: repo entry missing {key!r}: {repo}")
        if repo["name"] in seen:
            raise Fail(f"{path}: duplicate repo {repo['name']!r}")
        seen.add(repo["name"])
        role = repo["role"]
        if not isinstance(role, str) or role not in ROLES:
            raise Fail(
                f"{path}: {repo['name']}: role {role!r} is not one of "
                + ", ".join(ROLES)
            )
        if role in roles:
            raise Fail(f"{path}: duplicate role {role!r}")
        roles.add(role)
        since = repo.setdefault("history_since", default_since)
        try:
            datetime.date.fromisoformat(since)
        except (TypeError, ValueError):
            raise Fail(
                f"{path}: {repo['name']}: history_since {since!r} is not YYYY-MM-DD"
            ) from None
        bases = repo.get("bases", {})
        if not isinstance(bases, dict):
            raise Fail(f"{path}: {repo['name']}: bases must be an object")
        if not isinstance(repo["topics"], list):
            raise Fail(f"{path}: {repo['name']}: topics must be a list")
        earlier = set()
        for topic in repo["topics"]:
            if "branch" not in topic:
                raise Fail(f"{path}: {repo['name']}: topic missing 'branch'")
            # A topic may stack on the repo base, on a generated base, or on a
            # topic declared before it. Anything else would merge a ref
            # `rebuild` never materializes.
            base = topic.get("base")
            if base is not None:
                allowed = {repo["base"], *bases, *earlier}
                if not isinstance(base, str) or base not in allowed:
                    raise Fail(
                        f"{path}: {repo['name']}: topic {topic['branch']} base "
                        f"{base!r} is not the repo base, a declared generated "
                        "base or an earlier topic"
                    )
            earlier.add(topic["branch"])
        prs = repo.get("upstream_prs", [])
        if not isinstance(prs, list) or any(
                not isinstance(number, int) or isinstance(number, bool) or number <= 0
                for number in prs):
            raise Fail(f"{path}: {repo['name']}: upstream_prs must be positive integers")
        if len(set(prs)) != len(prs):
            raise Fail(f"{path}: {repo['name']}: upstream_prs repeats a number")
    return doc

#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Rebuild per-repo `integration` branches from the topic branches in
`integration.json`.

The integration branch is never edited by hand: it is recreated from the
manifest's base plus `git merge --no-ff` of every topic, in manifest order.
Conflicts are resolved on the topic branch; when a merge must be resolved in
the integration or generated-base worktree, `capture-resolution` records it in
the committed store under `integration/resolutions/`, keyed by the merge's
index stages. A rebuild replays the stored bytes and fails closed when the
inputs changed.

Commands:
  status [repo...]          show branch state, merge state, dirty worktrees and
                            overlapping topic changes; --strict exits 1 on a
                            dirty worktree or a topic not based on the manifest base
  audit [repo...]           report topics already merged upstream, duplicate
                            patch-ids, topics cut from another base and fork
                            branches the manifest does not list; exits 1 on any
  rebuild [repo...]         recreate the integration branch and lock file
  capture-resolution        record a conflict resolution from a worktree with a
                            merge in progress, then commit the merge
  check-lock                verify the lock matches the worktrees on disk
  prune-resolutions         list (or with --apply delete) stored resolutions
                            that no current manifest merge replays

Paths are resolved against the workspace root (the parent of tools/). Override
with --workspace or LIBREECHO_WORKSPACE.
"""

import argparse
import datetime
import fcntl
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

from repo import (
    INTEGRATION_BRANCH,
    LOCK_REL,
    Fail,
    fork_path,
    git,
    git_out,
    integration_path,
    is_git_repo,
    load_json,
    load_manifest,
    read_lock,
    rel_to_ws,
    rev,
    sha256_file,
    workspace_from,
)

# The lock format is independent of the manifest schema; it stays version 1.
LOCK_SCHEMA_VERSION = 1
RESOLUTIONS_REL = "integration/resolutions"
RESOLUTION_SCHEMA_VERSION = 1


def upstream_pr_ref(number):
    """The local ref upstream PR `number` is fetched into."""
    return f"refs/heads/upstream-pr/{number}"


def base_remote(repo_dir, base):
    """Return the configured remote when base is a remote-tracking ref.

    Anything else (a tag such as `v2026.10`, or a local ref) returns None; the
    caller then skips the branch fetch and may fetch tags instead.
    """
    ref = base
    if ref.startswith("refs/remotes/"):
        ref = ref[len("refs/remotes/"):]
    elif ref.startswith("remotes/"):
        ref = ref[len("remotes/"):]
    if "/" not in ref:
        return None
    remote = ref.split("/", 1)[0]
    proc = git(repo_dir, "remote", check=False)
    remotes = proc.stdout.split() if proc.returncode == 0 else []
    return remote if remote in remotes else None


def branch_exists(repo, branch):
    return rev(repo, f"refs/heads/{branch}") is not None


def history_since(repo):
    """The shallow boundary a fork clone and its fetches are cut at."""
    since = repo.get("history_since")
    if not since:
        raise Fail(
            f"{repo.get('name', 'repo')}: integration.json has no "
            f"\"history_since\" date"
        )
    return since


def base_branch(base):
    """The branch part of a remote-tracking base, or None for a tag/local ref."""
    ref = base
    if ref.startswith("refs/remotes/"):
        ref = ref[len("refs/remotes/"):]
    elif ref.startswith("remotes/"):
        ref = ref[len("remotes/"):]
    return ref.split("/", 1)[1] if "/" in ref else None


def branch_refspec(remote, branch):
    return f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"


def pr_refspec(number):
    return f"+refs/pull/{number}/head:{upstream_pr_ref(number)}"


def fetch_shallow(repo_dir, repo, remote, refspecs):
    """Fetch exactly `refspecs` from `remote`, cut at the repo's history_since.

    Callers build the refspecs from the manifest, so a fetch never walks every
    branch or tag on the remote.
    """
    if not refspecs:
        return
    since = history_since(repo)
    # A `.git/shallow` entry whose commit is absent locally makes the fetch die
    # with "error in object: unshallow <sha>" once the server deepens past it.
    # `git prune` drops such entries; `--expire=never` keeps every object.
    git(repo_dir, "prune", "--expire=never")
    proc = git(repo_dir, "fetch", "--no-tags", "--force",
               f"--shallow-since={since}", remote, *refspecs, check=False)
    if proc.returncode != 0:
        raise Fail(
            f"git fetch --shallow-since={since} {remote}: "
            f"{proc.stderr.strip() or 'failed'}"
        )


def shallow_boundary(repo_dir):
    """The commits where this clone's history is cut; empty when complete."""
    proc = git(repo_dir, "rev-parse", "--is-shallow-repository", check=False)
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        return set()
    path = Path(git_out(repo_dir, "rev-parse", "--git-path", "shallow"))
    if not path.is_absolute():
        path = Path(repo_dir) / path
    try:
        return set(path.read_text(encoding="utf-8").split())
    except FileNotFoundError:
        return set()


def require_merge_base(repo_dir, repo, older, newer, label):
    """Fail clearly when the shallow cut hides the merge base a merge needs."""
    proc = git(repo_dir, "merge-base", older, newer, check=False)
    if proc.returncode == 0:
        return proc.stdout.strip()
    detail = proc.stderr.strip() or "no merge base"
    if not shallow_boundary(repo_dir):
        raise Fail(f"{label}: {detail}")
    raise Fail(
        f"{label}: {detail}; the clone's history is cut at "
        f"history_since={history_since(repo)}. Set that repo's "
        f"\"history_since\" override in integration.json to a date before the "
        f"merge base and refetch."
    )


def select_repos(manifest, names):
    repos = manifest["repos"]
    if not names:
        return repos
    by_name = {r["name"]: r for r in repos}
    unknown = [n for n in names if n not in by_name]
    if unknown:
        raise Fail(f"unknown repo(s): {', '.join(unknown)} (known: {', '.join(by_name)})")
    wanted = set(names)
    return [r for r in repos if r["name"] in wanted]


# --------------------------------------------------------------------------
# status


def worktrees(repo_dir):
    """Parse `git worktree list --porcelain` into dicts."""
    out = git_out(repo_dir, "worktree", "list", "--porcelain")
    entries, current = [], {}
    for line in out.splitlines():
        if not line:
            if current:
                entries.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        if key == "branch":
            current["branch"] = value[len("refs/heads/"):] if value.startswith("refs/heads/") else value
        else:
            current[key] = value
    if current:
        entries.append(current)
    return entries


def dirty_paths(path):
    proc = git(path, "status", "--porcelain", check=False)
    if proc.returncode != 0:
        return None
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def topic_files(repo_dir, base_sha, branch):
    mb = rev(repo_dir, f"refs/heads/{branch}")
    if not mb:
        return []
    proc = git(repo_dir, "diff", "--name-only", base_sha, mb, check=False)
    if proc.returncode != 0:
        return []
    return [ln for ln in proc.stdout.splitlines() if ln]


def upstream_merged(repo_dir, base, branch):
    """Return (label, unique_count)."""
    proc = git(repo_dir, "cherry", base, f"refs/heads/{branch}", check=False)
    if proc.returncode != 0:
        return "unknown (git cherry failed)", 0
    unique = [ln for ln in proc.stdout.splitlines() if ln[:1] == "+"]
    if not unique:
        return "yes", 0
    return "no", len(unique)


def based_on(repo_dir, base_sha, branch):
    """The branch contains the manifest base commit."""
    proc = git(repo_dir, "merge-base", "--is-ancestor", base_sha,
               f"refs/heads/{branch}", check=False)
    return proc.returncode == 0


def based_on_any(repo_dir, roots, branch):
    """The branch contains one of the manifest roots (base or upstream PR)."""
    return any(based_on(repo_dir, root, branch) for root in roots)


def patch_ids(repo_dir, log_args):
    """Map commit sha to stable patch-id for the commits `git log` selects.

    `git patch-id --stable` keys on the diff, so a cherry-pick gets the same id
    as the commit it copies and the audit can spot duplicates.
    """
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "log", "--no-merges", "--patch",
         "--format=commit %H", *log_args],
        text=True, capture_output=True,
    )
    if proc.returncode != 0:
        return None
    pid = subprocess.run(["git", "patch-id", "--stable"],
                         input=proc.stdout, text=True, capture_output=True)
    if pid.returncode != 0:
        return None
    pairs = {}
    for line in pid.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            pairs[parts[1]] = parts[0]
    return pairs


def own_patch_ids(repo_dir, excluded, branch, other_branches):
    """Patch-ids of the commits unique to `branch`, not a parent topic's.

    `excluded` holds the base and upstream PR head commits. Stacked topics share
    their parent's commits; subtracting the other heads leaves only the commits
    this topic adds, so a shared ancestor is not mistaken for a duplicate.
    """
    log_args = [f"refs/heads/{branch}", "--not", *excluded]
    if other_branches:
        log_args += [f"refs/heads/{b}" for b in other_branches]
    return patch_ids(repo_dir, log_args)


def summarize_commits(repo_dir, shas, limit=3):
    bits = []
    for sha in shas[:limit]:
        subject = git(repo_dir, "show", "-s", "--format=%s", sha,
                      check=False).stdout.strip()
        bits.append(f"{sha[:8]} {subject}".strip())
    if len(shas) > limit:
        bits.append(f"+{len(shas) - limit} more")
    return ", ".join(bits)


def cmd_status(ws, manifest, names, strict=False):
    repos = select_repos(manifest, names)
    problems = []
    for repo in repos:
        name = repo["name"]
        repo_dir = fork_path(ws, repo)
        print(f"== {name} ({rel_to_ws(ws, repo_dir)})")
        if not is_git_repo(repo_dir):
            print(f"   ERROR: not a git repository: {rel_to_ws(ws, repo_dir)}")
            continue

        base = repo["base"]
        remote = base_remote(repo_dir, base)
        base_sha = rev(repo_dir, f"{base}^{{commit}}")
        roots = [base_sha] if base_sha else []
        for number in repo.get("upstream_prs", []):
            sha = rev(repo_dir, upstream_pr_ref(number))
            if sha:
                roots.append(sha)
        kind = "" if remote else " (tag/local ref)"
        if base_sha:
            print(f"   base {base}{kind} @ {base_sha[:10]}")
        elif remote:
            print(f"   base {base}: MISSING (fetch {remote}?)")
        else:
            print(f"   base {base}{kind}: MISSING (fetch tags?)")

        ip = integration_path(ws, repo)
        wts = worktrees(repo_dir)
        integ = next((w for w in wts if Path(w["worktree"]).resolve() == ip.resolve()), None)
        if integ is None:
            print(f"   integration {rel_to_ws(ws, ip)}: no worktree")
        else:
            head = rev(ip, "HEAD")
            changed = dirty_paths(ip) or []
            state = "dirty" if changed else "clean"
            print(
                f"   integration {rel_to_ws(ws, ip)}: branch {integ.get('branch', 'detached')}"
                f" @ {(head or '')[:10]}, {state}"
            )
            if changed:
                problems.append(
                    f"{name}: integration worktree {rel_to_ws(ws, ip)} is dirty"
                )

        file_sets = {}
        for topic in repo["topics"]:
            branch = topic["branch"]
            scope = topic.get("scope", "?")
            if not branch_exists(repo_dir, branch):
                print(f"   topic {branch} [{scope}]: MISSING")
                continue
            head = rev(repo_dir, f"refs/heads/{branch}")
            bits = [f"exists @ {(head or '')[:10]}"]
            if base_sha:
                counts = git(repo_dir, "rev-list", "--left-right", "--count",
                             f"{base}...refs/heads/{branch}", check=False)
                if counts.returncode == 0:
                    behind, ahead = (int(x) for x in counts.stdout.split())
                    bits.append(f"ahead {ahead} behind {behind}")
                if not based_on_any(repo_dir, roots, branch):
                    bits.append(f"NOT BASED on {base}")
                    problems.append(f"{name}: topic {branch} is not based on {base}")
                merged, unique = upstream_merged(repo_dir, base, branch)
                if unique:
                    bits.append(f"upstream merged: {merged} ({unique} unique)")
                else:
                    bits.append("upstream merged: yes")
            dirty_here = []
            holders = [w for w in wts if w.get("branch") == branch]
            if holders:
                states = []
                for wt in holders:
                    wt_path = Path(wt["worktree"])
                    changed = dirty_paths(wt_path) if wt_path.is_dir() else None
                    if changed is None:
                        states.append(f"{rel_to_ws(ws, wt_path)} (missing)")
                    elif changed:
                        dirty_here.append(rel_to_ws(ws, wt_path))
                        states.append(f"DIRTY {rel_to_ws(ws, wt_path)} ({len(changed)} path(s))")
                    else:
                        states.append(f"{rel_to_ws(ws, wt_path)} (clean)")
                bits.append("checked out: " + ", ".join(states))
            else:
                bits.append("checked out: not in any worktree")
            if base_sha:
                files = topic_files(repo_dir, base_sha, branch)
                file_sets[branch] = set(files)
                bits.append(f"{len(files)} changed file(s)")
            print(f"   topic {branch} [{scope}]: " + ", ".join(bits))
            if dirty_here:
                print(f"   ! DIRTY worktree for {branch}: " + ", ".join(dirty_here))
                problems.append(f"{name}: topic {branch} has a dirty worktree")

        if len(file_sets) > 1:
            printed = False
            for a, b in itertools.combinations(sorted(file_sets), 2):
                common = sorted(file_sets[a] & file_sets[b])
                if not common:
                    continue
                if not printed:
                    print("   shared files (likely conflicts):")
                    printed = True
                shown = ", ".join(common[:8])
                if len(common) > 8:
                    shown += f", ... (+{len(common) - 8})"
                print(f"     {a} vs {b}: {len(common)} file(s): {shown}")
            if not printed:
                print("   shared files: none")
    if problems:
        print(f"strict: {len(problems)} problem(s)")
        for problem in problems:
            print(f"   ! {problem}")
    return 1 if strict and problems else 0


# --------------------------------------------------------------------------
# audit


def audit_repo(ws, repo):
    """Return the audit problems for one repo; read-only."""
    repo_dir = fork_path(ws, repo)
    if not is_git_repo(repo_dir):
        return [f"not a git repository: {rel_to_ws(ws, repo_dir)}"]
    base = repo["base"]
    base_sha = rev(repo_dir, f"{base}^{{commit}}")
    if not base_sha:
        return [f"base {base} does not resolve (fetch it?)"]

    branches = [t["branch"] for t in repo["topics"]]
    problems = []
    roots = [base_sha]
    for number in repo.get("upstream_prs", []):
        sha = rev(repo_dir, upstream_pr_ref(number))
        if not sha:
            problems.append(
                f"upstream PR #{number} ref {upstream_pr_ref(number)} is missing "
                "(fetch it?)")
        else:
            roots.append(sha)
    heads = {}
    for branch in branches:
        if not branch_exists(repo_dir, branch):
            problems.append(f"topic {branch} is missing")
            continue
        heads[branch] = rev(repo_dir, f"refs/heads/{branch}")
        if not based_on_any(repo_dir, roots, branch):
            problems.append(f"topic {branch} is not based on {base}")

        proc = git(repo_dir, "cherry", base, f"refs/heads/{branch}", check=False)
        if proc.returncode == 0:
            merged = [ln.split()[1] for ln in proc.stdout.splitlines()
                      if ln.startswith("- ")]
            if merged:
                problems.append(
                    f"topic {branch}: {len(merged)} commit(s) already in {base} "
                    f"(patch-id): {summarize_commits(repo_dir, merged)}"
                )

    owners = {}
    for branch in heads:
        # Only a stacked parent is subtracted: it really contains these commits.
        # A parallel topic that cherry-picked one must stay visible as a duplicate.
        parents = [b for b in heads
                   if b != branch and based_on(repo_dir, heads[b], branch)]
        ids = own_patch_ids(repo_dir, roots, branch, parents)
        if ids is None:
            problems.append(f"topic {branch}: patch-id computation failed")
            continue
        for sha, patch_id in ids.items():
            owners.setdefault(patch_id, []).append((branch, sha))
    for patch_id, copies in owners.items():
        if len({branch for branch, _ in copies}) < 2:
            continue
        where = ", ".join(f"{branch} ({sha[:8]})" for branch, sha in copies)
        problems.append(f"duplicate patch-id {patch_id[:12]}: {where}")

    proc = git(repo_dir, "for-each-ref", "--format=%(refname:lstrip=3)",
               "refs/remotes/fork", check=False)
    if proc.returncode == 0:
        # The base branch and the fork's default branch are not topic leftovers.
        # A base is either remote/branch or a branch the fork itself carries
        # (base/linux-6.18.64), so list both readings.
        listed = set(branches)
        listed.update({base, base.split("/", 1)[-1]})
        default = git(repo_dir, "symbolic-ref", "--quiet", "--short",
                      "refs/remotes/fork/HEAD", check=False)
        if default.returncode == 0 and default.stdout.strip():
            listed.add(default.stdout.strip().removeprefix("fork/"))
        extra = sorted({ref for ref in proc.stdout.split()
                        if ref and ref != "HEAD" and ref not in listed})
        if extra:
            shown = ", ".join(extra[:8])
            if len(extra) > 8:
                shown += f", ... (+{len(extra) - 8})"
            problems.append(
                f"fork branches not in the manifest: {len(extra)}: {shown}"
            )
    return problems


def cmd_audit(ws, manifest, names):
    repos = select_repos(manifest, names)
    bad = 0
    for repo in repos:
        print(f"== {repo['name']} ({rel_to_ws(ws, fork_path(ws, repo))})")
        problems = audit_repo(ws, repo)
        if problems:
            bad += 1
            for problem in problems:
                print(f"   PROBLEM: {problem}")
        else:
            print("   OK")
    if bad:
        print(f"FAIL: {bad} repo(s) need attention")
        return 1
    print("PASS: no audit problems")
    return 0


# --------------------------------------------------------------------------
# rebuild


def unmerged_paths(ip):
    """The worktree paths with an unmerged index entry, sorted.

    `git ls-files -u -z` keeps paths verbatim (no quoting) and lists each
    stage, which the resolution store keys on.
    """
    proc = git(ip, "ls-files", "-u", "-z", check=False)
    if proc.returncode != 0:
        return []
    names = set()
    for record in proc.stdout.split("\0"):
        if not record:
            continue
        _, sep, path = record.partition("\t")
        if sep and path:
            names.add(path)
    return sorted(names)


def merge_in_progress(ip):
    return rev(ip, "MERGE_HEAD") is not None


def index_stages(ip, path):
    """The stage 1/2/3 entries for `path` as [[mode, blob, stage], ...]."""
    proc = git(ip, "ls-files", "-u", "-z", "--", path, check=False)
    if proc.returncode != 0:
        return []
    entries = {}
    for record in proc.stdout.split("\0"):
        if not record:
            continue
        meta, sep, name = record.partition("\t")
        if not sep:
            continue
        try:
            mode, blob, stage = meta.split()
        except ValueError:
            return []
        entries.setdefault(name, []).append([mode, blob, stage])
    for stages in entries.values():
        stages.sort(key=lambda entry: int(entry[2]))
    return entries.get(path, [])


def has_virtual_base(ip, stages):
    """True when stage 1 is a virtual base from a merge with several bases.

    Git builds it by merging the bases, and its conflict labels name those
    commits. In the integration branch they are merges `rebuild` recreates
    with fresh ids every run, so the blob never repeats and cannot key a
    stored resolution; stages 2 and 3 still pin the inputs.
    """
    blob = next((entry[1] for entry in stages if entry[2] == "1"), None)
    if blob is None:
        return False
    proc = subprocess.run(
        ["git", "-C", str(ip), "cat-file", "blob", blob], capture_output=True, check=False,
    )
    return b"<<<<<<<<< Temporary merge branch 1" in proc.stdout


def resolution_slug(name):
    """One path-safe segment for a repo, target, part or branch name."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip("/"))
    slug = slug.strip("-._")
    if not slug or slug in {".", ".."}:
        raise Fail(f"cannot make a resolution path from {name!r}")
    return slug


def resolution_context(repo_name, target, part):
    return {"repo": repo_name, "target": target, "part": part}


def resolution_key(stages):
    """Content address for one merge's conflict set.

    `stages` maps every conflicted path to its `[[mode, blob, stage], ...]`
    entries, with a virtual stage 1 already removed. The digest covers the
    sorted paths and each entry, so the same conflict in a generated base and
    in `integration` maps to one store entry, while a changed input maps to a
    different key instead of leaving a stale entry behind.
    """
    digest = hashlib.sha256()
    for path in sorted(stages):
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        for mode, blob, stage in stages[path]:
            digest.update(f"{mode} {blob} {stage}\n".encode())
        digest.update(b"\0")
    return digest.hexdigest()


def resolution_dir(ws, repo_name, key):
    """`integration/resolutions/<repo>/<content digest>`."""
    return ws / RESOLUTIONS_REL / resolution_slug(repo_name) / key


def safe_store_path(path):
    """Reject a store key that can escape the worktree or the store."""
    pure = PurePosixPath(path)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise Fail(f"resolution store names an unsafe path: {path!r}")
    return path


def load_resolution(ws, repo_name, key):
    """The stored resolution document at `key`, or None when there is none."""
    index_path = resolution_dir(ws, repo_name, key) / "index.json"
    if not index_path.is_file():
        return None
    doc = load_json(index_path)
    if doc.get("schema_version") != RESOLUTION_SCHEMA_VERSION:
        raise Fail(f"{index_path}: unsupported schema_version "
                   f"{doc.get('schema_version')!r}")
    paths = doc.get("paths")
    if not isinstance(paths, dict):
        raise Fail(f"{index_path}: 'paths' must be an object")
    for path, entry in paths.items():
        safe_store_path(path)
        stages = entry.get("stages") if isinstance(entry, dict) else None
        if not isinstance(stages, list):
            raise Fail(f"{index_path}: {path}: 'stages' must be a list")
    return doc


def normalized_stages(ip, stages_by_path):
    """Drop a virtual stage 1, whose blob git mints afresh on every run.

    Stages 2 and 3 still pin the inputs of such a conflict.
    """
    result = {}
    for path, entries in stages_by_path.items():
        if has_virtual_base(ip, entries):
            entries = [entry for entry in entries if entry[2] != "1"]
        result[path] = entries
    return result


def apply_resolution(ws, ip, repo_name, stages, label):
    """Replay the stored resolution keyed by `stages` into the worktree.

    Returns the store key when the whole conflict matched and the files were
    staged, None when no entry exists. Raises Fail when an entry exists but
    does not match exactly: a stale entry must never silently rewrite a file.
    """
    key = resolution_key(stages)
    doc = load_resolution(ws, repo_name, key)
    if doc is None:
        return None
    stored = doc["paths"]
    conflicts = sorted(stages)
    if sorted(stored) != conflicts:
        raise Fail(
            f"stored resolution for {label} is corrupt: it names "
            f"{', '.join(sorted(stored))} but the conflict is "
            f"{', '.join(conflicts)}"
        )
    for path in conflicts:
        if stored[path]["stages"] != stages[path]:
            raise Fail(
                f"stored resolution for {label} is stale: {path} has different "
                "merge inputs than the recorded resolution"
            )
    files_root = resolution_dir(ws, repo_name, key) / "files"
    for path in conflicts:
        entry = stored[path]
        target = files_root / path
        if entry.get("deleted"):
            git(ip, "add", "-A", "--", path)
            continue
        if not target.is_file():
            raise Fail(f"stored resolution for {label} is incomplete: "
                       f"missing {target.relative_to(ws)}")
        destination = Path(ip) / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(target.read_bytes())
        mode = entry.get("mode", "100644")
        os.chmod(destination, 0o755 if mode == "100755" else 0o644)
        git(ip, "add", "--", path)
    return key


def has_conflict_markers(data):
    """True when `data` still carries a three-way conflict marker."""
    for line in data.splitlines():
        if line.startswith(b"<<<<<<< ") or line == b"=======" or line.startswith(b">>>>>>> "):
            return True
    return False


def write_resolution(ws, ctx, key, stages, contents, modes):
    """Write the reviewed resolution for `key` into the store."""
    directory = resolution_dir(ws, ctx["repo"], key)
    files = directory / "files"
    if files.exists():
        shutil.rmtree(files)
    doc = {
        "schema_version": RESOLUTION_SCHEMA_VERSION,
        "repo": ctx["repo"],
        "target": ctx["target"],
        "part": ctx["part"],
        "paths": {},
    }
    for path in sorted(stages):
        entry = {"stages": stages[path]}
        if contents[path] is None:
            entry["deleted"] = True
        else:
            entry["mode"] = modes[path]
            target = files / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents[path])
        doc["paths"][path] = entry
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "index.json").write_text(
        json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return directory


def cmd_capture_resolution(ws, manifest, repo_name, worktree, target, part):
    """Record a resolved merge from a worktree and commit it.

    Only the paths that are still unmerged are recorded. The merge inputs are
    taken from the index stages, so a later rebuild can tell whether the same
    conflict is being replayed.
    """
    repo = next((r for r in manifest["repos"] if r["name"] == repo_name), None)
    if repo is None:
        raise Fail(f"unknown repo {repo_name!r}")
    ip = Path(worktree).expanduser().resolve() if worktree else (integration_path(ws, repo)).resolve()
    if not is_git_repo(ip):
        raise Fail(f"not a git worktree: {rel_to_ws(ws, ip)}")
    if not merge_in_progress(ip):
        raise Fail(f"no merge in progress in {rel_to_ws(ws, ip)} (MERGE_HEAD is missing)")
    conflicts = unmerged_paths(ip)
    if not conflicts:
        raise Fail(f"the merge in {rel_to_ws(ws, ip)} has no unmerged paths; "
                   "nothing to record")

    proc = git(ip, "status", "--porcelain", "-z", "--untracked-files=no", check=False)
    outside = []
    # In -z output a rename or copy entry is "XY new\0old\0": the old path
    # carries no status of its own, so it must not be read as a changed file.
    # It may be shorter than a status record's own prefix, so keep every record
    # and pair the old path away instead of filtering by length.
    records = proc.stdout.split("\0")
    if records and not records[-1]:
        records.pop()
    index = 0
    while index < len(records):
        code, path = records[index][:2], records[index][3:]
        if code[0] in "RC":
            index += 1
        index += 1
        if path in conflicts:
            continue
        if code[1] != " ":
            outside.append(path)
    if outside:
        raise Fail(
            "worktree changes outside the unmerged set: " + ", ".join(outside[:10])
            + (" ..." if len(outside) > 10 else "")
        )

    stages, contents = {}, {}
    for path in conflicts:
        entries = index_stages(ip, path)
        if not entries:
            raise Fail(f"{path} is not unmerged in {rel_to_ws(ws, ip)}")
        destination = ip / path
        if destination.is_symlink():
            raise Fail(f"{path}: symlink resolutions are not supported")
        if destination.exists():
            data = destination.read_bytes()
            if has_conflict_markers(data):
                raise Fail(f"{path} still contains conflict markers")
            contents[path] = data
        else:
            contents[path] = None
        stages[path] = entries

    for path in conflicts:
        git(ip, "add", "-A", "--", path)
    modes = {}
    for path in conflicts:
        listed = git_out(ip, "ls-files", "-s", "--", path)
        if not listed:
            modes[path] = None
            continue
        mode = listed.split()[0]
        if mode not in {"100644", "100755"}:
            raise Fail(f"{path}: unsupported resolved mode {mode}")
        modes[path] = mode

    ctx = resolution_context(repo_name, target, part)
    stages = normalized_stages(ip, stages)
    key = resolution_key(stages)
    directory = write_resolution(ws, ctx, key, stages, contents, modes)
    commit = git(ip, "commit", "--no-edit", check=False)
    if commit.returncode != 0:
        raise Fail(
            f"recorded {directory.relative_to(ws)} but git commit --no-edit "
            f"failed: {commit.stderr.strip()}"
        )
    print(f"recorded {len(conflicts)} path(s) for {target}/{part} in "
          f"{directory.relative_to(ws)}")
    print(f"committed the merge in {rel_to_ws(ws, ip)}")


def capture_hint(repo_name, ctx, worktree):
    target = ctx["target"]
    return (
        "   resolve it, stage the paths, then record the resolution:\n"
        f"         python3 tools/integrate.py capture-resolution --repo {repo_name} "
        f"--worktree {worktree} --target {target} --part {ctx['part']}\n"
        "         commit integration/resolutions/ afterwards so a fresh clone uses it."
    )


def merge_into_integration(ws, repo_name, ip, ref, subject, label, hint_path, ctx):
    """Merge `ref` into the integration worktree, or fail with the conflict.

    A conflict is replayed from the committed resolution store and committed.
    A missing or stale store entry leaves the merge in progress and names the
    capture command; nothing is ever committed from an unreviewed resolution.
    """
    proc = git(
        ip, "merge", "--no-ff", "--no-edit", "-m", subject, ref, check=False,
    )
    if proc.returncode == 0:
        return
    conflicts = unmerged_paths(ip)
    if merge_in_progress(ip) and not conflicts:
        commit = git(ip, "commit", "--no-edit", check=False)
        if commit.returncode != 0:
            raise Fail(
                f"{label} left no unmerged paths but commit failed: "
                f"{commit.stderr.strip()}"
            )
        print(f"   merged {label} (merge driver or hook staged the result)")
        return
    print(f"   CONFLICT merging {label} in {hint_path}", file=sys.stderr)
    if conflicts:
        print("   conflicting files:", file=sys.stderr)
        for path in conflicts:
            print(f"     {path}", file=sys.stderr)
    else:
        print(f"   merge failed without unmerged paths: {proc.stderr.strip()}",
              file=sys.stderr)
    if not conflicts or not merge_in_progress(ip):
        raise Fail(f"merge conflict while merging {label} (left in progress)")

    stages = normalized_stages(
        ip, {path: index_stages(ip, path) for path in conflicts}
    )
    try:
        key = apply_resolution(ws, ip, repo_name, stages, label)
    except Fail as exc:
        print(f"   {exc}", file=sys.stderr)
        print(capture_hint(repo_name, ctx, hint_path), file=sys.stderr)
        raise Fail(f"{exc} (left in progress)") from exc
    if key is None:
        print(
            f"   no stored resolution for {label} under "
            f"{resolution_dir(ws, repo_name, resolution_key(stages)).relative_to(ws)}",
            file=sys.stderr,
        )
        print(capture_hint(repo_name, ctx, hint_path), file=sys.stderr)
        raise Fail(f"merge conflict while merging {label} (left in progress)")

    commit = git(ip, "commit", "--no-edit", check=False)
    if commit.returncode != 0:
        raise Fail(
            f"{label} was resolved from the store but commit failed: "
            f"{commit.stderr.strip()}"
        )
    print(f"   merged {label} (conflict resolved from the store)")
    return key


def generate_bases(ws, repo_dir, repo, do_fetch, previous=None):
    """Materialize fork-held base branches declared in the manifest.

    A base is a merge of fix branches and upstream PR heads that a Lidar topic
    stacks on. It is a local build artifact, never pushed: anyone running
    `rebuild` regenerates it from this declaration. Returns the map of base
    branch name to head sha and, per base, the resolution keys generation
    replayed. A base that is already current replays nothing, so it carries
    its previous record forward instead of looking unused.
    """
    result = {}
    records = {}
    previous_records = (previous or {}).get("base_resolutions", {})
    for name, spec in repo.get("bases", {}).items():
        parts = []
        for number in spec.get("upstream_prs", []):
            ref = upstream_pr_ref(number)
            if not rev(repo_dir, ref):
                raise Fail(f"base {name}: upstream PR #{number} ref {ref} missing; fetch first")
            parts.append((f"upstream PR #{number}", f"upstream-pr/{number}", ref))
        for branch in spec.get("branches", []):
            if not branch_exists(repo_dir, branch):
                raise Fail(f"base {name}: branch {branch} missing")
            parts.append((branch, branch, f"refs/heads/{branch}"))
        start = repo["base"]
        start_sha = rev(repo_dir, f"{start}^{{commit}}")
        if not start_sha:
            raise Fail(f"base {name}: start ref {start} does not resolve")
        for label, _, ref in parts:
            require_merge_base(repo_dir, repo, start_sha, ref,
                               f"base {name}: {label}")
        old = rev(repo_dir, f"refs/heads/{name}")
        if old and base_is_current(repo_dir, old, start_sha, [ref for _, _, ref in parts]):
            # Regenerating would mint new merge commits and strand the topics
            # (and any signed rewrite of the base) that stack on this one.
            result[name] = old
            records[name] = list(previous_records.get(name, []))
            print(f"   base {name} @ {old[:10]} is current")
            continue
        tmp = repo_dir.parent / (repo_dir.name + "-basegen")
        if tmp.exists():
            if merge_in_progress(tmp):
                raise Fail(
                    f"base {name}: {rel_to_ws(ws, tmp)} holds an unresolved "
                    "conflict; resolve it and capture the resolution, or remove "
                    "that worktree, then rerun"
                )
            git(repo_dir, "worktree", "remove", "--force", str(tmp), check=False)
        proc = git(repo_dir, "worktree", "add", "--detach", str(tmp), start_sha, check=False)
        if proc.returncode != 0:
            raise Fail(f"base {name}: cannot create temp worktree: {proc.stderr.strip()}")
        keep = False
        base_used = set()
        try:
            # Stay detached: the branch ref is updated from the main repo, so it
            # must not be checked out in the temporary worktree.
            for label, part, ref in parts:
                ctx = resolution_context(repo["name"], name, part)
                key = merge_into_integration(
                    ws, repo["name"], tmp, ref, f"Merge {label} into {name}",
                    label, str(tmp), ctx,
                )
                if key:
                    base_used.add(key)
            head = rev(tmp, "HEAD")
            if old:
                git(repo_dir, "update-ref", f"refs/heads/{name}", head, old)
            else:
                git(repo_dir, "update-ref", f"refs/heads/{name}", head)
            result[name] = head
            records[name] = sorted(base_used)
            print(f"   generated base {name} @ {head[:10]}")
        except Fail:
            # The merge is left in progress in the temp worktree. Removing it
            # would throw away the only place the operator can resolve and
            # capture the conflict.
            keep = True
            print(
                f"   base {name}: left the temporary worktree at "
                f"{rel_to_ws(ws, tmp)}",
                file=sys.stderr,
            )
            raise
        finally:
            if not keep:
                git(repo_dir, "worktree", "remove", "--force", str(tmp), check=False)
    return result, records


def base_is_current(repo_dir, head, start_sha, refs):
    """True when `head` holds every input and nothing but merges on top of them."""
    for ancestor in [start_sha, *refs]:
        if git(repo_dir, "merge-base", "--is-ancestor", ancestor, head, check=False).returncode != 0:
            return False
    extra = git_out(repo_dir, "rev-list", "--no-merges", head, f"^{start_sha}",
                    *(f"^{ref}" for ref in refs))
    return not extra.strip()


def rebuild_repo(ws, repo, do_fetch, previous=None):
    repo_dir = fork_path(ws, repo)
    base = repo["base"]
    remote = base_remote(repo_dir, base)

    if not is_git_repo(repo_dir):
        raise Fail(f"not a git repository: {rel_to_ws(ws, repo_dir)}")

    # A conflict must never be committed from rerere's local cache: the only
    # resolutions a rebuild replays are the reviewed ones in
    # integration/resolutions/.
    git(repo_dir, "config", "rerere.enabled", "false")
    git(repo_dir, "config", "rerere.autoupdate", "false")
    # A rewrite undoes through the reflog, so its entries must never expire.
    git(repo_dir, "config", "gc.reflogExpire", "never")
    git(repo_dir, "config", "gc.reflogExpireUnreachable", "never")

    if remote:
        if do_fetch:
            print(f"   fetch {remote}")
            refspecs = []
            branch = base_branch(base)
            if branch:
                refspecs.append(branch_refspec(remote, branch))
            # A generated base merges the PR heads declared under `bases`, so
            # they are fetched here too; otherwise generate_bases fails on a
            # fresh clone with "ref ... is missing; fetch first".
            numbers = dict.fromkeys([
                *repo.get("upstream_prs", []),
                *(number for spec in repo.get("bases", {}).values()
                  for number in spec.get("upstream_prs", [])),
            ])
            refspecs += [pr_refspec(n) for n in numbers]
            fetch_shallow(repo_dir, repo, remote, refspecs)
    elif rev(repo_dir, f"{base}^{{commit}}"):
        print(f"   base {base} is a tag/local ref: skipping fetch")
    elif do_fetch:
        remotes = git_out(repo_dir, "remote").split()
        default = "origin" if "origin" in remotes else (remotes[0] if remotes else None)
        if not default:
            raise Fail(f"base {base} does not resolve and the repo has no remote to fetch tags from")
        print(f"   base {base} is a tag/local ref: fetching that tag from {default}")
        tag = base[len("refs/tags/"):] if base.startswith("refs/tags/") else base
        fetch_shallow(repo_dir, repo, default,
                      [f"+refs/tags/{tag}:refs/tags/{tag}"])

    _, base_records = generate_bases(ws, repo_dir, repo, do_fetch, previous)
    base_sha = rev(repo_dir, f"{base}^{{commit}}")
    if not base_sha:
        raise Fail(f"base {base} does not resolve (fetch {remote}?)")

    pr_heads = []
    for number in repo.get("upstream_prs", []):
        ref = upstream_pr_ref(number)
        sha = rev(repo_dir, ref)
        if not sha:
            raise Fail(
                f"upstream PR #{number} ref {ref} is missing; rerun "
                f"without --no-fetch or run `tools/workspace.py init`"
            )
        pr_heads.append((number, sha))

    branches = [t["branch"] for t in repo["topics"]]
    missing = [b for b in branches if not branch_exists(repo_dir, b)]
    if missing:
        raise Fail(f"missing topic branch(es): {', '.join(missing)}")

    # A shallow cut can hide the real merge base and make `git merge` replay
    # changes the topic already has. Check before touching any worktree.
    for number, sha in pr_heads:
        require_merge_base(repo_dir, repo, base_sha, sha,
                           f"{repo['name']}: upstream PR #{number}")
    for branch in branches:
        require_merge_base(repo_dir, repo, base_sha, f"refs/heads/{branch}",
                           f"{repo['name']}: {branch}")

    ip = integration_path(ws, repo)
    registered = any(Path(w["worktree"]).resolve() == ip.resolve() for w in worktrees(repo_dir))
    if registered:
        changed = dirty_paths(ip)
        if changed is None:
            raise Fail(f"integration worktree unreadable: {rel_to_ws(ws, ip)}")
        # A product build leaves untracked files behind (its build lock, for
        # one), and rebuild replaces the branch anyway, so drop those
        # instead of failing. Tracked changes stay an error: they mean a
        # merge is unresolved or someone edited the generated tree.
        tracked = [ln for ln in changed if not ln.startswith("??")]
        if tracked:
            raise Fail(
                f"integration worktree is dirty ({rel_to_ws(ws, ip)}): "
                + ", ".join(tracked[:10])
                + (" ..." if len(tracked) > 10 else "")
            )
        if changed:
            print(f"   removing {len(changed)} untracked path(s) left by a build")
            proc = git(ip, "clean", "-fd", check=False)
            if proc.returncode != 0:
                raise Fail(f"git clean -fd: {proc.stderr.strip() or 'failed'}")
        proc = git(ip, "checkout", "-B", "integration", base, check=False)
        if proc.returncode != 0:
            raise Fail(f"git checkout -B integration: {proc.stderr.strip()}")
    else:
        if ip.exists():
            raise Fail(
                f"{rel_to_ws(ws, ip)} exists but is not a worktree of "
                f"{rel_to_ws(ws, repo_dir)}"
            )
        ip.parent.mkdir(parents=True, exist_ok=True)
        proc = git(repo_dir, "worktree", "add", "-B", "integration", str(ip), base, check=False)
        if proc.returncode != 0:
            raise Fail(f"git worktree add: {proc.stderr.strip()}")

    print(f"   integration @ {base_sha[:10]} ({base})")
    used = set()
    for number, sha in pr_heads:
        part = f"upstream-pr/{number}"
        key = merge_into_integration(
            ws, repo["name"], ip, upstream_pr_ref(number),
            f"Merge upstream PR #{number} into integration",
            f"upstream PR #{number}", rel_to_ws(ws, ip),
            resolution_context(repo["name"], INTEGRATION_BRANCH, part),
        )
        if key:
            used.add(key)
        print(f"   merged upstream PR #{number} @ {sha[:10]}")
    for topic in repo["topics"]:
        branch = topic["branch"]
        key = merge_into_integration(
            ws, repo["name"], ip, f"refs/heads/{branch}",
            f"Merge {branch} into integration", branch, rel_to_ws(ws, ip),
            resolution_context(repo["name"], INTEGRATION_BRANCH, branch),
        )
        if key:
            used.add(key)
        print(f"   merged {branch}")

    head = rev(ip, "HEAD")
    return {
        "integration_path": rel_to_ws(ws, ip),
        "base_ref": base,
        "base_sha": base_sha,
        "upstream_prs": [{"number": number, "sha": sha} for number, sha in pr_heads],
        "topics": [{"branch": b, "sha": rev(repo_dir, f"refs/heads/{b}")} for b in branches],
        "head": head,
        "resolutions": sorted(used),
        "base_resolutions": base_records,
    }


def write_lock(ws, manifest, rebuilt, manifest_path):
    lock_path = ws / LOCK_REL
    old = {}
    if lock_path.exists():
        try:
            old = read_lock(ws).get("repos", {})
        except Fail:
            print(f"warning: ignoring unreadable lock {LOCK_REL}", file=sys.stderr)
            old = {}

    by_name = {r["name"]: r for r in manifest["repos"]}
    entries = {}
    for name, entry in rebuilt.items():
        if entry is not None:
            entries[name] = entry
        elif name in old:
            # A failed rebuild leaves a possibly half-merged worktree, but the
            # last valid lock entry still describes the last good build.
            entries[name] = old[name]

    for name, repo in by_name.items():
        if name in rebuilt:
            continue
        prev = old.get(name)
        if not prev:
            continue
        ip = integration_path(ws, repo)
        head = rev(ip, "HEAD") if ip.is_dir() else None
        if head and head == prev.get("head"):
            entries[name] = prev

    # A resolution change in one repo must not invalidate every other repo's
    # lock, so the digest is per repo and covers only the entries it replayed.
    for name, entry in entries.items():
        if name in rebuilt and rebuilt[name] is not None:
            entry["resolutions_sha256"] = resolutions_digest(
                ws, name, entry_resolution_keys(entry))

    ordered = {name: entries[name] for name in by_name if name in entries}
    doc = {
        "schema_version": LOCK_SCHEMA_VERSION,
        "generated": datetime.datetime.now(datetime.UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "manifest_sha256": sha256_file(manifest_path),
        "repos": ordered,
    }
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {LOCK_REL} ({len(ordered)} repo(s))")
    return lock_path


def build_in_progress(ws):
    """The pid of a running lab build, or None.

    rebuild rewrites the integration worktrees, so running it while a build
    compiles from them replaces files under the compiler and produces
    failures that vanish on a rerun. The lock is an fcntl.flock held for the
    build's lifetime, so probing it never leaves a stale lock behind.
    """
    lock_path = ws / "work/builds/.build.lock"
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                pid = int(os.read(fd, 64).decode().strip())
            except (OSError, ValueError):
                return -1
            return pid
        # Nobody held it: release and report idle.
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


def resolutions_digest(ws, repo_name, keys):
    """A digest over one repo's replayed entries, keyed by content digest."""
    root = ws / RESOLUTIONS_REL
    repo_root = root / resolution_slug(repo_name)
    digest = hashlib.sha256()
    for key in sorted(keys):
        digest.update(f"{resolution_slug(repo_name)}/{key}\n".encode())
        entry = repo_root / key
        if not entry.is_dir():
            digest.update(b"missing\n")
            continue
        for path in sorted(path for path in entry.rglob("*") if path.is_file()):
            digest.update(path.relative_to(entry).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def resolution_entries(ws):
    """Yield (repo slug, key, directory) for every stored resolution entry."""
    root = ws / RESOLUTIONS_REL
    if not root.is_dir():
        return
    for repo_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        for entry in sorted(path for path in repo_dir.iterdir() if path.is_dir()):
            if (entry / "index.json").is_file():
                yield repo_dir.name, entry.name, entry


def resolution_entry_label(directory):
    """The recorded target/part for an entry, for human-readable reports."""
    try:
        doc = json.loads((directory / "index.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "?"
    return f"{doc.get('target', '?')}/{doc.get('part', '?')}"


def entry_resolution_keys(entry):
    """Every resolution key a repo lock entry says its build replayed."""
    keys = set(entry.get("resolutions", []))
    for recorded in entry.get("base_resolutions", {}).values():
        keys.update(recorded)
    return keys


def used_resolutions(lock, manifest):
    """The (repo slug, key) pairs the lock records as replayed."""
    used = set()
    for repo in manifest["repos"]:
        entry = lock.get("repos", {}).get(repo["name"])
        if not isinstance(entry, dict):
            continue
        used.update((resolution_slug(repo["name"]), key)
                    for key in entry_resolution_keys(entry))
    return used


def unused_resolutions(ws, used):
    """Stored entries the lock does not record as replayed by the manifest."""
    return [(repo, key, directory) for repo, key, directory
            in resolution_entries(ws) if (repo, key) not in used]


def report_unused_resolutions(ws, lock, manifest, stream=sys.stderr):
    """Warn about entries no current merge replays, so they cannot pile up."""
    orphans = unused_resolutions(ws, used_resolutions(lock, manifest))
    for repo, key, directory in orphans:
        print(f"warning: unused resolution {repo}/{key} "
              f"({resolution_entry_label(directory)}); run prune-resolutions",
              file=stream)
    return len(orphans)


def resolutions_dirty(ws):
    """The resolution store has changes not committed in the port repo."""
    if not is_git_repo(ws):
        return False
    proc = git(ws, "status", "--porcelain", "--", RESOLUTIONS_REL, check=False)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def manifest_dirty(ws):
    """integration.json has changes not committed in the port repo."""
    if not is_git_repo(ws):
        return False
    proc = git(ws, "status", "--porcelain", "--", "integration.json", check=False)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def cmd_rebuild(ws, manifest, names, do_fetch, only_in_ota=False,
                allow_during_build=False, allow_dirty_manifest=False):
    pid = None if allow_during_build else build_in_progress(ws)
    if pid:
        raise Fail(
            f"a lab build is running (pid {pid}); rebuild would change its "
            "worktrees mid-build, so wait for it to finish or stop it"
        )
    if not allow_dirty_manifest:
        dirty = []
        if manifest_dirty(ws):
            dirty.append("integration.json")
        if resolutions_dirty(ws):
            dirty.append(RESOLUTIONS_REL)
        if dirty:
            raise Fail(
                f"{' and '.join(dirty)} has uncommitted changes; commit it first "
                "so the lock pins committed inputs, or pass --allow-dirty-manifest"
            )
    repos = select_repos(manifest, names)
    if only_in_ota:
        for repo in repos:
            if repo.get("in_ota") is not True:
                print(f"note: skipping {repo['name']} (not in_ota)", file=sys.stderr)
        repos = [r for r in repos if r.get("in_ota") is True]
        if not repos:
            print("note: no repo selected has in_ota: true", file=sys.stderr)
    rebuilt = {}
    failures = 0
    old_repos = {}
    lock_path = ws / LOCK_REL
    if lock_path.exists():
        try:
            old_repos = read_lock(ws).get("repos", {})
        except Fail:
            old_repos = {}
    for repo in repos:
        print(f"== {repo['name']}")
        try:
            rebuilt[repo["name"]] = rebuild_repo(
                ws, repo, do_fetch, old_repos.get(repo["name"]))
            print(f"   ok: {repo['name']} @ {rebuilt[repo['name']]['head'][:10]}")
        except Fail as exc:
            failures += 1
            rebuilt[repo["name"]] = None
            print(f"   FAIL {repo['name']}: {exc}", file=sys.stderr)
    write_lock(ws, manifest, rebuilt, ws / "integration.json")
    if (ws / LOCK_REL).is_file():
        report_unused_resolutions(ws, read_lock(ws), manifest)
    return 1 if failures else 0


def cmd_prune_resolutions(ws, manifest, apply=False):
    """Remove store entries no current manifest merge replays.

    The lock records, per repo, the content keys `rebuild` replayed. An entry
    outside that union is an orphan: its branch or generated base is gone, or
    the conflict inputs changed. Dry-run by default.
    """
    manifest_path = ws / "integration.json"
    lock = read_lock(ws)
    if lock.get("manifest_sha256") != sha256_file(manifest_path):
        raise Fail("the lock is stale for integration.json; run rebuild first")
    for repo in manifest["repos"]:
        entry = lock.get("repos", {}).get(repo["name"])
        if not isinstance(entry, dict) or "resolutions" not in entry:
            raise Fail(
                f"the lock has no replayed-resolution record for {repo['name']}; "
                "run rebuild first"
            )
    orphans = unused_resolutions(ws, used_resolutions(lock, manifest))
    if not orphans:
        print("no unused resolution entries")
        return 0
    for repo, key, directory in orphans:
        verb = "removed" if apply else "would remove"
        print(f"{verb} {repo}/{key} ({resolution_entry_label(directory)})")
        if apply:
            shutil.rmtree(directory)
    if apply:
        root = ws / RESOLUTIONS_REL
        for repo_dir in sorted(path for path in root.iterdir() if path.is_dir()):
            for directory in sorted((path for path in repo_dir.rglob("*")
                                     if path.is_dir()),
                                    key=lambda path: len(path.parts), reverse=True):
                if not any(directory.iterdir()):
                    directory.rmdir()
            if not any(repo_dir.iterdir()):
                repo_dir.rmdir()
        print(f"removed {len(orphans)} unused resolution entry(ies)")
    else:
        print(f"{len(orphans)} unused resolution entry(ies); rerun with --apply to delete")
    return 0


# --------------------------------------------------------------------------
# check-lock


def cmd_check_lock(ws):
    manifest_path = ws / "integration.json"
    try:
        lock = read_lock(ws)
    except Fail as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    try:
        manifest = load_manifest(ws)
    except Fail as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2

    ok = True
    want = sha256_file(manifest_path)
    if lock.get("manifest_sha256") != want:
        print(f"FAIL manifest_sha256: lock {lock.get('manifest_sha256')} != manifest {want}")
        ok = False
    else:
        print(f"PASS manifest_sha256 {want}")

    by_name = {repo["name"]: repo for repo in manifest["repos"]}
    for name, entry in lock.get("repos", {}).items():
        repo = by_name.get(name)
        repo_dir = fork_path(ws, repo) if repo else None
        ip = integration_path(ws, repo) if repo else None
        problems = []
        if repo_dir is not None:
            recorded = sorted(entry_resolution_keys(entry))
            want_store = resolutions_digest(ws, name, recorded)
            if entry.get("resolutions_sha256") != want_store:
                problems.append(
                    f"resolutions_sha256: lock "
                    f"{entry.get('resolutions_sha256')} != store {want_store}"
                )
            missing = [key for key in recorded
                       if not (ws / RESOLUTIONS_REL / resolution_slug(name) / key).is_dir()]
            if missing:
                problems.append("resolution entry missing: " + ", ".join(missing))
        if ip is None or not ip.is_dir() or not is_git_repo(ip):
            problems.append("worktree missing")
        else:
            head = rev(ip, "HEAD")
            if head != entry.get("head"):
                problems.append(f"HEAD {(head or '?')[:10]} != lock {(entry.get('head') or '?')[:10]}")
            changed = dirty_paths(ip)
            if changed:
                problems.append(f"dirty ({len(changed)} path(s))")
        if repo_dir is None:
            problems.append("repo is not in the manifest")
        else:
            wanted_prs = [{"number": n, "sha": rev(repo_dir, upstream_pr_ref(n))}
                          for n in repo.get("upstream_prs", [])]
            locked_prs = entry.get("upstream_prs", [])
            if [p["number"] for p in wanted_prs] != [p.get("number") for p in locked_prs]:
                problems.append("upstream PR list differs from the manifest")
            else:
                for wanted, locked in zip(wanted_prs, locked_prs, strict=True):
                    if wanted["sha"] != locked.get("sha"):
                        problems.append(
                            f"upstream PR #{wanted['number']} moved to "
                            f"{(wanted['sha'] or 'missing')[:10]} "
                            f"(lock {str(locked.get('sha'))[:10]})"
                        )
            wanted_topics = {t["branch"]: rev(repo_dir, f"refs/heads/{t['branch']}")
                             for t in repo["topics"]}
            locked_topics = {t.get("branch"): t.get("sha") for t in entry.get("topics", [])}
            for branch, sha in wanted_topics.items():
                if branch not in locked_topics:
                    problems.append(f"topic {branch} is not in the lock")
                elif sha != locked_topics[branch]:
                    problems.append(
                        f"topic {branch} moved to {(sha or 'missing')[:10]} "
                        f"(lock {str(locked_topics[branch])[:10]})"
                    )
        if problems:
            ok = False
            print(f"FAIL {name}: " + "; ".join(problems))
        else:
            print(f"PASS {name} @ {entry['head'][:10]} clean")

    manifest_names = {r["name"] for r in manifest["repos"]}
    for missing in sorted(manifest_names - set(lock.get("repos", {}))):
        print(f"note: {missing} has no lock entry (not rebuilt yet)", file=sys.stderr)
    for gone in sorted(set(lock.get("repos", {})) - manifest_names):
        print(f"note: lock entry {gone} is not in the manifest", file=sys.stderr)
    report_unused_resolutions(ws, lock, manifest)
    return 0 if ok else 1


# --------------------------------------------------------------------------


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--workspace", default=argparse.SUPPRESS,
        help="workspace root (default: parent of tools/, or $LIBREECHO_WORKSPACE)",
    )
    parser = argparse.ArgumentParser(
        description="Rebuild integration branches from topic branches (integration.json).",
    )
    parser.add_argument("--workspace", default=None, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", parents=[common], help="show branch and merge state")
    p_status.add_argument("repos", nargs="*", help="repo names (default: all)")
    p_status.add_argument(
        "--strict", action="store_true",
        help="exit 1 when a worktree is dirty or a topic is not based on the base",
    )

    p_audit = sub.add_parser(
        "audit", parents=[common],
        help="report merged topics, duplicate patch-ids and unlisted fork branches",
    )
    p_audit.add_argument("repos", nargs="*", help="repo names (default: all)")

    p_rebuild = sub.add_parser("rebuild", parents=[common], help="recreate integration branches")
    p_rebuild.add_argument("repos", nargs="*", help="repo names (default: all)")
    p_rebuild.add_argument("--no-fetch", action="store_true", help="skip fetching the base remote")
    p_rebuild.add_argument(
        "--only-in-ota", action="store_true",
        help="only rebuild repos marked in_ota: true in the manifest",
    )
    p_rebuild.add_argument(
        "--allow-during-build", action="store_true",
        help="permit a rebuild while a lab build holds the lock (lab-build's own call)",
    )
    p_rebuild.add_argument(
        "--allow-dirty-manifest", action="store_true",
        help="rebuild even when integration.json has uncommitted changes",
    )

    p_capture = sub.add_parser(
        "capture-resolution", parents=[common],
        help="record a conflict resolution from a worktree with a merge in progress",
    )
    p_capture.add_argument("--repo", required=True, help="manifest repo name")
    p_capture.add_argument(
        "--worktree", default=None,
        help="worktree holding the merge (default: the repo's integration worktree)",
    )
    p_capture.add_argument(
        "--target", default=INTEGRATION_BRANCH,
        help="integration, or the generated base branch name the merge belongs to",
    )
    p_capture.add_argument(
        "--part", required=True,
        help="the merged topic branch or upstream-pr/<number>",
    )

    sub.add_parser("check-lock", parents=[common], help="verify the lock against the worktrees")

    p_prune = sub.add_parser(
        "prune-resolutions", parents=[common],
        help="remove resolution entries no current manifest merge replays",
    )
    p_prune.add_argument(
        "--apply", action="store_true",
        help="delete the entries (default: list them and exit 0)",
    )

    args = parser.parse_args(argv)
    ws = workspace_from(args)
    try:
        manifest = load_manifest(ws) if args.cmd != "check-lock" else None
        if args.cmd == "status":
            return cmd_status(ws, manifest, args.repos, args.strict)
        if args.cmd == "audit":
            return cmd_audit(ws, manifest, args.repos)
        if args.cmd == "rebuild":
            return cmd_rebuild(ws, manifest, args.repos, not args.no_fetch, args.only_in_ota,
                               args.allow_during_build, args.allow_dirty_manifest)
        if args.cmd == "capture-resolution":
            return cmd_capture_resolution(ws, manifest, args.repo, args.worktree,
                                          args.target, args.part)
        if args.cmd == "check-lock":
            return cmd_check_lock(ws)
        if args.cmd == "prune-resolutions":
            return cmd_prune_resolutions(ws, manifest, args.apply)
    except Fail as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())

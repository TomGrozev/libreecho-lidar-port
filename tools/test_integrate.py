#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for tools/integrate.py. Run with python3 tools/check.py."""

from __future__ import annotations

import fcntl
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest import mock

import integrate
import repo


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ['git', '-C', str(repo), *args], check=True, capture_output=True, text=True
    )


def git_out(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.strip()


def commit(repo: Path, name: str, body: str, message: str) -> str:
    (repo / name).write_text(body, encoding='utf-8')
    git(repo, 'add', name)
    git(repo, 'commit', '-q', '-m', message)
    return git_out(repo, 'rev-parse', 'HEAD')


def commit_at(repo: Path, name: str, body: str, message: str, date: str) -> str:
    (repo / name).write_text(body, encoding='utf-8')
    git(repo, 'add', name)
    subprocess.run(
        ['git', '-C', str(repo), 'commit', '-q', '-m', message],
        check=True, capture_output=True, text=True,
        env=dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date),
    )
    return git_out(repo, 'rev-parse', 'HEAD')


class AuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.integrate = integrate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        self.repo = self.ws / 'work/forks/alpha'
        self.repo.mkdir(parents=True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.name', 'Test')
        git(self.repo, 'config', 'user.email', 'test@example.invalid')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        self.base = commit(self.repo, 'README', 'base\n', 'base')

    def entry(self, *branches: str, prs: list[int] | None = None) -> dict:
        return {
            'name': 'alpha',
            'role': 'libreecho',
            'base': 'main',
            'upstream_prs': prs or [],
            'topics': [{'branch': branch} for branch in branches],
        }

    def problems(self, *branches: str, prs: list[int] | None = None) -> list[str]:
        return self.integrate.audit_repo(self.ws, self.entry(*branches, prs=prs))

    def pr(self, number: int) -> str:
        git(self.repo, 'switch', '-q', '-c', f'upstream-pr/{number}', 'main')
        return commit(self.repo, f'pr-{number}.txt', 'pr\n', f'PR {number}')

    def test_topic_based_on_an_upstream_pr_head_is_accepted(self) -> None:
        self.pr(396)
        git(self.repo, 'switch', '-q', '-c', 'feat/micro-wake-word',
            'upstream-pr/396')
        commit(self.repo, 'wake.txt', 'wake\n', 'wake change')
        problems = self.problems('feat/micro-wake-word', prs=[396])
        self.assertFalse(any('not based on' in p for p in problems), problems)

    def test_commits_from_a_shared_pr_head_are_not_duplicates(self) -> None:
        self.pr(396)
        git(self.repo, 'switch', '-q', '-c', 'feat/micro-wake-word',
            'upstream-pr/396')
        commit(self.repo, 'wake.txt', 'wake\n', 'wake change')
        git(self.repo, 'switch', '-q', '-c', 'feat/build-container',
            'upstream-pr/396')
        commit(self.repo, 'container.txt', 'container\n', 'container change')
        problems = self.problems('feat/micro-wake-word', 'feat/build-container',
                                 prs=[396])
        self.assertFalse(any('duplicate patch-id' in p for p in problems), problems)
        self.assertFalse(any('not based on' in p for p in problems), problems)

    def test_missing_upstream_pr_ref_is_reported(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a')
        commit(self.repo, 'a.txt', 'change\n', 'topic change')
        problems = self.problems('feature/a', prs=[396])
        self.assertTrue(any('upstream PR #396 ref' in p for p in problems), problems)

    def test_commit_cherry_picked_into_base_is_reported(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a')
        commit(self.repo, 'a.txt', 'change\n', 'topic change')
        git(self.repo, 'switch', '-q', 'main')
        commit(self.repo, 'b.txt', 'advance\n', 'advance base')
        git(self.repo, 'cherry-pick', '--no-commit', 'feature/a')
        git(self.repo, 'commit', '-q', '-m', 'cherry-picked topic change')
        problems = self.problems('feature/a')
        self.assertTrue(any('already in main' in p for p in problems), problems)

    def test_same_patch_on_two_topics_is_reported(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a')
        commit(self.repo, 'a.txt', 'change\n', 'topic change')
        git(self.repo, 'switch', '-q', '-c', 'feature/b', 'main')
        git(self.repo, 'cherry-pick', '--no-commit', 'feature/a')
        git(self.repo, 'commit', '-q', '-m', 'same change, other branch')
        problems = self.problems('feature/a', 'feature/b')
        self.assertTrue(any('duplicate patch-id' in p for p in problems), problems)

    def test_stacked_topic_is_not_a_duplicate(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/parent')
        commit(self.repo, 'parent.txt', 'one\n', 'parent change')
        git(self.repo, 'switch', '-q', '-c', 'feature/child')
        commit(self.repo, 'child.txt', 'two\n', 'child change')
        self.assertEqual(self.problems('feature/parent', 'feature/child'), [])

    def test_topic_cut_before_the_base_moved_is_reported(self) -> None:
        git(self.repo, 'branch', 'feature/old', self.base)
        git(self.repo, 'switch', '-q', 'feature/old')
        commit(self.repo, 'old.txt', 'old\n', 'old change')
        git(self.repo, 'switch', '-q', 'main')
        commit(self.repo, 'new.txt', 'new\n', 'advance base')
        problems = self.problems('feature/old')
        self.assertTrue(any('not based on main' in p for p in problems), problems)

    def test_fork_branch_missing_from_manifest_is_reported(self) -> None:
        git(self.repo, 'update-ref', 'refs/remotes/fork/stray', self.base)
        problems = self.problems('feature/absent')
        self.assertTrue(any('fork branches not in the manifest' in p for p in problems),
                        problems)
        self.assertTrue(any('stray' in p for p in problems), problems)

    def test_base_and_default_fork_branches_are_skipped(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a')
        commit(self.repo, 'a.txt', 'change\n', 'topic change')
        git(self.repo, 'update-ref', 'refs/remotes/fork/main', self.base)
        git(self.repo, 'update-ref', 'refs/remotes/fork/develop', self.base)
        git(self.repo, 'symbolic-ref', 'refs/remotes/fork/HEAD',
            'refs/remotes/fork/develop')
        git(self.repo, 'update-ref', 'refs/remotes/fork/leftover', self.base)
        problems = self.problems('feature/a')
        self.assertEqual(
            [p for p in problems if 'fork branches' in p],
            ['fork branches not in the manifest: 1: leftover'],
        )

    def test_clean_repo_has_no_problems(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a')
        commit(self.repo, 'a.txt', 'change\n', 'topic change')
        self.assertEqual(self.problems('feature/a'), [])


class UpstreamPrTest(unittest.TestCase):
    """The integration branch is base, then each upstream PR, then topics."""

    def setUp(self) -> None:
        self.integrate = integrate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        self.repo = self.ws / 'work/forks/alpha'
        self.repo.mkdir(parents=True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.name', 'Test')
        git(self.repo, 'config', 'user.email', 'test@example.invalid')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        self.base = commit(self.repo, 'README', 'base\n', 'base')

    def pr(self, number: int) -> str:
        git(self.repo, 'switch', '-q', '-c', f'upstream-pr/{number}', 'main')
        return commit(self.repo, f'pr-{number}.txt', 'pr\n', f'PR {number}')

    def entry(self, *branches: str, prs: list[int] | None = None) -> dict:
        return {
            'name': 'alpha',
            'role': 'libreecho',
            'base': 'main',
            'history_since': '2020-01-01',
            'upstream_prs': prs or [],
            'topics': [{'branch': branch} for branch in branches],
        }

    def rebuild(self, entry: dict) -> dict:
        return self.integrate.rebuild_repo(self.ws, entry, do_fetch=False)

    def test_order_is_base_then_prs_then_topics(self) -> None:
        pr_sha = self.pr(7)
        git(self.repo, 'switch', '-q', '-c', 'feature/a', 'upstream-pr/7')
        topic_sha = commit(self.repo, 'topic.txt', 'topic\n', 'topic change')
        built = self.rebuild(self.entry('feature/a', prs=[7]))
        ip = self.ws / 'work/integration/alpha'
        self.assertTrue((ip / 'pr-7.txt').is_file())
        self.assertTrue((ip / 'topic.txt').is_file())
        subjects = git_out(ip, 'log', '--first-parent', '-3', '--format=%s').splitlines()
        self.assertEqual(subjects, ['Merge feature/a into integration',
                                    'Merge upstream PR #7 into integration', 'base'])
        self.assertEqual(built['upstream_prs'], [{'number': 7, 'sha': pr_sha}])
        self.assertEqual(built['topics'], [{'branch': 'feature/a', 'sha': topic_sha}])

    def test_topic_based_on_a_merged_pr_does_not_reapply_it(self) -> None:
        pr_sha = self.pr(7)
        git(self.repo, 'switch', '-q', '-c', 'feature/a', 'upstream-pr/7')
        commit(self.repo, 'topic.txt', 'topic\n', 'topic change')
        self.rebuild(self.entry('feature/a', prs=[7]))
        ip = self.ws / 'work/integration/alpha'
        self.assertEqual((ip / 'pr-7.txt').read_text(), 'pr\n')
        # The PR commit is an ancestor exactly once; the topic merge adds only
        # its own commit.
        # Two non-merge commits reach HEAD (the PR and the topic) plus the two
        # integration merges; the PR commit is not applied twice.
        self.assertEqual(git_out(ip, 'rev-list', '--count', '--no-merges',
                                 'main..HEAD'), '2')
        self.assertTrue(git(self.repo, 'merge-base', '--is-ancestor', pr_sha, 'HEAD')
                        .returncode == 0)

    def test_topic_based_on_a_merge_of_two_prs_merges_cleanly(self) -> None:
        self.pr(577)
        self.pr(580)
        git(self.repo, 'switch', '-q', '-c', 'feat/wake-word-selection',
            'upstream-pr/577')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'merge 580',
            'upstream-pr/580')
        commit(self.repo, 'wake.txt', 'wake\n', 'wake selection')
        self.rebuild(self.entry('feat/wake-word-selection', prs=[577, 580]))
        ip = self.ws / 'work/integration/alpha'
        for name in ('pr-577.txt', 'pr-580.txt', 'wake.txt'):
            self.assertTrue((ip / name).is_file(), name)
        self.assertEqual(git_out(ip, 'rev-list', '--count', '--no-merges',
                                 'main..HEAD'), '3')
        subjects = git_out(ip, 'log', '--first-parent', '-4', '--format=%s').splitlines()
        self.assertEqual(subjects, [
            'Merge feat/wake-word-selection into integration',
            'Merge upstream PR #580 into integration',
            'Merge upstream PR #577 into integration',
            'base',
        ])

    def test_fetching_rebuild_fetches_pr_refs_from_upstream(self) -> None:
        pr_sha = self.pr(7)
        upstream = self.ws / 'upstream.git'
        upstream.mkdir()
        git(upstream, 'init', '--bare', '-q')
        git(self.repo, 'remote', 'add', 'upstream', upstream.as_uri())
        git(self.repo, 'push', '-q', 'upstream', 'main:main',
            'refs/heads/upstream-pr/7:refs/pull/7/head')
        git(self.repo, 'switch', '-q', 'main')
        git(self.repo, 'update-ref', '-d', 'refs/heads/upstream-pr/7')
        built = self.integrate.rebuild_repo(
            self.ws, self.entry(prs=[7]) | {'base': 'upstream/main'}, do_fetch=True)
        self.assertEqual(git_out(self.repo, 'rev-parse', 'refs/heads/upstream-pr/7'),
                         pr_sha)
        self.assertEqual(
            git_out(self.repo, 'rev-parse', 'refs/remotes/upstream/main'), self.base)
        self.assertEqual(built['upstream_prs'], [{'number': 7, 'sha': pr_sha}])

    def test_rebuild_fetches_the_pr_heads_a_generated_base_merges(self) -> None:
        pr_sha = self.pr(9)
        upstream = self.ws / 'upstream.git'
        upstream.mkdir()
        git(upstream, 'init', '--bare', '-q')
        git(self.repo, 'remote', 'add', 'upstream', upstream.as_uri())
        git(self.repo, 'push', '-q', 'upstream', 'main:main',
            'refs/heads/upstream-pr/9:refs/pull/9/head')
        git(self.repo, 'switch', '-q', 'main')
        git(self.repo, 'update-ref', '-d', 'refs/heads/upstream-pr/9')
        # No repo-level upstream_prs: the PR head to fetch is declared only by
        # the generated base, which is the gap a fresh clone hit.
        entry = {
            'name': 'alpha',
            'role': 'libreecho',
            'base': 'upstream/main',
            'history_since': '2020-01-01',
            'bases': {'base/fixes': {'upstream_prs': [9]}},
            'topics': [],
        }
        self.integrate.rebuild_repo(self.ws, entry, do_fetch=True)
        self.assertEqual(
            git_out(self.repo, 'rev-parse', 'refs/heads/upstream-pr/9'), pr_sha)
        self.assertEqual(git_out(self.repo, 'show', 'base/fixes:pr-9.txt'), 'pr')

    def test_a_missing_pr_ref_fails_before_merging(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a')
        commit(self.repo, 'topic.txt', 'topic\n', 'topic change')
        with self.assertRaisesRegex(self.integrate.Fail,
                                    r'upstream PR #99 ref .* is missing'):
            self.rebuild(self.entry('feature/a', prs=[99]))
        self.assertFalse((self.ws / 'work/integration/alpha').exists())

    def test_a_merge_base_beyond_the_boundary_fails_clearly(self) -> None:
        src = self.ws / 'boundary-src'
        src.mkdir()
        git(src, 'init', '-q', '-b', 'main')
        git(src, 'config', 'user.name', 'Test')
        git(src, 'config', 'user.email', 'test@example.invalid')
        git(src, 'config', 'commit.gpgsign', 'false')
        old = commit_at(src, 'README', 'base\n', 'base', '2020-01-01T00:00:00Z')
        commit_at(src, 'later.txt', 'later\n', 'advance base', '2026-06-01T00:00:00Z')
        git(src, 'switch', '-q', '-c', 'feature/old', old)
        commit_at(src, 'old.txt', 'old\n', 'old topic', '2026-06-01T00:00:00Z')
        clone = self.ws / 'work/forks/shallow'
        clone.parent.mkdir(parents=True, exist_ok=True)
        clone.mkdir()
        git(clone, 'init', '-q')
        git(clone, 'remote', 'add', 'origin', src.as_uri())
        subprocess.run(
            ['git', '-C', str(clone), 'fetch', '--no-tags',
             '--shallow-since=2026-03-01', 'origin',
             '+refs/heads/main:refs/remotes/origin/main',
             '+refs/heads/feature/old:refs/remotes/origin/feature/old'],
            check=True, capture_output=True, text=True, env=os.environ,
        )
        git(clone, 'update-ref', 'refs/heads/main', 'refs/remotes/origin/main')
        git(clone, 'update-ref', 'refs/heads/feature/old',
            'refs/remotes/origin/feature/old')
        entry = {
            'name': 'shallow',
            'role': 'libreecho',
            'base': 'main',
            'history_since': '2026-03-01',
            'topics': [{'branch': 'feature/old'}],
        }
        with self.assertRaisesRegex(self.integrate.Fail,
                                    r'history_since.*override'):
            self.integrate.rebuild_repo(self.ws, entry, do_fetch=False)

    def test_a_fetch_survives_a_shallow_entry_with_no_commit(self) -> None:
        src = self.ws / 'stale-src'
        src.mkdir()
        git(src, 'init', '-q', '-b', 'main')
        git(src, 'config', 'user.name', 'Test')
        git(src, 'config', 'user.email', 'test@example.invalid')
        git(src, 'config', 'commit.gpgsign', 'false')
        commit_at(src, 'README', 'base\n', 'base', '2020-01-01T00:00:00Z')
        commit_at(src, 'b.txt', 'b\n', 'in window', '2026-06-01T00:00:00Z')
        clone = self.ws / 'work/forks/stale'
        clone.mkdir(parents=True)
        git(clone, 'init', '-q')
        git(clone, 'remote', 'add', 'origin', src.as_uri())
        entry = {'name': 'stale', 'history_since': '2026-03-01'}
        refspecs = ['+refs/heads/main:refs/remotes/origin/main']
        self.integrate.fetch_shallow(clone, entry, 'origin', refspecs)
        absent = commit_at(src, 'c.txt', 'c\n', 'never fetched',
                           '2026-07-01T00:00:00Z')
        head = commit_at(src, 'd.txt', 'd\n', 'tip', '2026-08-01T00:00:00Z')
        with (clone / '.git/shallow').open('a', encoding='utf-8') as fh:
            fh.write(absent + '\n')
        self.integrate.fetch_shallow(clone, entry, 'origin', refspecs)
        self.assertEqual(git_out(clone, 'rev-parse', 'refs/remotes/origin/main'),
                         head)

    def lock(self, entry: dict) -> dict:
        manifest = {'schema_version': 2, 'history_since': '2020-01-01',
                    'repos': [entry]}
        (self.ws / 'integration.json').write_text(json.dumps(manifest),
                                                   encoding='utf-8')
        built = self.rebuild(entry)
        self.integrate.write_lock(self.ws, manifest, {'alpha': built},
                                  self.ws / 'integration.json')
        return json.loads((self.ws / self.integrate.LOCK_REL).read_text())

    def advance(self, ref: str, message: str) -> str:
        old = git_out(self.repo, 'rev-parse', ref)
        tree = git_out(self.repo, 'rev-parse', f'{old}^{{tree}}')
        new = git_out(self.repo, 'commit-tree', tree, '-p', old, '-m', message)
        git(self.repo, 'update-ref', ref, new)
        return new

    def test_lock_records_pr_heads_and_check_lock_sees_a_move(self) -> None:
        self.pr(7)
        git(self.repo, 'switch', '-q', '-c', 'feature/a', 'upstream-pr/7')
        commit(self.repo, 'topic.txt', 'topic\n', 'topic change')
        entry = self.entry('feature/a', prs=[7])
        lock = self.lock(entry)
        self.assertEqual(list(lock['repos']), ['alpha'])
        self.assertEqual([p['number'] for p in lock['repos']['alpha']['upstream_prs']], [7])
        self.assertRegex(lock['repos']['alpha']['upstream_prs'][0]['sha'], r'^[0-9a-f]{40}$')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 0)
        self.advance('refs/heads/upstream-pr/7', 'PR advance')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 1)
        self.assertIn('upstream PR #7 moved', out.getvalue())

    def test_check_lock_sees_a_moved_topic(self) -> None:
        self.pr(7)
        git(self.repo, 'switch', '-q', '-c', 'feature/a', 'upstream-pr/7')
        commit(self.repo, 'topic.txt', 'topic\n', 'topic change')
        entry = self.entry('feature/a', prs=[7])
        self.lock(entry)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 0)
        self.advance('refs/heads/feature/a', 'topic advance')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 1)
        self.assertIn('topic feature/a moved', out.getvalue())

    def test_a_failed_rebuild_keeps_the_previous_lock_entry(self) -> None:
        self.pr(7)
        git(self.repo, 'switch', '-q', '-c', 'feature/a', 'upstream-pr/7')
        commit(self.repo, 'topic.txt', 'topic\n', 'topic change')
        lock = self.lock(self.entry('feature/a', prs=[7]))
        head = lock['repos']['alpha']['head']

        bad = self.entry('feature/missing')
        manifest = {'schema_version': 2, 'history_since': '2020-01-01',
                    'repos': [bad]}
        (self.ws / 'integration.json').write_text(json.dumps(manifest),
                                                   encoding='utf-8')
        with redirect_stdout(io.StringIO()), \
                mock.patch.object(self.integrate.sys, 'stderr', io.StringIO()):
            self.assertEqual(
                self.integrate.cmd_rebuild(self.ws, manifest, [], False), 1)
        after = json.loads((self.ws / self.integrate.LOCK_REL).read_text())
        self.assertEqual(after['repos']['alpha']['head'], head)
        self.assertIn('resolutions', after['repos']['alpha'])


class UpstreamPrNumbersTest(unittest.TestCase):
    """The fetch list is the repo's PRs plus every base's, deduplicated."""

    def test_base_declared_numbers_join_the_repo_list_once(self) -> None:
        entry = {
            'name': 'alpha',
            'upstream_prs': [7, 577],
            'bases': {
                'base/fixes': {'upstream_prs': [562]},
                'base/wake': {'upstream_prs': [577, 580]},
            },
        }
        self.assertEqual(repo.upstream_pr_numbers(entry), [7, 577, 562, 580])


class ResolutionStoreTest(unittest.TestCase):
    """A conflict replays from integration/resolutions/, never from rerere."""

    def setUp(self) -> None:
        self.integrate = integrate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        self.repo = self.ws / 'work/forks/alpha'
        self.repo.mkdir(parents=True)
        git(self.repo, 'init', '-q', '-b', 'main')
        git(self.repo, 'config', 'user.name', 'Test')
        git(self.repo, 'config', 'user.email', 'test@example.invalid')
        git(self.repo, 'config', 'commit.gpgsign', 'false')
        self.base = commit(self.repo, 'shared.txt', 'one\ntwo\nthree\n', 'base')

    def entry(self, *branches: str, bases: dict | None = None) -> dict:
        return {
            'name': 'alpha',
            'role': 'libreecho',
            'base': 'main',
            'upstream_prs': [],
            'bases': bases or {},
            'topics': [{'branch': branch} for branch in branches],
        }

    def manifest(self, entry: dict) -> dict:
        doc = {'schema_version': 2, 'history_since': '2020-01-01',
               'repos': [entry]}
        (self.ws / 'integration.json').write_text(json.dumps(doc), encoding='utf-8')
        return doc

    def conflict_topics(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'feature/a', 'main')
        commit(self.repo, 'shared.txt', 'one\na\nthree\n', 'topic a')
        git(self.repo, 'switch', '-q', '-c', 'feature/b', 'main')
        commit(self.repo, 'shared.txt', 'one\nb\nthree\n', 'topic b')

    def rebuild(self, entry: dict, previous: dict | None = None) -> dict:
        return self.integrate.rebuild_repo(self.ws, entry, do_fetch=False,
                                           previous=previous)

    def entries(self, repo: str = 'alpha') -> list[Path]:
        store = self.ws / self.integrate.RESOLUTIONS_REL / repo
        if not store.is_dir():
            return []
        return sorted(path for path in store.iterdir()
                      if path.is_dir() and (path / 'index.json').is_file())

    def capture(self, entry: dict, worktree: Path, target: str, part: str) -> None:
        self.integrate.cmd_capture_resolution(
            self.ws, self.manifest(entry), entry['name'], str(worktree), target, part)

    def test_a_conflict_without_a_store_entry_fails_and_leaves_the_merge(self) -> None:
        self.conflict_topics()
        entry = self.entry('feature/a', 'feature/b')
        with self.assertRaisesRegex(self.integrate.Fail, 'left in progress'):
            self.rebuild(entry)
        ip = self.ws / 'work/integration/alpha'
        self.assertTrue(self.integrate.merge_in_progress(ip))
        self.assertIn('shared.txt', self.integrate.unmerged_paths(ip))

    def test_capture_records_the_resolution_and_rebuild_replays_it(self) -> None:
        self.conflict_topics()
        entry = self.entry('feature/a', 'feature/b')
        ip = self.ws / 'work/integration/alpha'
        with self.assertRaises(self.integrate.Fail):
            self.rebuild(entry)
        (ip / 'shared.txt').write_text('one\nresolved\nthree\n', encoding='utf-8')
        self.capture(entry, ip, 'integration', 'feature/b')

        [entry_dir] = self.entries()
        index = json.loads((entry_dir / 'index.json').read_text())
        self.assertEqual(list(index['paths']), ['shared.txt'])
        self.assertEqual(
            (entry_dir / 'files/shared.txt').read_text(),
            'one\nresolved\nthree\n',
        )
        captured_tree = git_out(ip, 'rev-parse', 'HEAD^{tree}')

        built = self.rebuild(entry)
        self.assertEqual((ip / 'shared.txt').read_text(), 'one\nresolved\nthree\n')
        self.assertEqual(built['head'], git_out(ip, 'rev-parse', 'HEAD'))
        # Commit timestamps make a fresh merge sha each run; the tree the store
        # produces is the stable part and must match the captured resolution.
        self.assertEqual(git_out(ip, 'rev-parse', 'HEAD^{tree}'), captured_tree)

        manifest = self.manifest(entry)
        self.integrate.write_lock(self.ws, manifest, {'alpha': built},
                                  self.ws / 'integration.json')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 0)
        second = self.rebuild(entry)
        self.integrate.write_lock(self.ws, manifest, {'alpha': second},
                                  self.ws / 'integration.json')
        lock = json.loads((self.ws / self.integrate.LOCK_REL).read_text())
        self.assertEqual(lock['repos']['alpha']['head'], git_out(ip, 'rev-parse', 'HEAD'))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 0)

    def test_capture_pairs_a_rename_before_a_short_old_path(self) -> None:
        commit(self.repo, 'ab', 'old\n', 'add ab')
        commit(self.repo, 'other.txt', 'other\n', 'add other')
        self.conflict_topics()
        entry = self.entry('feature/a', 'feature/b')
        ip = self.ws / 'work/integration/alpha'
        with self.assertRaises(self.integrate.Fail):
            self.rebuild(entry)
        (ip / 'shared.txt').write_text('one\nresolved\nthree\n', encoding='utf-8')
        # The rename record ends with the two-character old path "ab". Dropping
        # short records would make the following " M other.txt" look like that
        # old path and hide the outside worktree change.
        git(ip, 'mv', 'ab', 'abc.txt')
        (ip / 'other.txt').write_text('changed\n', encoding='utf-8')
        with self.assertRaisesRegex(self.integrate.Fail, 'outside the unmerged set'):
            self.capture(entry, ip, 'integration', 'feature/b')

    def test_a_moved_topic_is_not_replayed_from_the_old_resolution(self) -> None:
        self.conflict_topics()
        entry = self.entry('feature/a', 'feature/b')
        ip = self.ws / 'work/integration/alpha'
        with self.assertRaises(self.integrate.Fail):
            self.rebuild(entry)
        (ip / 'shared.txt').write_text('one\nresolved\nthree\n', encoding='utf-8')
        self.capture(entry, ip, 'integration', 'feature/b')
        [entry_dir] = self.entries()

        git(self.repo, 'switch', '-q', 'feature/b')
        commit(self.repo, 'shared.txt', 'one\nb-moved\nthree\n', 'move the topic')
        with self.assertRaises(self.integrate.Fail) as caught:
            self.rebuild(entry)
        # The new inputs hash to a different key, so the old entry cannot be
        # replayed; the merge stays in progress for a fresh capture.
        self.assertIn('left in progress', str(caught.exception))
        self.assertTrue(self.integrate.merge_in_progress(ip))
        self.assertTrue(entry_dir.is_dir())

    def test_a_virtual_merge_base_does_not_make_the_resolution_stale(self) -> None:
        # A criss-cross history gives the topic merge two merge bases, so git
        # merges them into a virtual stage 1 whose labels name commits that a
        # real rebuild recreates. Only stages 2 and 3 may key the resolution.
        self.conflict_topics()
        for ours, theirs, body in (('topic/x', 'feature/b', 'x\n'),
                                   ('topic/y', 'feature/a', 'y\n')):
            start = 'feature/a' if ours == 'topic/x' else 'feature/b'
            git(self.repo, 'switch', '-q', '-C', ours, start)
            subprocess.run(['git', '-C', str(self.repo), 'merge', '-q', '--no-ff', theirs],
                           capture_output=True, check=False)
            (self.repo / 'shared.txt').write_text(body, encoding='utf-8')
            git(self.repo, 'commit', '-q', '-am', f'resolve {ours}')
        entry = self.entry('topic/x', 'topic/y')
        ip = self.ws / 'work/integration/alpha'
        with self.assertRaises(self.integrate.Fail):
            self.rebuild(entry)
        stages = self.integrate.index_stages(ip, 'shared.txt')
        self.assertTrue(self.integrate.has_virtual_base(ip, stages))
        (ip / 'shared.txt').write_text('resolved\n', encoding='utf-8')
        self.capture(entry, ip, 'integration', 'topic/y')

        [entry_dir] = self.entries()
        index = json.loads((entry_dir / 'index.json').read_text())
        self.assertEqual(
            [entry[2] for entry in index['paths']['shared.txt']['stages']],
            ['2', '3'],
        )
        self.rebuild(entry)
        self.assertEqual((ip / 'shared.txt').read_text(), 'resolved\n')

    def test_a_generated_base_replays_a_stored_resolution(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'fix/a', 'main')
        commit(self.repo, 'shared.txt', 'one\nfix-a\nthree\n', 'fix a')
        git(self.repo, 'switch', '-q', '-c', 'fix/b', 'main')
        commit(self.repo, 'shared.txt', 'one\nfix-b\nthree\n', 'fix b')
        entry = self.entry(bases={'base/fixes': {'branches': ['fix/a', 'fix/b']}})
        self.manifest(entry)
        with self.assertRaisesRegex(self.integrate.Fail, 'left in progress'):
            self.rebuild(entry)
        tmp = self.repo.parent / 'alpha-basegen'
        self.assertTrue(tmp.is_dir())
        self.assertTrue(self.integrate.merge_in_progress(tmp))
        (tmp / 'shared.txt').write_text('one\nbase-resolved\nthree\n', encoding='utf-8')
        self.capture(entry, tmp, 'base/fixes', 'fix/b')

        self.rebuild(entry)
        self.assertFalse(tmp.exists())
        self.assertEqual(git_out(self.repo, 'show', 'base/fixes:shared.txt'),
                         'one\nbase-resolved\nthree')

    def test_the_same_conflict_in_a_base_and_in_integration_is_stored_once(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'fix/a', 'main')
        commit(self.repo, 'shared.txt', 'one\nfix-a\nthree\n', 'fix a')
        git(self.repo, 'switch', '-q', '-c', 'fix/b', 'main')
        commit(self.repo, 'shared.txt', 'one\nfix-b\nthree\n', 'fix b')
        entry = self.entry('fix/a', 'fix/b',
                           bases={'base/fixes': {'branches': ['fix/a', 'fix/b']}})
        self.manifest(entry)
        with self.assertRaisesRegex(self.integrate.Fail, 'left in progress'):
            self.rebuild(entry)
        tmp = self.repo.parent / 'alpha-basegen'
        (tmp / 'shared.txt').write_text('one\nshared\nthree\n', encoding='utf-8')
        self.capture(entry, tmp, 'base/fixes', 'fix/b')
        self.assertEqual(len(self.entries()), 1)

        built = self.rebuild(entry)
        self.assertEqual(len(self.entries()), 1)
        self.assertEqual(len(built['resolutions']), 1)
        self.assertEqual((tmp / 'shared.txt').exists(), False)
        self.assertEqual(git_out(self.repo, 'show', 'base/fixes:shared.txt'),
                         'one\nshared\nthree')
        ip = self.ws / 'work/integration/alpha'
        self.assertEqual((ip / 'shared.txt').read_text(), 'one\nshared\nthree\n')

    def test_a_kept_base_carries_its_record_and_a_regenerated_one_refreshes_it(self) -> None:
        git(self.repo, 'switch', '-q', '-c', 'fix/a', 'main')
        commit(self.repo, 'shared.txt', 'one\nfix-a\nthree\n', 'fix a')
        git(self.repo, 'switch', '-q', '-c', 'fix/b', 'main')
        commit(self.repo, 'shared.txt', 'one\nfix-b\nthree\n', 'fix b')
        entry = self.entry(bases={'base/fixes': {'branches': ['fix/a', 'fix/b']}})
        manifest = self.manifest(entry)
        tmp = self.repo.parent / 'alpha-basegen'

        with self.assertRaisesRegex(self.integrate.Fail, 'left in progress'):
            self.rebuild(entry)
        (tmp / 'shared.txt').write_text('one\nshared\nthree\n', encoding='utf-8')
        self.capture(entry, tmp, 'base/fixes', 'fix/b')
        [old_dir] = self.entries()
        old_key = old_dir.name
        built = self.rebuild(entry)
        self.assertEqual(built['resolutions'], [])
        self.assertEqual(built['base_resolutions'], {'base/fixes': [old_key]})
        self.integrate.write_lock(self.ws, manifest, {'alpha': built},
                                  self.ws / 'integration.json')

        # The base is current now, so it replays nothing; its previous record
        # must still make the entry count as used.
        lock = json.loads((self.ws / self.integrate.LOCK_REL).read_text())
        kept = self.rebuild(entry, previous=lock['repos']['alpha'])
        self.assertEqual(kept['base_resolutions'], {'base/fixes': [old_key]})
        self.integrate.write_lock(self.ws, manifest, {'alpha': kept},
                                  self.ws / 'integration.json')
        out = io.StringIO()
        with redirect_stdout(out):
            self.integrate.cmd_prune_resolutions(self.ws, manifest, apply=False)
        self.assertNotIn(old_key, out.getvalue())

        # Moving an input forces regeneration: the record refreshes to the new
        # key and the old entry becomes prunable.
        git(self.repo, 'switch', '-q', 'fix/b')
        commit(self.repo, 'shared.txt', 'one\nfix-b2\nthree\n', 'move fix b')
        lock = json.loads((self.ws / self.integrate.LOCK_REL).read_text())
        with self.assertRaisesRegex(self.integrate.Fail, 'left in progress'):
            self.rebuild(entry, previous=lock['repos']['alpha'])
        (tmp / 'shared.txt').write_text('one\nshared-2\nthree\n', encoding='utf-8')
        self.capture(entry, tmp, 'base/fixes', 'fix/b')
        rebuilt = self.rebuild(entry, previous=lock['repos']['alpha'])
        new_key = next(directory.name for directory in self.entries()
                       if directory.name != old_key)
        self.assertEqual(rebuilt['base_resolutions'], {'base/fixes': [new_key]})
        self.integrate.write_lock(self.ws, manifest, {'alpha': rebuilt},
                                  self.ws / 'integration.json')
        out = io.StringIO()
        with redirect_stdout(out):
            self.integrate.cmd_prune_resolutions(self.ws, manifest, apply=True)
        self.assertIn(old_key, out.getvalue())
        self.assertNotIn(new_key, out.getvalue())
        self.assertEqual([directory.name for directory in self.entries()], [new_key])

    def test_prune_dry_run_lists_then_apply_removes_an_unused_entry(self) -> None:
        self.conflict_topics()
        entry = self.entry('feature/a', 'feature/b')
        manifest = self.manifest(entry)
        ip = self.ws / 'work/integration/alpha'
        with self.assertRaises(self.integrate.Fail):
            self.rebuild(entry)
        (ip / 'shared.txt').write_text('one\nresolved\nthree\n', encoding='utf-8')
        self.capture(entry, ip, 'integration', 'feature/b')
        built = self.rebuild(entry)
        self.integrate.write_lock(self.ws, manifest, {'alpha': built},
                                  self.ws / 'integration.json')
        [live] = self.entries()

        orphan = self.ws / self.integrate.RESOLUTIONS_REL / 'alpha' / ('0' * 64)
        orphan.mkdir(parents=True)
        (orphan / 'index.json').write_text(json.dumps({
            'schema_version': 1, 'repo': 'alpha',
            'target': 'integration', 'part': 'gone', 'paths': {},
        }), encoding='utf-8')

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(
                self.integrate.cmd_prune_resolutions(self.ws, manifest, apply=False), 0)
        self.assertIn('would remove alpha/' + '0' * 64, out.getvalue())
        self.assertNotIn(live.name, out.getvalue())
        self.assertTrue(orphan.is_dir())

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(
                self.integrate.cmd_prune_resolutions(self.ws, manifest, apply=True), 0)
        self.assertIn('removed alpha/' + '0' * 64, out.getvalue())
        self.assertFalse(orphan.exists())
        self.assertTrue(live.is_dir())

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(
                self.integrate.cmd_prune_resolutions(self.ws, manifest, apply=False), 0)
        self.assertIn('no unused resolution entries', out.getvalue())

    def test_check_lock_detects_a_changed_store(self) -> None:
        self.conflict_topics()
        entry = self.entry('feature/a', 'feature/b')
        ip = self.ws / 'work/integration/alpha'
        with self.assertRaises(self.integrate.Fail):
            self.rebuild(entry)
        (ip / 'shared.txt').write_text('one\nresolved\nthree\n', encoding='utf-8')
        self.capture(entry, ip, 'integration', 'feature/b')
        manifest = self.manifest(entry)
        built = self.rebuild(entry)
        self.integrate.write_lock(self.ws, manifest, {'alpha': built},
                                  self.ws / 'integration.json')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 0)

        [entry_dir] = self.entries()
        stored = entry_dir / 'files/shared.txt'
        stored.write_text('one\nchanged-by-hand\nthree\n', encoding='utf-8')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.integrate.cmd_check_lock(self.ws), 1)
        self.assertIn('resolutions_sha256', out.getvalue())


class ManifestValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.integrate = integrate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)

    def write(self, *entries: dict) -> None:
        doc = {'schema_version': 2, 'history_since': '2020-01-01',
               'repos': list(entries)}
        (self.ws / 'integration.json').write_text(json.dumps(doc), encoding='utf-8')

    def write_raw(self, doc: dict) -> None:
        (self.ws / 'integration.json').write_text(json.dumps(doc), encoding='utf-8')

    def repo_entry(self, topics: list[dict], **fields) -> dict:
        entry = {'name': 'alpha', 'role': 'libreecho',
                 'base': 'upstream/main',
                 'bases': {'base/fixes': {'branches': ['fix/a']}},
                 'topics': topics}
        entry.update(fields)
        return entry

    def test_a_topic_base_that_names_nothing_is_rejected(self) -> None:
        self.write(self.repo_entry([{'branch': 'feature/a', 'base': 'nowhere'}]))
        with self.assertRaisesRegex(self.integrate.Fail, 'base .* is not the repo base'):
            self.integrate.load_manifest(self.ws)

    def test_repo_and_generated_bases_and_earlier_topics_are_accepted(self) -> None:
        self.write(self.repo_entry([
            {'branch': 'feature/a'},
            {'branch': 'feature/b', 'base': 'feature/a'},
            {'branch': 'feature/c', 'base': 'base/fixes'},
            {'branch': 'feature/d', 'base': 'upstream/main'},
        ]))
        self.integrate.load_manifest(self.ws)

    def test_a_later_topic_is_not_a_valid_base(self) -> None:
        self.write(self.repo_entry([
            {'branch': 'feature/a', 'base': 'feature/b'},
            {'branch': 'feature/b'},
        ]))
        with self.assertRaisesRegex(self.integrate.Fail, 'base .* is not the repo base'):
            self.integrate.load_manifest(self.ws)

    def test_schema_1_is_rejected(self) -> None:
        self.write_raw({'schema_version': 1, 'history_since': '2020-01-01',
                        'repos': [self.repo_entry([])]})
        with self.assertRaisesRegex(repo.Fail, 'schema_version 1 is no longer supported'):
            repo.load_manifest(self.ws)

    def test_a_missing_role_is_rejected(self) -> None:
        entry = self.repo_entry([])
        del entry['role']
        self.write(entry)
        with self.assertRaisesRegex(repo.Fail, "missing 'role'"):
            repo.load_manifest(self.ws)

    def test_an_unknown_role_is_rejected(self) -> None:
        self.write(self.repo_entry([], role='router'))
        with self.assertRaisesRegex(repo.Fail, "role 'router' is not one of"):
            repo.load_manifest(self.ws)

    def test_a_duplicate_role_is_rejected(self) -> None:
        self.write(self.repo_entry([]), self.repo_entry([], name='beta'))
        with self.assertRaisesRegex(repo.Fail, "duplicate role 'libreecho'"):
            repo.load_manifest(self.ws)


class ManifestDirtyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.integrate = integrate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        git(self.ws, 'init', '-q')
        git(self.ws, 'config', 'user.name', 'Test')
        git(self.ws, 'config', 'user.email', 'test@example.invalid')
        git(self.ws, 'config', 'commit.gpgsign', 'false')
        (self.ws / 'integration.json').write_text('{"repos": []}\n', encoding='utf-8')
        git(self.ws, 'add', 'integration.json')
        git(self.ws, 'commit', '-q', '-m', 'manifest')

    def test_clean_manifest_is_not_dirty(self) -> None:
        self.assertFalse(self.integrate.manifest_dirty(self.ws))

    def test_uncommitted_manifest_change_is_dirty(self) -> None:
        (self.ws / 'integration.json').write_text('{"repos": []}\n\n', encoding='utf-8')
        self.assertTrue(self.integrate.manifest_dirty(self.ws))

    def test_rebuild_refuses_a_dirty_manifest_without_the_flag(self) -> None:
        (self.ws / 'integration.json').write_text('{"repos": []}\n\n', encoding='utf-8')
        with self.assertRaisesRegex(self.integrate.Fail, 'allow-dirty-manifest'):
            self.integrate.cmd_rebuild(self.ws, {'repos': []}, [], False)

    def test_the_flag_allows_a_dirty_manifest(self) -> None:
        (self.ws / 'integration.json').write_text('{"repos": []}\n\n', encoding='utf-8')
        with mock.patch.object(self.integrate, 'select_repos', return_value=[]), \
                mock.patch.object(self.integrate, 'write_lock'):
            self.assertEqual(
                self.integrate.cmd_rebuild(self.ws, {'repos': []}, [], False,
                                           allow_dirty_manifest=True),
                0,
            )


class BuildGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.integrate = integrate

    def workspace(self, tmp: str) -> Path:
        ws = Path(tmp)
        (ws / 'work/builds').mkdir(parents=True)
        return ws

    @contextmanager
    def held_lock(self, ws: Path):
        # flock conflicts between separate open file descriptions, so a lock
        # held here blocks the probe even inside the same process.
        fd = os.open(ws / 'work/builds/.build.lock', os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.write(fd, f'{os.getpid()}\n'.encode())
            yield
        finally:
            os.close(fd)

    def test_no_lock_means_no_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self.integrate.build_in_progress(self.workspace(tmp)))

    def test_held_lock_stops_a_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.workspace(tmp)
            with self.held_lock(ws):
                self.assertEqual(self.integrate.build_in_progress(ws), os.getpid())

    def test_the_builds_own_rebuild_may_pass_the_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.workspace(tmp)
            manifest = {'repos': []}
            with self.held_lock(ws), \
                    mock.patch.object(self.integrate, 'select_repos', return_value=[]), \
                    mock.patch.object(self.integrate, 'write_lock'):
                rc = self.integrate.cmd_rebuild(ws, manifest, [], False,
                                                allow_during_build=True)
                self.assertEqual(rc, 0)
                with self.assertRaises(self.integrate.Fail):
                    self.integrate.cmd_rebuild(ws, manifest, [], False)

    def test_unheld_lock_file_is_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.workspace(tmp)
            (ws / 'work/builds/.build.lock').write_text('4194305\n')
            self.assertIsNone(self.integrate.build_in_progress(ws))


if __name__ == '__main__':
    unittest.main()

# Pre-push checklist (2026-11-29, final check after signed re-author)

Every topic in all 8 repos is signed (E) by Tom Grozev, with zero merges in its own range.
Linux topics carry Signed-off-by. The generated bases (`base/lidar-fixes` in Platform and
Linux, `lidar-base` in LibreEcho, `base/wake-word` in UI) are NOT pushed.

## 0. Finish the integration rebuild (owner, local only)

The last `rebuild` stopped with a merge in progress in three generated integration
worktrees; rerere did not replay. Each merge has the same inputs (same parent trees) as an
earlier integration merge, so reuse that resolution:
```
fix() { d=work/integration/$1; f=$(git -C $d diff --name-only --diff-filter=U)
  git -C $d checkout $2 -- $f && git -C $d add -- $f
  [ "$(git -C $d write-tree)" = "$(git -C $d rev-parse $2^{tree})" ] && git -C $d commit --no-edit; }
fix LibreEcho-Platform 12bda3b6a5c3   # feature/lidar-support after micro-wake-word
fix LibreEcho-UI       03f1858ddde6   # feat/lidar-radio
fix LibreEcho          0be28476c2e1   # feat/micro-wake-word after #399
python3 tools/integrate.py rebuild && python3 tools/integrate.py check-lock   # all 8 PASS
```

## 1. Move the release tags to the signed heads (owner, local only)

Both `lidar-v1.0.2` tags still point at pre-re-author commits (<BOT_ACCOUNT_A> committer,
unsigned). Pushing them would publish those commits. Same source: amonet trees are
identical; kaeru differs only in 2 README lines.
```
git -C work/forks/amonet tag -s -f -m "Source of amonet-lidar-v1.0.2.zip" lidar-v1.0.2 4fb6f65bdc6a
git -C work/forks/kaeru tag -s -f -m "Source of the Kaeru image in amonet-lidar-v1.0.2.zip" lidar-v1.0.2 ce40781dc1fd
```

## 2. Push per fork (every lease names the current fork tip)

### LibreEcho-Platform
```
cd work/forks/LibreEcho-Platform
git push fork fix/test-lab-paths fix/airplay-sysroot fix/opus-link-sysroot fix/kernel-6.18-label
git push fork --force-with-lease=feat/micro-wake-word:87b724c046 feat/micro-wake-word \
  --force-with-lease=feature/lidar-support:317d9c0d4b feature/lidar-support \
  --force-with-lease=feat/lidar-radio:cf70d2d103 feat/lidar-radio
```
Heads: test-lab-paths 136ff98c391e, airplay 12f744ad2d0b, opus 94da14c60809,
kernel-6.18-label 81184421970e, micro-wake-word 9104c01ecd1d, lidar-support cea840a3c73b,
lidar-radio 52e1d45a6504.

### LibreEcho-UI
```
cd work/forks/LibreEcho-UI
git push fork fix/buttond-privacy-latch fix/timed-epoch
git push fork --force-with-lease=fix/config-import:f8198d93c5 fix/config-import \
  --force-with-lease=feat/wake-word-selection:e59a581e32 feat/wake-word-selection \
  --force-with-lease=feature/lidar-support:bcc37698bf feature/lidar-support \
  --force-with-lease=feat/lidar-radio:99a511e50f feat/lidar-radio
```
Heads: buttond 8dc2bd2b8b18, timed-epoch 05fe67c40513, config-import 9cabc145d37d,
wake-word-selection 38561ca4755e, lidar-support ec7b065a5acf, lidar-radio b30209531fa5.

### LibreEcho-Linux
```
cd work/forks/LibreEcho-Linux
git push fork fix/8250-mtk-serial fix/iio-ambient-light fix/aic32x4-page-selector fix/musb-fixes
git push fork --force-with-lease=feature/lidar-support:cf2eb4c092 feature/lidar-support
```
Heads: 8250 245b63b67a38, iio 9a69fd9db74e, aic32x4 2580c044f671, musb 4c3536cee9ca,
lidar-support c560cf3dd600.

### LibreEcho
```
cd work/forks/LibreEcho
git push fork --force-with-lease=feat/micro-wake-word:490674d85a feat/micro-wake-word \
  --force-with-lease=feat/build-container:dc5f443d63 feat/build-container \
  --force-with-lease=feature/lidar-support:f4e7054e38 feature/lidar-support \
  --force-with-lease=feat/lidar-radio:55de170dec feat/lidar-radio
```
Heads: micro-wake-word ed8d091d1d6a, build-container 87cb282ed7ec, lidar-support
3d36d46ce602, lidar-radio 9679b50305ad.

### LibreEcho-Installer-Web, kaeru, amonet
```
git -C work/forks/LibreEcho-Installer-Web push fork --force-with-lease=feature/lidar-support:5db146a1f6 feature/lidar-support
git -C work/forks/kaeru push fork --force-with-lease=feature/lidar-support:f440593498 feature/lidar-support refs/tags/lidar-v1.0.2
git -C work/forks/amonet push fork --force-with-lease=mt8167-lidar:09b5dd81ff mt8167-lidar refs/tags/lidar-v1.0.2
```
Heads: Installer-Web 77577d40ce72, kaeru ce40781dc1fd, amonet 4fb6f65bdc6a.
amonet-koboreru: in sync, nothing to do. Old tags lidar-v1.0.0/v1.0.1 keep their releases.

## 3. Fork deletions (after pushing)

```
for r in LibreEcho-Platform LibreEcho-UI LibreEcho-Linux LibreEcho; do
  git -C work/forks/$r push fork --delete fix/general-fixes-from-lidar-port
done
```
UI fork also has a `main` with no local counterpart: inspect before touching.

## 4. Amonet release with the Lidar ZIP (before the docs push: the docs link to it)

Use the dist ZIP. `work/amonet-lidar-v1.0.2.zip` is an older build with another digest.
```
ZIP=work/forks/amonet/dist/lidar/amonet-lidar-v1.0.2.zip
sha256sum "$ZIP"; stat -c %s "$ZIP"   # 1e0ed7133563...33fc47f8, 1386375
gh release create lidar-v1.0.2 "$ZIP" --repo TomGrozev/amonet --verify-tag \
  --title "amonet-lidar v1.0.2 (Echo Plus 2nd Gen)" \
  --notes-file private/lab/phase-08/amonet-release-notes.md
```

## 5. This repo

```
git push origin main
```

## 6. Upstream PRs and the #394 comment

Open drafts in the order of `pr-bodies/index.md` (fixes first, then Lidar, then radio),
body from `pr-bodies/<repo>/<branch>.md`, e.g.
```
gh pr create --draft --repo aslater3/LibreEcho-Platform --base release/0.15.0 \
  --head TomGrozev:feature/lidar-support --body-file private/lab/phase-08/pr-bodies/LibreEcho-Platform/feature-lidar-support.md --title "..."
```
Then post private/upstream/issue-394-comment.md on aslater3/LibreEcho#394.
amonet-koboreru PR: owner-written only.

## 7. Local cleanup (owner picks)

- Stashes: Platform 4, UI 7, Linux 8, LibreEcho 11.
- Detached worktrees: work/tmp/baseline, LibreEcho-Linux-general, LibreEcho-UI-general, LibreEcho-UI-wake.
- Local backup/* branches, backup/pre-* refs, archive/* and pre-separation/* tags,
  Linux rebuild/lidar, LibreEcho scratch/relidar, amonet review/pr-1-fixes and review/pr-2-fixes,
  backup/linux-wt-signed, backup/platform-wt-*.
- work/platform-wt-backup.tgz.

## Verified claims the review corrected (do not re-introduce)

- ZIP sha256 pin and hardware_accepted:false live in LibreEcho, not Platform.
- aic32x4 page-selector + volatile regs = one commit.
- Chain checks: preloader image digest inside the ZIP; live GPT must place expdb/tee1
  at the reviewed offsets. No per-unit identity check.
- Bases are generated from the manifest, not pushed branches.

## Lab build result

PASS (exit 0), host `--no-container`. Built from the signed integration branches.
- Version v0.2.73 (v0.2.71/v0.2.72 deleted: stale build.log hash, fixed in main 29b61127b0).
- `sha256sum -c SHA256SUMS` PASS. OTA sha256 bb78b6a10e7b5fedcb3dc4dec51202345292d6161516c498cf8dc2eef2a87dfb, 16793600 bytes.
- Deployed to the development unit 2026-11-29 (owner): the device boots.
- Build image pin: sha256:eec99eebddb47e496f51dacd5b9281e8dc9173999763f23fa71935c5e4756510 (main 5f53b066ca).

## Check note

`python3 tools/check.py` PASS on all gates (python compile, json, links, docs, and
every `tools/test_*.py` test, `test_lab_build.py` included).

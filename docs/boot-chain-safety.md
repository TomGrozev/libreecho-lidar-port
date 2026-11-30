# Boot-chain safety

These rules apply to every write on an Echo Plus 2nd Gen (`Lidar`). The port plan
kept them in one section, extracted here; [the port plan](plan.md) records the phases that
follow them, and [the install guide](install-new-lidar.md) repeats them for the install
procedure.

After Kaeru is installed, expdb holds the Kaeru LK stage (MTK magic
`88 16 88 58` at offset 0). The fastboot marker lives in `misc[0:16]`, not expdb. Never
erase expdb and never write `FASTBOOT_PLEASE` there on a v2 chain. Use Kaeru's own reboot
flow and preserve expdb.

The chain write has a fixed order, and each part of it is load-bearing:

- The installer accepts only a unit whose own BOOT0 area 1 already holds the pinned 2019
  preloader build. A unit with the 2023 build is refused: no Koboreru patch offsets exist
  for that build's layout, and writing a different preloader generation can brick the
  chain against RPMB anti-rollback. The development unit shipped with the 2023 build and
  was converted earlier from a reference kit, a route the tools no longer offer.
- BOOT1 (eMMC boot area 2) is never written. The unit's area 2 carries device-unique
  data, and the 2019 image's area 2 is all zeros.
- The Amonet chain writer clears the BOOT0 header first, so an interrupted install can
  re-enter BROM. It then writes expdb (Kaeru), then tee1 (Koboreru), then BOOT0 area 1,
  with sector 0 last. It reads back each write to verify it.

The lab OTA signing key pair is private material: keep a backup of it outside the
workspace, because a lost signing key cannot sign an update the installed public key
trusts. Rotation means generating a new pair (`python3 tools/workspace.py keygen`) and
letting the next build carry the new public key in its image; archive the old key so
builds signed with it stay re-signable while units still run an image that trusts it.

The live restore drill runs before Kaeru installation, while expdb still has its stock
contents. After Kaeru installation, the plan does not authorize a stock expdb restore. Any
later stock recovery needs a separately reviewed full-chain BROM procedure. Never restore
expdb alone.

The plan also requires a verified stock backup before the first write, readback
verification after every write, and separate approval before each hardware write or reboot
([the port plan](plan.md), "Safety and evidence rules").

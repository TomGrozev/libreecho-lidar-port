Amonet for the Echo Plus 2nd Gen (Lidar, MT8167), the boot chain LibreEcho pins for Lidar installs.

- `amonet-lidar-v1.0.2.zip`: 1386375 bytes, sha256 `1e0ed7133563a2cf9f769622c9e9728b736486e489c6ca844a4b659f33fc47f8`.
- Carries the Amazon-signed 2019 preloader, and Kaeru and Koboreru built from stock images, the way upstream Amonet ZIPs ship.
- Before it writes anything, Amonet checks the preloader's sha256 and the unit's live partition table.
- The Kaeru in this ZIP refuses fastboot flash and erase of `expdb` and the other boot-chain partitions unless critical unlock is set. Kaeru source: TomGrozev/kaeru tag `lidar-v1.0.2`.

Experimental: this chain has not yet run end to end on a unit. Supersedes v1.0.1.

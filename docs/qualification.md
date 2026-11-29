# Existing-pair acceptance

On November 29, 2026, the public `sparkwerx onboard --apply` command commissioned two physical NVIDIA DGX Sparks over the existing port 0 cable. Each GB10 had previously passed the local cuBLAS test with all 1,048,576 float results checked. The control workstation used separate Tailscale SSH logins. NCCL used both ConnectX-7 paths for the payload.

| Observation | Pilot | Sibling |
| --- | --- | --- |
| DGX OS | 7.5.0 | 7.6.0 |
| Kernel | 6.17.0-1031-nvidia | 7.0.0-1019-nvidia |
| NVIDIA driver | 580.173.02 | 580.178.04 |
| CUDA runtime and driver API | 13.0 | 13.0 |
| NCCL | 2.32.7 | 2.32.7 |
| Negotiated socket rate | 200 Gb/s | 200 Gb/s |
| Rank transport | NET/IB, RoCE v1, GID index 0 | NET/IB, RoCE v1, GID index 0 |
| Peer send / receive channels | 2 / 2 | 2 / 2 |
| First HCA TX / RX delta (bytes) | 18,007,208 / 18,006,836 | 18,006,836 / 18,007,208 |
| Second HCA TX / RX delta (bytes) | 18,005,356 / 18,005,504 | 18,005,504 / 18,005,356 |
| Eight timed 4 MiB all-reduces | 11.280 ms | 11.341 ms |

Both ranks verified every element of the reduced vector. Dividing the 32 MiB timed payload per rank by the slower rank's elapsed time gives **2.96 GB/s** application-level throughput for this short commissioning check. The per-HCA values are port-counter observations. The sibling had the vendor advisory mitigation `kho=off` active for its installed kernel. [NVIDIA advisory](https://forums.developer.nvidia.com/t/dgx-spark-update-advisory/383254)

The selected interfaces had no assigned IP addresses during the accepted run. The RoCE v2 queue pair could not reach its peer using the default link-local GID. Selecting their common layer-2 RoCE v1 mode and bounding the two ranks' buffers to fit the existing 8 MiB locked-memory limit let both ranks complete with ordinary user privileges. The settings apply only to the short-lived qualification workers.

The subsequent `onboard --plan` with reversed node order reported `Configuration plan: no-change` and a current receipt. The NCCL binaries were built against each Spark's factory CUDA 13.0.88 toolkit in separate user-owned venvs. This observation covers the existing fleet. Repeat the same sequence after the pilot's factory recovery to qualify the cold rejoin.

## After an ordinary pilot reboot

Tailscale SSH reconnected to the pilot with a new kernel boot ID. Its single-node plan verified the existing venv and reported zero changes. Its standalone GPU check verified all 1,048,576 floats. The first pair plan found no current receipt for the new boot.

At revision `528c313`, the Mac ran `nix run . -- onboard --apply` with both destinations. The ranks discovered matching RoCE v2 GIDs at index 3. Each rank reported two NET/IB send and two receive channels, with all 1,048,576 reduced values correct. The slower rank completed eight 4 MiB reductions in 3.098 ms, equivalent to 10.83 GB/s of timed payload per rank.

| Counter increase in bytes | Pilot TX / RX | Sibling TX / RX |
| --- | --- | --- |
| First HCA | 18,298,604 / 18,298,520 | 18,298,524 / 18,298,604 |
| Second HCA | 18,296,716 / 18,296,388 | 18,296,388 / 18,296,716 |

The flake's subsequent reversed-order plan verified both venvs, reported zero configuration changes and found a qualification receipt for the current boot. These short measurements describe the commissioning workload on the observed fabric configurations.

A later run in the same boot at revision `70a3b84` selected RoCE v1 at index 0. It again verified both ranks and both hardware paths, completing eight reductions in 3.136 ms on the slower rank. This revision binds each rank's receipt to a digest of its eligible GID mappings. The reversed-order plan reread those mappings and reported a current receipt and zero changes.

## One portable NCCL build on both Sparks

At revision `36126fa`, the workstation ran the public `./sparkwerx onboard --apply --runtime-bundle DIR` command against both physical Sparks using the existing fabric. Both Sparks installed NCCL 2.32.7. Each `libnccl.so.2` matched the selected bundle's library SHA-256, `bd7688f7042ce0938fc3a67d41678e0e37e27365a8ac0fdd2ae9608373669956`.

Both ranks completed eight 4 MiB all-reduces over RoCE v1 at GID index 0. Each rank verified all 1,048,576 float results and reported two send channels and two receive channels over `NET/IB`. Both physical HCAs carried traffic. The table sums their byte-counter increases on each rank.

| Rank | Transmitted bytes | Received bytes |
| --- | ---: | ---: |
| 0 | 36,012,860 | 36,012,932 |
| 1 | 36,012,936 | 36,012,860 |

The subsequent read-only plan selected the same bundle and reversed the two destinations. It reported `Configuration plan: no-change` and `Qualification record for this boot and setup: present`. This run qualifies workstation deployment to an existing pair. Fresh on-box setup remains a separate hardware qualification. [Runtime bundle procedure](cluster-onboarding.md#select-a-portable-nccl-runtime)

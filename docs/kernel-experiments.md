# CachyOS and an experimental GB10 kernel

Schedule the first fleet trial after automated pair commissioning, the pilot's successful factory recovery and rejoin, and a repeatable stock workload. Use the corresponding local or distributed workload result as the control. [Delivery sequence](../README.md#proposed-delivery-sequence)

## Feasibility on November 29, 2026

The official CachyOS `linux-cachyos` recipe at `25259ce` declares version 7.3.6, package release 3, and x86_64 as its architecture. The project's ARM64 distribution request is open. We found no published official CachyOS ARM64 kernel for a DGX Spark. Recheck the package architecture, release channel, and GB10 support before choosing a candidate. [Exact package metadata](https://github.com/CachyOS/linux-cachyos/blob/25259ced6c7c8c68796d2a47d98cafb96ccdd603/linux-cachyos/.SRCINFO) · [ARM64 tracking issue](https://github.com/CachyOS/distribution/issues/506)

Read-only inspection of the running systems found:

| Host | Running kernel | Source package reported by the installed kernel modules |
| --- | --- | --- |
| the pilot | `6.17.0-1031-nvidia` | `linux-nvidia-6.17` at `6.17.0-1031.31` |
| the sibling | `7.0.0-1019-nvidia` | `linux-nvidia-7.0` at `7.0.0-1019.19~24.04.2` |

Both reported Secure Boot enabled, 4 KiB pages, a 1000 Hz kernel tick, dynamic preemption, BPF syscall support, BTF debug information and `CONFIG_SCHED_CLASS_EXT=y`. Both reported `disabled` in `/sys/kernel/sched_ext/state`. Availability of the kernel interface is established. Loading a particular scheduler under either host's security policy and kernel ABI remains to be tested.

## First experiment on the factory kernel

Use the pilot as its own control. Record the stock result, build a pinned ARM64 sched-ext scheduler from upstream, check its BPF compatibility with the running kernel, and trial it for a fixed workload. One candidate to evaluate is `scx_lavd`, which CachyOS documents. Compare stock, candidate, then stock again on the same OS, driver, power settings and workload. Verify the reported scheduler during each run and the return to the factory scheduler at the end. Use a time-limited session with a local recovery route. Capture p95/p99 interactive latency during a CPU build and total build time. Add GPU throughput and tail latency under CPU contention when a repeatable GPU workload is available. Report variance, regressions, and neutral results alongside gains. [CachyOS scheduler guide](https://wiki.cachyos.org/configuration/sched-ext/) · [Linux sched-ext documentation](https://docs.kernel.org/scheduler/sched-ext.html) · [Upstream schedulers](https://github.com/sched-ext/scx)

## Longer-term ARM64 build

1. **Reproduce the vendor baseline.** After choosing a qualified DGX OS release, retrieve its exact Canonical/NVIDIA kernel source and packaging. Pin the toolchain, source manifests, firmware/module compatibility and configuration with Nix. Build the kernel image, headers and modules as distinct installable ARM64 artifacts. Boot and validate the unmodified rebuild with a distinct package release before attributing any changes to tuning.
2. **Review the CachyOS changes by purpose.** Inventory their scheduler, preemption, memory, I/O, and compiler changes against the chosen vendor tree. Record what the Spark already enables, what is specific to x86, what is portable, and what the GB10 workload might benefit from. Start with one testable hypothesis per configuration fragment or patch. Examples include task placement on the heterogeneous ARM cores under CPU/GPU contention, and latency during model loading under memory pressure. Record the outcome and keep only changes with a repeatable benefit and acceptable tradeoffs. Apply the [patch lifecycle](dependencies.md#carrying-and-retiring-patches) to upstream imports and locally developed improvements.
3. **Boot as an opt-in pilot.** Give each experimental kernel its own release, module directory, initramfs, and signed boot artifacts. Verify that the running NVIDIA GPU modules match the kernel ABI and the vendor userspace. Keep Secure Boot enabled and signing keys outside Git and the Nix store. Use a one-time boot selection, retain the known-good vendor entry and verify console fallback on the pilot. A one-time entry still needs a reset or power cycle if the machine hangs before userspace. [NVIDIA kernel repair guidance](https://docs.nvidia.com/dgx/dgx-spark/boot-repair.html)
4. **Qualify the hardware path.** Check local boot and reboot, NVMe, Tailscale SSH, GPU unified memory and CUDA containers. With the cable installed, establish stock-to-stock ConnectX-7/RDMA and NCCL all-reduce correctness and bandwidth before comparing an experimental kernel. NVIDIA previously issued a multi-node advisory for the sibling's kernel version and later announced a mitigation rollout. Record the actual package state and hardware measurement on the comparison run. Extend the trial to the sibling after the pilot can recover and the results justify it. [NVIDIA update advisory](https://forums.developer.nvidia.com/t/dgx-spark-update-advisory/383254) · [Spark NCCL playbook](https://build.nvidia.com/spark/nccl)

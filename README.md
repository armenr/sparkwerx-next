# SparkWerx

SparkWerx currently provides a read-only preview for one NVIDIA DGX Spark or a pair. You can inspect both machines before connecting the cable. Start with the [onboarding guide](docs/cluster-onboarding.md).

The planned provisioning workflow uses the same per-node setup for every Spark. A standalone owner can finish with local GPU and reboot checks. Adding a second Spark extends that installation with a direct link and a distributed GPU check. Either member can later be recovered using the same release. The [deployment lifecycle](docs/delivery-proposal.md#deployment-lifecycle) defines what each transition must preserve.

## Current work

The selected delivery is [issue #1](https://github.com/armenr/sparkwerx-next/issues/1). The read-only preview has run on one Spark and on a pair. A single cable in port 0 negotiated 200 Gb/s. Interface-bound IPv6 pings succeeded in both directions on both PCI paths. Distributed GPU throughput and cold recovery remain unverified.

Commissioning is paused by the owner. On resume, compare live and persistent settings to produce a per-endpoint change plan. The [first work package](docs/delivery-proposal.md#first-work-package) defines the evidence needed for that step. A physical factory reset requires separate owner approval after the existing pair passes.

Use the public [legacy repository](https://github.com/armenr/sparkwerx) for historical evidence. Its [graphics branch](https://github.com/armenr/sparkwerx/pull/7) and [separate workstation trial](https://github.com/armenr/sparkwerx/pull/8) have evidence beyond its default branch. The workstation trial used a different machine. Neither draft defines the desired state of these two nodes.

After cluster commissioning and the pilot recovery rehearsal, a repeatable stock workload can support comparisons with a CachyOS-style scheduler or a custom GB10 kernel. See the [kernel experiment and hardware evidence](docs/kernel-experiments.md).

## Proposed ownership

| Layer | Proposed owner and boundary |
| --- | --- |
| Factory substrate | NVIDIA recovery image and supported OTA path own DGX OS, firmware, drivers, CUDA, Docker, Container Toolkit, and ConnectX support. Evaluate NVIDIA's first-boot cloud-init for the minimum needed to regain management after a wipe. |
| Management access | Tailscale SSH over the ordinary management network. Inventory the actual local account and access policy per node. Preserve a console and recovery route while qualifying changes. |
| Reproducible tools | One ARM64 Nix flake with a committed lockfile, a development shell, shared roles, and small per-host declarations. Use standalone Home Manager for user packages. Add System Manager only for a named host-level responsibility with tested undo. Check each selected tool's official release channel and build the selected release using the [dependency and patch policy](docs/dependencies.md). |
| Experimental kernel | NVIDIA's kernel is the production baseline and recovery boot. A separate opt-in SparkWerx build can carry measured ARM64 changes and gets its own version, module set and boot entry. |
| Host transactions | One operator shared by the interactive wizard and automation. Serialize changes per host, persist progress and recovery ownership, verify any active guard on resume, and make repeated application of an accepted release a no-op. |
| Cluster networking | Use NVIDIA's two-Spark, single-cable ConnectX-7 Ethernet layout. Discover NICs and ports, preview the configuration, and use one owner per network setting. Keep management reachable during changes. |
| Workloads | Qualify the cluster with a small distributed test before introducing a serving platform. Record exact ARM64 image digests, model revisions, launch settings, and storage when a workload is selected. |

## Proposed delivery sequence

1. **Inspect the current pair from the Mac.** Use one onboarding command with the two Tailscale logins. Capture the uncabled baseline, explain any missing prerequisites, and guide the operator to the matching ports. The preview must work with no Nix on either Spark.
2. **Commission the direct link before either wipe.** Detect the interfaces, preview and apply the smallest compatible network changes for each host, keep Tailscale access, and resume after a disconnect. Use the existing accounts. NVIDIA's manual helper assumes a common Unix username and also changes SSH and Docker group membership. Reconcile these differences explicitly before adopting a helper. [NVIDIA setup prerequisites and effects](https://build.nvidia.com/spark/connect-multiple-sparks/advance)
3. **Accept automated clustering.** Starting from the public workflow, demonstrate a correct two-rank NCCL all-reduce with one GPU per node. Record transport diagnostics and traffic on the intended ConnectX-7 interfaces. Re-run onboarding and verify it proposes no configuration changes. Save the source revision, per-node software versions, and sanitized evidence.
4. **Rehearse recovery immediately afterward.** Once the candidate can also handle a clean pilot, retain the selected evidence and obtain authorization for the physical wipe. Use the [factory recovery runbook](docs/factory-recovery.md) on the pilot. From first boot, regain management access, use the same release to rejoin the existing the sibling, and repeat the collective and no-change check. Exercise install, interrupted retries and rollback in disposable ARM64 Linux before the corresponding host action.
5. **Qualify workloads and optimize.** Run one useful workload and measure the difference between one and two nodes. Use the results to select performance experiments. Nix release freshness and patch retirement apply throughout whenever SparkWerx takes ownership of a dependency.

## Onboarding for one or two nodes

The canonical command is `./sparkwerx onboard --plan` followed by one or two `USER@PEER` destinations. A standalone plan needs one working login and one Spark. The two-node plan also inspects the proposed direct link. The node inventory is independent of the connection layout so future topologies can reuse the per-node checks. Three or more nodes are outside the current CLI contract.

The finished wizard should discover candidate peers, request host/account selections once, retain that mapping locally, and resume from observed state. A standalone installation ends with the local GPU check. Adding a second Spark should reuse the first node's accepted setup. The following pair-specific steps add the cable and distributed verification.

1. Select two Tailscale peers and their Unix accounts. Verify distinct machines, actual SSH access, ordinary LAN reachability as required by the NVIDIA playbook, compatible factory releases and a usable GPU on each node. Capture the initial NIC inventory. Report precisely which prerequisite is missing.
2. Show the exact wiring checkpoint. With both machines ready and the supported cable identified, connect **port 0 to port 0**, the QSFP port nearest the ordinary Ethernet jack on each Spark. NVIDIA also supports port 1 to port 1. Wait for hardware discovery and verify the negotiated link on both ends.
3. Map the detected interfaces to the physical connection. Check for subnet and route conflicts, preview exactly which interfaces, addresses, MTU and persistent settings will change, and detect an existing NVIDIA Sync or manual setup. Preserve a working configuration when it already matches. Recovery must work over the management network.
4. Verify direct interface reachability and RDMA devices. Run a two-rank NCCL all-reduce on the two GPUs, confirm result correctness, and verify the selected fabric using NCCL transport diagnostics and NIC traffic counters. Save message sizes, topology, negotiated rate, measured bandwidth and software revisions. A Tailscale ping alone cannot qualify the data path.
5. Prove resume after a disconnect and a no-op rerun. Give the operator a short report identifying the nodes, stage, evidence, remaining action and recovery route.

Use NVIDIA's [Spark cabling guide](https://build.nvidia.com/spark/connect-multiple-sparks/cable-devices), [manual network setup](https://build.nvidia.com/spark/connect-multiple-sparks/advance), [NCCL playbook](https://build.nvidia.com/spark/nccl), [release notes](https://docs.nvidia.com/dgx/dgx-spark/release-notes.html) and [system recovery guide](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html).

## Toolchain candidates

Apply the [upstream freshness and patch policy](docs/dependencies.md) at each selection, update review and release qualification. A deployment uses the accepted immutable pins.

On November 29 the official [Nix download](https://nixos.org/download/) listed 2.36.0, the [NixOS installer](https://github.com/NixOS/nix-installer/releases/tag/2.35.4) listed 2.35.4, and [Tailscale](https://github.com/tailscale/tailscale/releases/tag/v1.104.7) listed 1.104.7. Nixpkgs has a [26.11 branch](https://github.com/NixOS/nixpkgs/tree/nixos-26.11). The newest matching published release branches I found across Nixpkgs, [Home Manager](https://github.com/nix-community/home-manager/tree/release-26.05) and [System Manager](https://github.com/numtide/system-manager/tree/release-26.05) were 26.05. These are candidates to qualify. Resolve the newest compatible set again when writing the lockfile. Check the vendor recovery image and OTA for the actual hardware at qualification time. Record the installed version and the recovery image version separately.

## Collaboration

The [team and delivery plan](docs/delivery-proposal.md) maps milestones, peer responsibilities and documentation handoffs.

Both agent discovery paths point to one Git submodule pinned to a reviewed private Elev8 SKILLS revision. A contributor with repository access can initialize it from a fresh clone:

```sh
git submodule update --init -- .vendor/elev8-skills
```

The four skills are `manage-work-spine`, `reflect-workstream`, `review-responsibilities` and `review-work`. Product provisioning should work from a normal clone independently of access to the skills repository.

This rewrite owns its work on GitHub. Issues define deliverables and acceptance. The personal Project tracks workflow status. Supporting PRs use a standalone `Work-IDs: #1` declaration with the appropriate local issue numbers. Git holds the technical reasoning and recovery instructions. See [the local work-spine contract](AGENTS.md#work-spine), [the delivery issue](https://github.com/armenr/sparkwerx-next/issues/1) and [the personal Project](https://github.com/users/armenr/projects/6).

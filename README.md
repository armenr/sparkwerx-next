# SparkWerx

SparkWerx sets up NVIDIA DGX Sparks and administers them as a fleet. Its intended first-run experience starts with a clone **on the Spark**. The owner chooses a standalone installation, the first member of a new cluster, or an additional member of an existing cluster. The wizard should install or adopt the managed baseline, guide Tailscale enrollment, and verify the chosen role. This local wizard is in design. [Operator journeys](docs/operator-journeys.md) · [Managed software inventory](docs/software-inventory.md)

**Remote fleet administration is also supported.** From a checkout on your Mac or Linux workstation, use Nix and your existing Tailscale login. The following workflow is implemented and hardware-tested. Supply one destination for a standalone Spark or both destinations for a pair. [Onboarding guide](docs/cluster-onboarding.md)

```sh
nix run . -- onboard --plan alice@spark-a bob@spark-b
nix run . -- onboard --apply alice@spark-a bob@spark-b
nix run . -- onboard --plan alice@spark-a bob@spark-b
```

A standalone Spark uses its factory CUDA and cuBLAS installation for the local GPU check. Adding a sibling reuses the same per-node setup and adds a two-rank NCCL all-reduce over the existing ConnectX-7 link. Persistent IPv4 configuration is a separate opt-in. [Deployment lifecycle](docs/delivery-proposal.md#deployment-lifecycle)

## Current work

The v1 local baseline uses the factory graphical desktop for all three DGX roles. The selected assistant applications are Codex CLI, ChatGPT desktop, Claude Code and Claude Desktop. Headless mode and accelerated headless remote desktop follow v1. [Effective inventory and upstream policy](docs/software-inventory.md#selected-for-v1)

Both GB10s passed the standalone check and an eight-iteration NCCL 2.32.7 all-reduce over one cable. Both ranks verified 1,048,576 values, and both ConnectX-7 paths carried traffic. The onboarding plan found zero changes when rerun in reverse node order. [Physical commissioning evidence](docs/qualification.md)

The pilot also passed an ordinary reboot, a fresh standalone GPU test and a second distributed run driven by the locked flake. The remaining physical milestone is factory recovery and rejoining the surviving sibling from the same release. Recovery requires the owner's explicit authorization for the selected machine. [Selected delivery, issue #1](https://github.com/armenr/sparkwerx-next/issues/1) · [Recovery guide](docs/factory-recovery.md)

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
4. **Rehearse recovery immediately afterward.** Retain the pre-wipe evidence and obtain authorization for the physical wipe. From first boot, regain management access, use the same release to rejoin the surviving sibling, and repeat the collective and no-change check. Exercise install, interrupted retries and rollback in disposable ARM64 Linux before the corresponding host action. [Factory recovery runbook](docs/factory-recovery.md)
5. **Qualify workloads and optimize.** Run one useful workload and measure the difference between one and two nodes. Use the results to select performance experiments. Nix release freshness and patch retirement apply throughout whenever SparkWerx takes ownership of a dependency.

## Onboarding for one or two nodes

Use one or two `USER@PEER` destinations with each command. The plan checks the requested Unix logins, hardware and pinned user environments. With two destinations it also identifies the two PCI paths behind the selected QSFP socket. Port 0, nearest the ordinary Ethernet jack, is the default at both ends.

| Task | Commands and pass criteria |
| --- | --- |
| Commission one Spark | Run `onboard --plan`, `onboard --apply`, then `qualify` for that node. After an operator reboot, reconnect and repeat the local GPU check and plan. Expect verified cuBLAS results and `Configuration plan: no-change`. |
| Commission the pair | Cable the same socket at both ends. Run the pair plan, then pair apply. Apply checks both user environments and runs the collective on the existing fabric. After success, rerun the plan for the combined no-change result and a current qualification receipt. |
| Recheck an existing link | Run `qualify` with both destinations for a fresh GPU job. Use the output to record the software versions, negotiated rate, message size, elapsed time, channel evidence and interface counter deltas. |
| Manage persistent IPv4 | Select `--managed-ipv4` explicitly, inspect the per-endpoint diff, then apply the requested configuration. Qualify the pair separately on that profile. |

The [operator guide](docs/cluster-onboarding.md) gives the commands, cable checkpoint and checks before and after reboot.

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

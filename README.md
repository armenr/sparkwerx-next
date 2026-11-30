# SparkWerx

SparkWerx sets up a standalone NVIDIA DGX Spark or a directly connected pair. At NVIDIA first boot, create the local administrator account `sparkle` and give each Spark a distinct hostname. Sign in as that user, clone this repository **on the Spark**, and run the wizard. Existing installations can use their current operator account.

```sh
git clone https://github.com/armenr/sparkwerx-next.git
cd sparkwerx-next
git checkout --detach 20946b95da069f3bf92dc410273d61fb048c17c0
./sparkwerx
```

The checkout above selects the integrated commissioning revision tested on the recovered pair. Choose **standalone**, **first cluster member**, or **join an existing cluster**. You can preview a role without applying changes, for example with `./sparkwerx setup --plan --role standalone`. Use `--cluster-only` to reproduce the qualified cluster scope. The first member gives you the cluster handoff. Run `./sparkwerx management handoff` at its console to obtain its private login. On an authorized workstation, `./sparkwerx management verify` checks the actual remote account and device against the console values. A joint GPU test verifies the cable before SparkWerx records the pair. [Operator journeys](docs/operator-journeys.md) · [Managed software inventory](docs/software-inventory.md)

**Remote fleet administration is also supported.** From a checkout on your Mac or Linux workstation, use Nix and your existing Tailscale login. The following workflow is implemented and hardware-tested. Supply one destination for a standalone Spark or both destinations for a pair. [Onboarding guide](docs/cluster-onboarding.md)

```sh
nix run . -- onboard --plan alice@spark-a bob@spark-b
nix run . -- onboard --apply alice@spark-a bob@spark-b
nix run . -- onboard --plan alice@spark-a bob@spark-b
```

A standalone Spark uses its factory CUDA and cuBLAS installation for the local GPU check. Adding a sibling reuses the same per-node setup and adds a two-rank NCCL all-reduce over the existing ConnectX-7 link. Persistent IPv4 configuration is a separate opt-in. [Deployment lifecycle](docs/delivery-proposal.md#deployment-lifecycle)

## Current work

The pilot streams its desktop over Tailscale with Sunshine and Moonlight. With the optional Moonlight presets enabled, open the paired Spark and choose **Desktop** to sign in through GDM. After signing in to Noctalia, choose **MacBook Desktop** for a separate 2560×1600 workspace or **Desktop** for the attached monitor. The owner verified the MacBook layout and input while HDMI kept its 3840×1080 mode at 120 Hz. The pilot encoded HEVC on GB10 and the Mac decoded it in hardware. Audible playback and longer-session reconnect reliability remain open. [Attached streaming](docs/attached-stream.md) · [Laptop display setup](docs/attached-stream.md#fit-a-laptop-display) · [Pilot delivery](https://github.com/armenr/sparkwerx-next/issues/16)

The recovered pilot completed full setup at `67afd9d`. Both assistants opened in stock GNOME. With NVIDIA modesetting enabled for one boot, factory GDM offered Hyprland and Noctalia and the owner signed into both. The corrected flake at `d381d01` took the owner through the Noctalia greeter into the full desktop with working Files. The trial returned to factory GDM after ten minutes. [Attached-console results](docs/qualification.md#attached-console-on-november-30)

The next milestone is a repeatable setup from one checkout. This staging branch combines the cluster diagnostics, firmware observations, configurable sudo policy and graphics fixes. Two checks can proceed independently. On a disposable system, exercise a reversible NVIDIA modesetting choice for the node wizard and compare direct-link network profiles across IP configuration retries. On the current pilot boot, the remaining console visit covers the corrected Hyprland session, an actual file chooser and screencast, lock/unlock, and stock Ubuntu on Xorg through the temporary greeter followed by GNOME through GDM. [Graphical baseline](https://github.com/armenr/sparkwerx-next/issues/3) · [Direct-link reliability](https://github.com/armenr/sparkwerx-next/issues/15) · [Firmware acceptance](https://github.com/armenr/sparkwerx-next/issues/8)

The v1 baseline starts on a factory-fresh Spark after NVIDIA first boot. Preserve factory GNOME and its settings, add Hyprland and Noctalia login choices, and manage the selected CLI and desktop applications through Nix. First-run setup and periodic maintenance check vendor firmware. [Graphical v1 acceptance](https://github.com/armenr/sparkwerx-next/issues/3) · [Effective inventory](docs/software-inventory.md#selected-for-v1) · [Post-v1 headless mode](https://github.com/armenr/sparkwerx-next/issues/7)

Both GB10s passed the standalone check and an eight-iteration NCCL 2.32.7 all-reduce over one cable. Both ranks verified 1,048,576 values, and both ConnectX-7 paths carried traffic. The onboarding plan found zero changes when rerun in reverse node order. [Physical commissioning evidence](docs/qualification.md)

The physical cluster-only rehearsal passed. The on-box wizard commissioned a standalone pilot, promoted it to first member and joined the sibling. After USB factory recovery, the pilot rejoined the original cluster under its new account. It rebooted again, reconnected over Tailscale and passed a fresh two-GPU test while the sibling stayed up. Both nodes recorded matching proof and the repeat join plan reported no changes. The integrated delivery at `eb83947` repeated the collective and verified the same outcome. [Physical measurements](docs/qualification.md#physical-cold-rejoin-and-pilot-reboot)

The [consolidation record](docs/consolidation.md) covers the useful baseline and graphics work from the earlier implementation. New ports, operator instructions, and acceptance evidence are maintained here. The separate workstation branch remains parked. [Consolidation issue](https://github.com/armenr/sparkwerx-next/issues/3)

After cluster commissioning and the pilot recovery rehearsal, a repeatable stock workload can support comparisons with a CachyOS-style scheduler or a custom GB10 kernel. See the [kernel experiment and hardware evidence](docs/kernel-experiments.md).

## What SparkWerx manages

| Layer | Owner and boundary |
| --- | --- |
| Factory substrate | NVIDIA recovery image and supported OTA path own DGX OS, firmware, drivers, CUDA, Docker, Container Toolkit, and ConnectX support. Evaluate NVIDIA's first-boot cloud-init for the minimum needed to regain management after a wipe. |
| Management access | Tailscale SSH over the ordinary management network. Inventory the actual local account and access policy per node. Preserve a console and recovery route while qualifying changes. |
| Reproducible tools | One ARM64 Nix flake with a committed lockfile, a development shell, shared roles, and small per-host declarations. Use standalone Home Manager for user packages. Add System Manager only for a named host-level responsibility with tested undo. Check each selected tool's official release channel and build the selected release using the [dependency and patch policy](docs/dependencies.md). |
| Experimental kernel | NVIDIA's kernel is the production baseline and recovery boot. A separate opt-in SparkWerx build can carry measured ARM64 changes and gets its own version, module set and boot entry. |
| Host transactions | One operator shared by the interactive wizard and automation. Serialize changes per host, persist progress and recovery ownership, verify any active guard on resume, and make repeated application of an accepted release a no-op. |
| Cluster networking | Use NVIDIA's two-Spark, single-cable ConnectX-7 Ethernet layout. Discover NICs and ports, preview the configuration, and use one owner per network setting. Keep management reachable during changes. |
| Workloads | Qualify the cluster with a small distributed test before introducing a serving platform. Record exact ARM64 image digests, model revisions, launch settings, and storage when a workload is selected. |

## Release acceptance

1. Exercise clone-on-DGX setup with factory Python and an ordinary account. Check firmware, provision Nix and the user environment, guide Tailscale enrollment, verify the GPU, and repeat for an empty plan.
2. Start a first member without a sibling. From an additional member, identify the cluster, verify the direct cable and prove a two-rank NCCL all-reduce using numerical results, transport diagnostics and interface counters. Recheck remote fleet administration on the same release.
3. Present the existing pair’s acceptance evidence. With explicit owner approval, factory-recover only the pilot, rejoin it to the surviving sibling and repeat the checks using the same release. [Factory recovery](docs/factory-recovery.md)
4. Qualify the graphical sessions, applications, greeter recovery and firmware maintenance for v1. Headless streaming follows v1. Kernel and scheduler experiments follow repeatable stock workload measurements.

## Administering one or two nodes remotely

Use one or two `USER@PEER` destinations with each command. The plan checks the requested Unix logins, hardware and pinned user environments. With two destinations it also identifies the two PCI paths behind the selected QSFP socket. Port 0, nearest the ordinary Ethernet jack, is the default at both ends.

| Task | Commands and pass criteria |
| --- | --- |
| Commission one Spark | Run `onboard --plan`, `onboard --apply`, then `qualify` for that node. After an operator reboot, reconnect and repeat the local GPU check and plan. Expect verified cuBLAS results and `Configuration plan: no-change`. |
| Commission the pair | Cable the same socket at both ends. Run the pair plan, then pair apply. Apply checks both user environments and runs the collective on the existing fabric. After success, rerun the plan for the combined no-change result and a current qualification receipt. |
| Recheck an existing link | Run `qualify` with both destinations for a fresh GPU job. Use the output to record the software versions, negotiated rate, message size, elapsed time, channel evidence and interface counter deltas. |
| Manage persistent IPv4 | Select `--managed-ipv4` explicitly, inspect the per-endpoint diff, then apply the requested configuration. Qualify the pair separately on that profile. |

The [operator guide](docs/cluster-onboarding.md) gives the commands, cable checkpoint and checks before and after reboot.

Use NVIDIA's [Spark cabling guide](https://build.nvidia.com/spark/connect-multiple-sparks/cable-devices), [manual network setup](https://build.nvidia.com/spark/connect-multiple-sparks/advance), [NCCL playbook](https://build.nvidia.com/spark/nccl), [release notes](https://docs.nvidia.com/dgx/dgx-spark/release-notes.html) and [system recovery guide](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html).

## Dependency selection

Apply the [upstream freshness and patch policy](docs/dependencies.md) at each selection, update review and release qualification. A deployment uses the accepted immutable pins.

Use `nix run . -- audit` to compare release selections and tracked flake refs with their upstream publishers. Use `--offline` to inspect the checked-out pins or `--json` for automation. [Dependency policy](docs/dependencies.md)

The flake locks the Nixpkgs package set and the Home Manager revision for user environments. The optional System Manager profile has its own compatible input. The installer, assistant applications and desktop sessions carry separate upstream release selections. The audit reports changes to signed ARM64 artifacts, newer releases and movements of intentionally pinned development branches. [Dependency selection and exceptions](docs/dependencies.md) · [Optional system generations](docs/system-generations.md)

## Collaboration

The team and delivery plan maps milestones, peer responsibilities and documentation handoffs. The development guide covers the locked toolchain, checks and release process. [Delivery plan](docs/delivery-proposal.md) · [Development guide](docs/development.md)

Both agent discovery paths point to one Git submodule pinned to a reviewed private Elev8 SKILLS revision. A contributor with repository access can initialize it from a fresh clone:

```sh
git submodule update --init -- .vendor/elev8-skills
```

The four skills are `manage-work-spine`, `reflect-workstream`, `review-responsibilities` and `review-work`. Product provisioning should work from a normal clone independently of access to the skills repository.

This rewrite owns its work on GitHub. Issues define deliverables and acceptance. The personal Project tracks workflow status. Supporting PRs use a standalone `Work-IDs: #1` declaration with the appropriate local issue numbers. Git holds the technical reasoning and recovery instructions. See [the local work-spine contract](AGENTS.md#work-spine), [the delivery issue](https://github.com/armenr/sparkwerx-next/issues/1) and [the personal Project](https://github.com/users/armenr/projects/6).

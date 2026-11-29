---
name: dgx-spark-ops
description: Operate or audit this SparkWerx release on NVIDIA DGX Sparks, including upstream pins, physical GPU and fabric acceptance, and recovery of a single member.
---

# DGX Spark operations

Start with the [current delivery](../../../README.md#current-work) and the [repository ownership contract](../../../AGENTS.md). Identify the physical node through the operator's actual management login. A login name, a tailnet peer alias and the hostname reported by DGX OS can all differ.

| Task | Procedure |
| --- | --- |
| Audit pins | Run `nix run . -- audit` from the selected checkout. Use `--offline` for a pin inventory. Compare reported upstream changes with the ARM64 artifact, Nix recipe and patch removal conditions in the [dependency policy](../../../docs/dependencies.md). |
| Commission a host or pair | Use the same [onboarding operator](../../../docs/cluster-onboarding.md) for plan and apply. A standalone installation qualifies locally. A pair also needs a correct distributed result, matching transport and per-interface traffic, and an empty rerun with a current receipt. |
| Investigate a regression | Start with the [hardware evidence](../../../docs/qualification.md). Check the current boot, discovered RoCE mode and both rails. Record workload size and elapsed time when reporting throughput. |
| Recover a member | Use the pinned release and the [physical recovery guide](../../../docs/factory-recovery.md). Keep the sibling as the reference. Verify the recovered member's new access and the fresh collective before reporting a rejoin. |

DGX OS owns the factory driver, toolkit and firmware. The flake pins the operator and user-space release. Keep machine identities, enrollment state and credentials in the operator's private environment. Preserve the old profile and verify the selected generation when changing a managed role. Historical success on a different boot or machine is evidence for planning a trial.

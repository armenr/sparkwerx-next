# Delivering SparkWerx as a team

**Delivery direction, November 29, 2026.** Commission the two existing Sparks automatically from a clean workstation checkout, using the same per-node setup a standalone owner would run. The operator should be able to interrupt setup, recover and repeat it using the published guide.

## Product milestones

The [fleet delivery sequence](../README.md#proposed-delivery-sequence) orders the physical trials. The first automated cluster run tests whether SparkWerx can adopt two modified installations. The immediate wipe and rejoin of the pilot tests whether that result depended on manual setup. Exercise interruption and rollback in disposable ARM64 Linux before the corresponding physical trial. Once the recovery result is repeatable, compare a representative workload on one and two Sparks and use the measured bottleneck to guide tuning.

## First work package

**Decision, November 29, 2026.** Start with a read-only change plan for the existing pair. The initial source review examined the pre-public preview and its 17 previously passing tests. A subsequent cabled trial established carrier and IPv6 connectivity on both paths. Distributed GPU qualification and cold recovery remain open. [CLI and pair planner](../sparkwerx) · [Remote probe](../lib/inspect_spark.py) · [Public-command fixtures](../tests/test_onboard_plan.py)

| Responsibility | Finding from the source | Implementation decision |
| --- | --- | --- |
| Inspect a node | Both CLI spellings call the same SSH inspection. The shipped probe reads local device and OS facts and queries the GPU. Its port filter can skip an unidentifiable interface. | Keep one probe and report which physical endpoints it could identify. A standalone preview continues to work independently of fabric evidence. |
| Decide which link was seen | The probe discards the physical-port label. The report prints names and speeds, then gives the pair planner only carrier values. A down port 1 on each node can produce `disconnected` even if port 0 was unobservable. | Give the planner and the report the same structured observations. Retain the QSFP port, both PCI paths, Ethernet and RoCE names, carrier, speed and missing evidence. An unseen selected port yields an unknown result. |
| Decide what to change | A successful preview means the machines were inspected. It has no model of the effective addresses, MTU, routes or persistent settings. The SSH test double compiles the probe and normally supplies prepared JSON. Separate tests exercise the actual identity and interface filters. | One planner compares the observed and desired endpoints. The wizard displays its plan and a later apply operation consumes it after rechecking its inputs. A proposed edit, an empty change set and insufficient evidence must give distinct results. |

**Start in parallel.** The fabric peer owns the probe observations. The operator peer owns their interpretation in the planner and CLI. The qualification peer feeds a partial inventory through the shipped probe and public command, covering a hidden port 0, two PCI paths behind one socket, and reversed node order. The docs peer checks the operator instructions against that command. Once the cable is seated in port 0 on both Sparks, compare the read-only observations with the uncabled baseline. If discovery is asymmetric, use the OS interface and RoCE mapping to locate the discrepancy before assigning addresses. [NVIDIA port mapping](https://docs.nvidia.com/dgx/dgx-spark/spark-clustering.html#full-correspondence-table)

**First deliverable.** From the Mac, the operator can see which existing settings to reuse and an exact configuration diff for each endpoint, or the observation needed to produce one. Compare live state with effective persistent configuration, including settings managed by NVIDIA Sync or by hand. Show the two paths across the one cable, check subnet overlap and the management route, and keep private inventory local. Exercise an already configured pair, a partly configured pair and conflicting or unreadable settings. Reversing the arguments must preserve endpoint assignments.

**Vendor reuse.** NVIDIA Sync's desktop Cluster Assistant supports the two different Unix accounts and checks for an existing compatible configuration. Use its guided workflow as the reference and recognize its configuration on either node. Compatibility with the pilot's recorded DGX OS 7.5.0 still needs verification. The manual helper in NVIDIA’s playbook requires a common username, assigns addresses by input order and changes inter-node SSH and Docker group membership. Reuse applicable network checks and keep one writer per setting. [Cluster Assistant](https://docs.nvidia.com/sync/0.148.0/cluster-assistant.html#verify-user-details) · [Sync configuration inspection](https://docs.nvidia.com/sync/0.148.0/cluster-network-inspection.html) · [Manual procedure](https://build.nvidia.com/spark/connect-multiple-sparks/advance) · [Reviewed helper source](https://github.com/eugr/spark-vllm-docker/blob/56c1c3ab150fa0dd1baaa9d4cf278b1ab69f6704/setup-cluster.py#L487-L511)

**Then commission and recover.** Rehearse applying the reviewed diff, connection loss after the first endpoint, resume and rollback on disposable Linux. Qualify the stock software on the actual pair, including the installed mitigation state on the sibling running `7.0.0-1019-nvidia`. Prove a correct two-rank NCCL all-reduce over the direct link using transport diagnostics and counter changes, then rerun for an empty plan. If both endpoints already match, record adoption and verification separately from a run that installed settings. With the owner's wipe approval, recover the pilot, rejoin it to the configured sibling from the same release and repeat the checks. [NVIDIA multi-node advisory and mitigation update](https://forums.developer.nvidia.com/t/dgx-spark-update-advisory/383254) · [Recovery runbook](factory-recovery.md)

## Deployment lifecycle

**Commissioning decision, November 29, 2026.** The physical pair passed before and after an ordinary pilot reboot. The selected mode changed from layer-2 RoCE v1 to RoCE v2 after reboot. Keep mode discovery and verification with the worker that actually runs the collective. A no-change plan describes configuration; the boot-specific receipt and fresh numerical check describe qualification. The next physical experiment is a cold rejoin with the same release and the sibling as a reference. Kernel and serving experiments follow that comparison. [Hardware evidence](qualification.md)

The flake owns the workstation operator and release manifest. The remote installer owns venv activation. A clean Spark uses its vendor CUDA toolchain to build from the manifest. Qualify the native ARM64 Nix package with its closure separately before selecting it for a deployment. Reuse the same manifest and onboarding entry point across all four scenarios below.

The public preview supports one Spark or one direct pair today. Use these scenarios to design and qualify the provisioning work that follows.

| Starting point | Behavior to qualify through the public workflow |
| --- | --- |
| One Spark | Install the selected release on that node. Run a local GPU job, reconnect after reboot, and show an empty change plan on rerun. All three checks work without a peer or a cable. |
| Two existing Sparks | Inspect both accounts and existing settings, show the changes by endpoint, and configure the direct link. A correct two-rank all-reduce, transport diagnostics and interface counters establish that both GPUs used the intended link. Repeat onboarding and verify an empty plan. |
| One commissioned Spark gains a sibling | Reinspect the first node, reuse its accepted setup, and provision the new node at the selected release. Apply the required link changes at both ends. Exercise this path with the existing node in either argument position. |
| A member returns after factory recovery | Re-establish its management login and inspect its new installation. Apply the same pinned release to the recovered node. Check the surviving member for any endpoint changes needed to rejoin. Repeat the collective and empty-plan checks. For a standalone recovery, the local GPU, reboot and rerun checks complete the rehearsal. |

Keep the Nix roles and their pins shared across these scenarios. Node-specific inputs describe the login, management destination and local configuration. A separate topology describes which endpoints to connect. Command-line order controls presentation only. A role such as workload launcher can be selected explicitly when a workload requires it. Future topologies with more members can reuse the node roles and add layout-specific commissioning and tests.

When resuming, inspect each participating installation and link again. A recovered Spark can keep its hostname and GPU while losing its installed tools. Targeting a single member of a configured pair scopes work to its node-level settings and preserves the existing link. Exercise these transitions with disposable fixtures as the corresponding apply operations land. Record real hardware evidence separately.

## Team and authority

The owner chooses product outcomes and authorizes destructive operations. The root Codex agent owns sequencing, shared interfaces, integration, and the evidence presented for acceptance. Staff the active milestone with peers whose deliverables can be checked independently.

| Peer responsibility | Deliverable and handoff |
| --- | --- |
| Operator and provisioning | Own the public CLI, wizard, discovery, and resumable host operations. Bring in a Nix and packaging specialist for release verification, ARM64 builds, pins and patches when implementation reaches that boundary. |
| Qualification and recovery | Independently exercise the public command from a clean checkout. Own failure and retry cases, GPU and reboot evidence, and the physical test protocol. Distinguish fixture results from hardware observations. |
| Documentation and operator experience | Own the consumer quickstart, troubleshooting and internal handoff. Use the command as a new operator would, reconcile claims with evidence, and raise product defects when a step requires undocumented knowledge. |
| Fabric and workloads | Own interface discovery, cable commissioning and RDMA/NCCL qualification in the first milestone, then measure the representative workload. Return the tested topology, method and results to the wizard and qualification owners. |
| Performance research | Take a scoped question once the applicable stock workload is repeatable. Preserve the [kernel research](kernel-experiments.md) and its existing evidence. A result can close an experiment without changing a fleet default. |

For the preview, use the orchestrator plus operator, qualification and documentation peers. A peer can fork a bounded investigation when capacity permits and remains accountable for integrating its result. Give each assignment an outcome, owned interfaces or files, allowed effects and expected evidence. Use native agent messages for immediate findings, contract changes and blockers. Isolate parallel changes in worktrees and give shared files one integrating writer. Coordinate one mutating operator per physical host and a single owner for transactions that change both.

## Documentation that follows development

During active work, a behavior change triggers a message from the implementer to the documentation peer with the diff and exercised example. The peer maintains user instructions for available behavior and internal records for decisions, hardware evidence and unfinished work. Both can land with the implementation PR. For a change with no reader impact, a short reason in the PR is enough.

Once GitHub is connected, use PR updates and merges to flag changes affecting commands, defaults, recovery, or readiness. The docs peer checks the actual diff and the passing example. On resumption, it compares the last reviewed source revision with the current branch, catches intervening changes, and records the covered revision and any open owner in the existing PR or handoff. A repeated check of the same source should be a no-op. An out-of-session check needs an installed runner whose job is to surface pending work for an authorized writer.

Use GitHub Issues for outcomes and acceptance, the Project for priority and status, PRs for reviewable changes, and Git for decisions, evidence and recovery context. The selected [GitHub issue](https://github.com/armenr/sparkwerx-next/issues/1) owns acceptance. The first increment is the read-only endpoint change plan above.

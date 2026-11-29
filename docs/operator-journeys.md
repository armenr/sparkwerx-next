# Operator journeys

**Proposed product contract, November 29, 2026.** A clone on a DGX starts setup for the machine in front of the operator. A clone on a management workstation supports administering existing Sparks. Both use the same release, software inventory, plan and qualification checks. The existing two-node acceptance exercised the remote administration path. The first-run local wizard and its clean-boot acceptance are under design.

## First run on a Spark

After NVIDIA first boot, the owner connects the ordinary management network, logs into the local Unix account and clones SparkWerx. Launching the checkout must work with factory Python before Nix, Tailscale or the private agent skills are installed. On an unconfigured Spark the first question is **what are you setting this Spark up to do?**

| Choice | What the owner supplies | What SparkWerx does | First successful outcome |
| --- | --- | --- | --- |
| Standalone Spark | This machine's intended account and software selections. | Applies the shared baseline, guides tailnet enrollment and runs the local GPU check. | One usable Spark. Reopening setup recognizes it and shows any drift. |
| First member of a new cluster | A new cluster name or identifier and this node's selections. A sibling can arrive later. | Applies the same baseline and local checks, records the cluster identity, and gives the owner the information needed to add a member. | First member ready and waiting. A standalone Spark can enter this state while retaining its existing installation. |
| Additional member of an existing cluster | An existing cluster/member selected or identified by the owner, plus the permitted account on that member. | Establishes this node's baseline, verifies the intended existing member, guides wiring and inspects both endpoints. Runs and verifies a fresh distributed GPU collective before recording membership. | Both members recognize the pair. The operator can see fresh qualification, or when a previous proof has gone stale. |

### Shared baseline and enrollment

1. Inspect factory DGX OS, GPU, local account, installed Nix/Tailscale and previously managed profiles. Adopt verified compatible state. Show versions, software selections, downloads, persistent services, and any local administrator actions before applying the plan.
2. Bootstrap the selected Nix release on the Spark. The flake owns package selection and updates. Home Manager owns user packages and configuration. Per-user venvs can consume the exact flake-built ARM64 artifact. Keep the factory GPU and OS packages under NVIDIA ownership. [Software inventory](software-inventory.md)
3. Install or adopt Tailscale, enable the intended SSH access, and walk the owner through the browser sign-in and any required tailnet approval. Confirm the assigned device and Unix account. The owner enters a sudo password locally when needed. Resume at enrollment on a repeated launch if browser authorization is still pending.
4. Apply the fleet tools, Codex CLI, Claude Code, ChatGPT desktop and Claude Desktop to the ordinary user's graphical environment. Verify the generation, both CLI entry points, both application launchers and the local GPU. A standalone or first member can finish without a sibling or cable.

Every v1 topology uses the factory GNOME/GDM desktop. Keep the existing display manager, session and NVIDIA graphics stack under their factory owners. A previously headless installation needs a visible migration decision before changing its login session. Validate desktop launch, rendering and sandbox behavior in an ordinary graphical login. Headless mode, accelerated headless remote desktop and streaming form a post-v1 follow-up.

## Remote fleet administration

From a Mac or Linux workstation, a checkout offers fleet administration. A DGX owner can also explicitly choose to administer other nodes. The operator selects already reachable machines and their individual Unix accounts, inspects software and membership, reviews a change plan, applies or resumes an authorized change, and qualifies a single GPU or pair. The existing `onboard --plan|--apply USER@PEER ...` and `qualify` commands have physical evidence for this access path. The controller owns no copy of a node's login password. [Tested workflow](cluster-onboarding.md) · [Physical evidence](qualification.md)

## Return visits and recovery

| Situation | What the operator needs to see |
| --- | --- |
| Legacy or manually configured Spark | Existing providers, software and ownership differences. A compatible provider can be adopted. Show a separate migration decision when ownership would change. |
| Sign-in interrupted, SSH lost, or startup repeated | Which work completed, which external action is pending, and what a retry will change. The same release should converge without reinstalling matching software. |
| Second Spark arrives later | From the new node, identify the first member and verify authorization. Prompt for the same QSFP socket at both ends when the cable is absent; inspect an already connected cable in place. Management is over the ordinary network. Collective traffic uses ConnectX. |
| Member rebooted or unreachable | Show recorded membership and last verified evidence separately from current health. Fresh hardware proof requires live endpoints. |
| Member returned to factory state | Confirm the physical target and restore its management identity. Reinstall the same release, rejoin to the surviving member, repeat local and distributed checks, and verify an empty plan. [Recovery runbook](factory-recovery.md) |

## Design decisions to settle

The recommended join flow lets an authorized tailnet identity select the existing member, confirms its SparkWerx cluster identity, and records both physical members after the distributed proof succeeds. Some tailnet policies allow a workstation to reach both Sparks while denying SSH from one Spark to the other. In that case the wizard should explain which access is missing and offer an explicitly selected fleet-admin-assisted join. The remote admin can run the proof from its two authorized sessions. A replaced physical machine or transferred cluster ownership needs an explicit reassignment choice.

For the first release, support one standalone device or one direct pair. Define member identity independently of node count and command-line order. Future topologies can extend the membership model after their data paths are implemented and tested.

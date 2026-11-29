# Working on SparkWerx

Start at [Current work](README.md#current-work) to recover the objective, stage and next action. The [delivery sequence](README.md#release-acceptance) records the proposed qualification path. Verify dated evidence against the relevant release and machine before using it for a deployment.

Use the [deployment lifecycle](docs/delivery-proposal.md#deployment-lifecycle) when changing provisioning, Nix roles, fabric or recovery. Keep the per-node path usable on its own. Treat the pilot and sibling as fleet examples. Exercise the relevant transitions through the same entry point an operator uses.

Use [manage-work-spine](.agents/skills/manage-work-spine/SKILL.md) when setting up or reconciling the repository's GitHub work system. See [Collaboration](README.md#collaboration) for setup and the other skills. Keep decisions and the current selection accessible through Git even when the private skills dependency is unavailable.

Before selecting, updating, or claiming currency for a managed dependency, check its official upstream release channel, compare it with the locked Nix recipe and record the result. Follow the [dependency and patch policy](docs/dependencies.md). Use the [kernel experiment plan](docs/kernel-experiments.md) for changes to the ARM64 kernel or scheduler.

Use the repository-local [dgx-spark-ops skill](.agents/skills/dgx-spark-ops/SKILL.md) for physical commissioning, dependency audits and cold rejoin. [Issue #3](https://github.com/armenr/sparkwerx-next/issues/3) owns consolidation of legacy main and the graphics branch. The separate workstation branch is parked.

Keep node identities, credentials, private addresses and raw inventories out of Git. Distinguish read-only observation from deployment, activation and factory recovery. Record real hardware results separately from disposable tests.

## Work spine

This public repository owns its deliveries. Start at the [selected delivery in the README](README.md#current-work). Check the issue, relevant PRs and the actual checkout before selecting further work. On resume, read the selected issue and current owner instructions. A physical factory recovery requires separate owner approval after the existing pair passes.

- [Issue #1](https://github.com/armenr/sparkwerx-next/issues/1) records completed cluster-only commissioning. [Issue #10](https://github.com/armenr/sparkwerx-next/issues/10) owns first contact from the physical console through the verified fleet login. The personal [Project 6](https://github.com/users/armenr/projects/6) owns workflow state. The board uses Todo, In Progress and Done. Contributors without board access can recover the selected delivery and next action from the README and public issue.
- Supporting PR bodies include one standalone declaration such as `Work-IDs: #1`. Reviewers verify each reference identifies an issue in this repository. Close the delivery only after its acceptance evidence is recorded.
- Use versioned docs for decisions and sanitized evidence. Keep access details and raw hardware inventories private. Verify local Markdown links and run `python3 -B -m unittest discover -s tests` for preview changes.
- The project adopts `elev8-work-spine/1` from `skills/manage-work-spine/references/method.md` at the exact SKILLS revision pinned by the Git submodule. The method is usable from the instructions here even when the optional private skill bundle is unavailable.

At delivery boundaries or when new evidence changes the next action, use `reflect-workstream` to revisit sequencing and `review-responsibilities` to trace the affected behavior from its public entry through its effects. Record the decision and the evidence that changed it.

Install SparkWerx-managed dependencies in Nix profiles or dedicated user-owned venvs. Preserve the vendor OS, driver, CUDA installation and system Python. Preview any separately requested persistent fabric settings before applying them.

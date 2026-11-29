# Developing SparkWerx

Use the pinned development shell from a Git checkout. Initializing the private contributor-skills submodule is optional. The operator and its offline tests run without a Spark.

```sh
nix develop --no-update-lock-file
python3 -B dev/check.py
python3 -B -m unittest discover -s tests
nix flake check --no-update-lock-file --no-build --all-systems
```

The source check validates JSON, checks Python for syntax and undefined names, runs ShellCheck on shell scripts, lints the GitHub workflows, follows local Markdown links, and exercises the developer tooling. Use `ruff format` and `nixfmt` on files you intend to format. Changes to operator behavior also need the corresponding operator tests and any hardware evidence described in the [delivery plan](delivery-proposal.md).

## CI and work tracking

Code changes run on GitHub-hosted ARM64 Ubuntu. CI evaluates the flake for all declared systems and builds the packaged ARM64 operator check. That check invokes the installed command and runs its offline tests. It can be reproduced on native ARM64 Linux:

```sh
nix build --no-update-lock-file --no-link --print-build-logs .#checks.aarch64-linux.operator
```

The CUDA toolchain and GB10-specific NCCL build are opt-in because they require considerably more disk and compilation time. On a suitably provisioned ARM64 Linux machine, run the following check. The **CI** workflow also offers a manual **build_nccl** input. Actual GPU execution and direct-link verification require the physical acceptance fleet.

```sh
nix build --no-update-lock-file --no-link --print-build-logs .#checks.aarch64-linux.nccl
```

Open supporting PRs against `main` with one standalone `Work-IDs:` declaration in the body, for example `Work-IDs: #12, #18`. The read-only Work spine workflow reads the current body and verifies each number identifies an issue in this repository. Body edits rerun the metadata check. The workflow runs the validator from the base branch, so the first PR adding the validator needs manual issue verification. Dependabot groups weekly Action updates. A maintainer adds the actual owning issue to a bot PR before merge. [Repository work-spine contract](../AGENTS.md#work-spine)

## Source releases

A maintainer runs **Release** from `main` and supplies the full reviewed main dispatch SHA, a new stable tag such as `v1.2.3`, and the local issue references. Publication requires a successful **CI** push run for that exact commit. The workflow resolves each Work-ID and fixes the release tag to the selected commit. Repeating an identical request verifies the existing objects. A conflicting tag or release requires inspection. Normal pushes only run validation.

A release publishes the source and its issue references. Physical acceptance belongs in the delivery issue. Keep it open until its evidence, including an owner-authorized recovery when requested, is complete.

## Dependency updates

On November 29, 2026, locked Nixpkgs revision `113c616` supplied Actionlint 1.7.12, ShellCheck 0.11.0 and Nixfmt 1.5.0, matching their upstream releases. The Ruff recipe supplied 0.17.4. The shell checks the publisher's 0.17.6 binaries against pinned SHA-256 digests for Apple Silicon, ARM64 Linux and x86-64 Linux. Remove that dev-only override when the locked source supplies the selected release and the checks pass. [Shell definition](../nix/devtools.nix) · [Actionlint release](https://github.com/rhysd/actionlint/releases/tag/v1.7.12) · [ShellCheck release](https://github.com/koalaman/shellcheck/releases/tag/v0.11.0) · [Nixfmt release](https://github.com/NixOS/nixfmt/releases/tag/v1.5.0) · [Ruff release](https://github.com/astral-sh/ruff/releases/tag/0.17.6)

The workflows use immutable commit pins for Checkout v7.0.1 and install-nix-action v32.1.0. The pinned install action selects the Nix 2.36.0 installer and verifies its digest. Review new upstream releases against the actual recipe, platform artifacts and regression checks when updating these pins. [Checkout release](https://github.com/actions/checkout/releases/tag/v7.0.1) · [Installer source](https://github.com/cachix/install-nix-action/blob/382a9ed9481c7c1f94f68b72ef105b3417c73877/install-nix.sh) · [Dependency policy](dependencies.md)

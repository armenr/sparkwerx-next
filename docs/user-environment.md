# The factory GNOME user environment

On a Spark that has completed NVIDIA first boot, SparkWerx adds ncdu, lazydocker, Devbox, the Codex CLI, Claude Code, ChatGPT Desktop and Claude Desktop to the current account. Home Manager links the two application launchers into the user's applications directory so the existing GNOME session can discover them. NVIDIA retains the display manager, session, MIME defaults, terminal and shell configuration. The sessions registrar owns Hyprland and Noctalia login choices and their greeter. [Graphical sessions](local-sessions.md)

## Start from a fresh account

Use a trusted SparkWerx checkout on the Spark. The status command reads local account state and reports whether Nix is available. The bootstrap plan inspects the local runtime. The factory Python interpreter can run these commands before Nix is installed.

```sh
./sparkwerx userland status --json
./sparkwerx userland bootstrap plan
```

On a clean system, the following explicit root operation installs upstream Nix, its systemd daemon, build users, store and shell initialization. The installer must match the release's pinned SHA-256. For an offline install, append `--installer /path/to/nix-installer`. [Nix release](https://releases.nixos.org/nix/nix-2.36.0/) · [Exact bootstrap selection](../nix/userland/bootstrap/release.json)

```sh
sudo /usr/bin/python3 -IB nix/userland/bootstrap/nix_bootstrap.py apply
```

Continue as the **ordinary account** that will use the applications. The CLI finds the installed Nix toolchain in the same terminal. Plan builds the candidate and can download packages. It then shows the current generation, proposed generation and managed file links. Apply switches that account's profile and verifies its packages and links. A packaged operator obtains the same generation from its embedded release source.

```sh
./sparkwerx userland plan
./sparkwerx userland apply
./sparkwerx userland plan
./sparkwerx userland status --json
```

The second plan should report `No changes.` On the first login, the shell may need to be reopened to use the installed CLI names directly. The account transaction registers the two launchers and their callback schemes. If the assistant registrations are missing from the generated desktop cache, rerun plan and apply to repair them. The applications own their sign-in state. [Desktop sandbox, browser handoff and graphical checks](assistant-desktops.md#graphical-acceptance)

## First-run wizard planning

The setup wizard's common account plan is an offline observation. It prints the Nix runtime action and the account action. A current result verifies the running Nix daemon, selected Home Manager generation, user package membership, expected command paths, managed launcher links and the accepted release. A changed checkout, older verification receipt or missing managed link calls for applying the release again. A conflicting user edit or an interrupted activation is reported for recovery.

The wizard can establish Nix first, complete management enrollment, and then apply the account environment. Only a required Nix install or upgrade invokes local terminal sudo. Realization and package downloads start during account apply. Reapplying an already verified current installation skips both sudo and the build. Building the same generation under an updated release refreshes its receipt while preserving the preceding rollback point.

The opt-in `SPARKWERX_TEST_COLD_NODE=1 python3 -B -m unittest discover -s tests -p test_userland_provider.py -k test_local_provider_from_factory_login` rehearsal requires a fresh disposable ARM64 Ubuntu VM, an ordinary account and its local sudo terminal. It installs Nix, confirms the account is still unconfigured, then applies and rolls back the account environment.

The release fingerprint includes the account and the release source. An immutable packaged source uses its Nix store identity. A Git checkout includes its revision and tracked working-tree content. An extracted source release is checked from its files. Switching delivery forms may require one verification even when the resulting generation is identical.

## User rollback and recovery

```sh
./sparkwerx userland generations
./sparkwerx userland rollback
```

Rollback restores the previous user package selection and managed file links. The first activation can also be reversed. Nix retains build history. Apply serializes concurrent SparkWerx changes, keeps a journal under the account's XDG state directory and attempts immediate rollback after a failed activation. A reachable systemd user manager arms a ten-minute recovery timer. An interrupted invocation without a user manager can be restored with the same rollback command. Independently edited files or unrelated package changes are preserved for review.

A separate root operation reverses Nix bootstrap itself. Full uninstall applies only to a SparkWerx installation with the recorded receipt and matching surface. Once the account has added store paths or profiles, the bootstrap helper reports that drift before removing anything.

```sh
sudo /usr/bin/python3 -IB nix/userland/bootstrap/nix_bootstrap.py rollback
```

## Optional private declarations

The default derives the login and home directory from the local account database. An explicit private flake can add packages and files. Declare it outside the public checkout, lock it with `nix flake lock` and keep the lock with its declaration. A private `overlays` list can also supply Nixpkgs overlays. Credentials belong in the account's runtime directories because Nix store files are readable on the host.

```nix
{
  inputs.sparkwerx.url = "git+file:///absolute/path/to/SparkWerx";
  outputs = { sparkwerx, ... }: {
    homeConfigurations.spark = (sparkwerx.lib.mkUserEnvironment {
      username = "example";
      homeDirectory = "/home/example";
      modules = [
        ({ pkgs, ... }: { home.packages = [ pkgs.jq ]; })
      ];
    }).homeConfiguration;
  };
}
```

```sh
./sparkwerx userland plan /path/to/private-flake#spark
./sparkwerx userland apply /path/to/private-flake#spark
```

Existing private profiles can keep their own Home Manager declarations and pinned release. The shared baseline preserves an active private or externally managed Home Manager configuration. The explicit flake selects its own generation. A private activation script with side effects beyond Home Manager's package selections and file links owns those effects and their recovery.

## Pins and checks

The release flake supplies all four assistant packages to `mkUserEnvironment`. Its `manifest.assistants` maps the names `codex`, `claude-code`, `chatgpt` and `claude-desktop` to the selected versions. `manifest.packages` records the whole direct package set. [Release flake](../flake.nix)

On November 29, 2026, the locked Nixpkgs revision `113c616` supplied ncdu 2.13.0 from the maintained Zig fork, lazydocker 0.25.2 and Devbox 0.22.0. The first two matched their publishers' stable releases. The base builds Devbox 0.23.0 from Jetify’s release commit with Go 1.27. The recipe pins the source archive and the upstream Go dependency hash and installs the Nixpkgs shell completions. [ncdu](https://github.com/BratishkaErik/ncdu/releases/tag/v2.13.0) · [lazydocker](https://github.com/jesseduffield/lazydocker/releases/tag/v0.25.2) · [Devbox](https://github.com/jetify-com/devbox/releases/tag/0.23.0)

The Home Manager and Nixpkgs sources both target 26.11. The latest Home Manager stable branch at the time of selection was 26.05. Use the locked compatible revision until a matching stable branch passes the same generation tests. [Home Manager revision](https://github.com/nix-community/home-manager/tree/5f5abf5eb8de62d954232f3797b5bf4505656b91) · [Release branches](https://github.com/nix-community/home-manager/branches)

`nix build .#checks.aarch64-linux.user-environment` checks the factory account, optional administrative tools and a private package extension, executes the three base CLI tools and Codex, and verifies the Claude CLI and both user desktop entries. A disposable ARM64 Linux account exercised fresh install, update, no-change rerun, private configuration, recovery after a failed activation and preservation of an independently edited file. Physical desktop launch and GPU behavior require their own qualification.

The native ARM64 check passed at `4fbc807`. From the combined Home Manager profile, an ordinary account ran Codex 0.172.0, Claude Code 2.1.326 and Devbox 0.23.0. The launchers resolved to the exact ChatGPT 26.1120.50957 and Claude Desktop 6.28899.6 packages that opened sandboxed windows in the Ubuntu ARM64 VM. Offline flake evaluation at `599c779` selected the same store outputs for the profile and all four assistants. A fresh store restored and verified all 157 paths in the profile's closure with networking disabled. [Desktop window and sandbox checks](assistant-desktops.md) · [Native Codex build](codex-cli.md)

Run `python3 -B nix/userland/tools/releases.py` to compare the selected Devbox package with its official stable release. Exit 2 reports a candidate change. `--update` records a reviewable diff. Build the affected ARM64 output before promotion.

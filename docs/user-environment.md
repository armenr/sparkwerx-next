# A personal environment on a Spark

The optional Spark profile gives an ordinary Linux account ncdu, lazydocker and Devbox. Home Manager retains its generations. A private flake supplies the account, extra packages and configuration files. Cluster onboarding and GPU qualification work independently of this profile.

## Start with Nix

Run these commands **locally on the Spark** from a trusted checkout. The plan inspects the current installation. On a clean system, apply installs upstream Nix with a systemd daemon, its build users, the store and shell initialization. The upstream installer leaves a receipt. Nix 2.36.0 embeds its ARM64 runtime in the official installer. [Nix release](https://releases.nixos.org/nix/nix-2.36.0/) · [Exact selection](../nix/userland/bootstrap/release.json)

```sh
./sparkwerx userland bootstrap plan
sudo /usr/bin/python3 -IB nix/userland/bootstrap/nix_bootstrap.py apply
```

For an offline fresh install, add `--installer /path/to/nix-installer` to the apply command. The installer must match the pinned SHA-256. Log in again and check `nix --version`. The helper adopts a recognized healthy installation or upgrades a supported prior generation. Rollback restores the recorded prior runtime. Full uninstall applies only to an installation made by this helper and checks its receipt and subsequent changes. Keep using the same checkout for rollback.

```sh
sudo /usr/bin/python3 -IB nix/userland/bootstrap/nix_bootstrap.py rollback
```

## Declare the account privately

Create a directory outside the public checkout for a private `flake.nix`. Substitute the absolute path of your SparkWerx checkout, username and home directory. The input lock belongs with the private declaration. A locked remote SparkWerx input or a versioned local checkout can serve multiple independent users.

```nix
{
  inputs.sparkwerx.url = "git+file:///absolute/path/to/SparkWerx";
  outputs = { sparkwerx, ... }:
    let
      sparkHome = sparkwerx.lib.mkUserEnvironment {
        username = "example";
        homeDirectory = "/home/example";
        modules = [
          ({ pkgs, ... }: { home.packages = [ pkgs.jq ]; })
        ];
      };
    in { homeConfigurations.spark = sparkHome.homeConfiguration; };
}
```

In that directory run `nix flake lock`. Use `nix flake update sparkwerx` there to review a release update. A private `overlays` list can supply Nixpkgs overlays. Home Manager's `stateVersion` defaults to 26.05 for compatibility with existing profiles. Declarations and file contents enter the readable Nix store. Keep credentials and application state in the user's runtime directories.

## Preview, activate and recover

Run the following as the target account. Plan builds the exact generation in the Nix store, checks account and file ownership, and prints the live and candidate paths. A single independent file collision stops the change. Apply acquires the per-user lock, switches the built generation, and checks its package environment and managed links.

```sh
./sparkwerx userland plan /path/to/private-flake#spark
./sparkwerx userland apply /path/to/private-flake#spark
./sparkwerx userland plan /path/to/private-flake#spark
./sparkwerx userland status
./sparkwerx userland generations
./sparkwerx userland rollback
```

The second plan should report `No changes.` An update uses the same plan/apply flow. Each rollback restores the preceding managed selection. A fresh first activation can also be reversed. Nix generation links retain the build history. A journal in the account's XDG state directory records an unfinished change. Apply attempts immediate restoration when activation or verification fails. A systemd user timer on a systemd host retries recovery after ten minutes if the invocation disappears. In an environment without systemd, `userland rollback` handles the pending journal. A conflicting edit or unrelated package change requires inspection before restoration.

The transaction tracks Home Manager generation selectors, user package selections and declared file links. A private module that imports secrets or runs an activation script with other side effects owns those effects and their recovery. Keep changes to application preferences opt-in and version them privately.

## Profile choices

| Option | Effect |
| --- | --- |
| `desktop = "headless"` | The default. Installs the three CLI tools and uses Home Manager session variables. |
| `desktop = "gnome"` or `"kde"` | Adds Ghostty and the user's XDG/MIME integration for an existing desktop. |
| `desktop = "hyprland"` | Adds the pinned compositor and its Home Manager configuration. Set `portal = true` to add the Hyprland and GTK portals. |
| `admin = true` | Adds the Home Manager CLI and manuals. |
| `codex = true` | Adds the pinned ARM64 Codex CLI and helper bundle. The application owns its account, permissions, plugins and model selection. |

These roles leave host desktop targets, vendor drivers, CUDA, and factory networking under their existing owners. The private `modules` and `overlays` arguments replace the historical host/account table and personal overlay. Each result provides `homeConfiguration`, the composed package closure at `package`, a package/version `manifest`, and the candidate derivations at `tools`. For a package-only inspection, `nix build .#packages.aarch64-linux.user-environment` builds the shared headless packages on an ARM64 Linux builder.

## Pins and qualification

Observed November 29, 2026 against locked Nixpkgs revision `113c616`. Nixpkgs and the pinned Home Manager source both target 26.11. The latest Home Manager stable branch was 26.05. SparkWerx pins the compatible 26.11 development revision and should move to the coordinated release branch after the same generation tests pass. [Home Manager revision](https://github.com/nix-community/home-manager/tree/5f5abf5eb8de62d954232f3797b5bf4505656b91) · [Release branches](https://github.com/nix-community/home-manager/branches)

| Tool | Locked Nixpkgs | Selected release and packaging |
| --- | --- | --- |
| ncdu | 2.13.0 | The package uses the maintained Zig fork. Its latest release matched. [Project release](https://github.com/BratishkaErik/ncdu/releases/tag/v2.13.0) |
| lazydocker | 0.25.2 | Uses the Nixpkgs package. [Upstream release](https://github.com/jesseduffield/lazydocker/releases/tag/v0.25.2) |
| Devbox | 0.22.0 | The official 0.23.0 ARM64 binary keeps the base current. [Upstream release](https://github.com/jetify-com/devbox/releases/tag/0.23.0) |
| Codex CLI | 0.171.0 | The 0.172.0 bundle includes the matching executable, code-mode host, ripgrep and bubblewrap. [Upstream release](https://github.com/openai/codex/releases/tag/rust-v0.172.0) |
| Ghostty and Hyprland | 1.4.0, 0.57.2 | The locked packages match their upstream releases, allowing retirement of the older Hyprland build patch. [Ghostty](https://ghostty.org/download) · [Hyprland](https://github.com/hyprwm/Hyprland/releases/tag/v0.57.2) |
| Chromium | 158.0.8127.88 | A separate candidate from the locked package. A graphical trial must demonstrate Chromium's sandbox under the factory OS. [Chromium Linux stable](https://chromiumdash.appspot.com/releases?platform=Linux) |
| Zed | 1.30.2 | The official 1.30.2 ARM64 bundle preserves the factory graphics ABI. Its wrapper delegates updates to the locked profile. [Upstream release](https://github.com/zed-industries/zed/releases/tag/v1.30.2) |
| LM Studio | 0.4.28-2 | Uses the verified 0.4.29-2 ARM64 AppImage. The desktop wrapper launches the sandboxed Electron binary directly. LMS retains its appended Deno payload and factory glibc loader. [Vendor stable ARM64 download](https://lmstudio.ai/download/latest/linux/arm64) |

The Chromium, Zed and LM Studio recipes remain independent graphical candidates, as on the historical main branch. Their evaluation or build supplies no service, model, compositor session or GPU acceptance result. Desktop launch, graphics acceleration and browser sandbox compatibility on a physical Spark still need qualification.

Run `python3 -B nix/userland/tools/releases.py` to check the four direct vendor pins. Exit 2 means a candidate changed. `--update` records a reviewable diff, including a byte hash of a changed LM Studio AppImage. GitHub-hosted bundles use the publisher's digest, and Nix verifies the fetched bytes. Reevaluate the matched Nixpkgs recipes and rebuild the affected ARM64 outputs before promotion.

On an ARM64 Linux builder, `nix build .#checks.aarch64-linux.user-environment` checks the composed modes and runs all three base tools plus the optional Codex CLI. The disposable ARM64 Linux run also built Zed and LM Studio. A non-root test account activated a first generation, rolled it back, updated a profile from a private module, rolled that update back, and returned an empty plan. A failing activation restored its predecessor, and rollback preserved an independently edited file. Headless, GNOME, KDE, Hyprland, the separate portal selection and the administrative profile were evaluated. The original per-host snapshots, arbitrary assistant permissions and private preferences remain outside the shared environment.

# ChatGPT and Claude on the Spark desktop

These packages run the vendors' ARM64 graphical applications in the signed-in user's Ubuntu session. Both ELFs use Ubuntu's loader, GTK and graphics libraries. The GNOME login, display server, NVIDIA driver, D-Bus session, keyring and portals come from the factory system. OpenAI lists Ubuntu Desktop 24.04 among its Linux preview targets. Anthropic lists Ubuntu 22.04 and later for its Linux beta. [ChatGPT Linux](https://learn.chatgpt.com/docs/linux/linux-app) · [Claude Desktop](https://support.claude.com/en/articles/10065433-install-claude-desktop)

## Build and integrate

On an ARM64 Linux builder, import the locked Nixpkgs with an explicit unfree predicate. The following prints both package paths without activating either package. Run it in the repository checkout.

```sh
nix build --no-link --print-out-paths --impure --expr '
  let
    pkgs = import (builtins.getFlake (toString ./.)).inputs.nixpkgs {
      system = "aarch64-linux";
      config.allowUnfreePredicate = pkg:
        builtins.elem (pkg.pname or "") [ "chatgpt" "claude-desktop" ];
    };
  in pkgs.callPackage ./nix/assistants/desktops.nix { }
' chatgpt claude-desktop
```

Run `./sparkwerx userland apply` as the ordinary account. It installs both desktop entries and registers their callback schemes in that account's applications directory. The ChatGPT account launcher handles `codex:` and leaves ordinary HTTP and HTTPS links with the user's browser. Claude handles `claude:`. Start either application from Activities. The shell commands are `chatgpt` and `claude-desktop`. [Account installation and rollback](user-environment.md)

A custom Home Manager configuration that installs the raw vendor packages also needs desktop discovery and MIME registration in its graphical session. Claude supplies MIME definitions, desktop actions and a GNOME search provider that uses the session's `/usr/bin/gjs`.

### Review the Electron sandbox attachment

Ubuntu 24.04 restricts unprivileged user namespaces. Both vendors' Debian installers supply an AppArmor 4 attachment for a binary under `/usr/lib`. In a Nix profile, the executable lives under a different immutable path for every build. Each output includes a separate, generation-specific profile for that exact executable. The attachment follows the vendor's unconfined profile and grants the `userns` permission used by Chromium's namespace sandbox. Each build leaves the helper's setuid bit clear. [Ubuntu security features](https://documentation.ubuntu.com/security/security-features/privilege-restriction/apparmor/) · [Package recipe](../nix/assistants/desktops.nix)

To preview the proposed host change, set `package` to **one** store path from the build above and run the following read-only checks.

```sh
cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns
policy="$package/share/sparkwerx/apparmor/sparkwerx-${package##*/}"
cat "$policy"
apparmor_parser --preprocess "$policy"
```

On a host enforcing the restriction, an administrator must explicitly approve the attachment before this generation can use its namespace sandbox. Both package derivations expose the same immutable `policyManager` attribute. Build it with the command above using `chatgpt.policyManager` as the sole output selector. Set `manager` to that trusted store path. Its public commands take application names and use executable paths embedded at build time.

```sh
"$manager/bin/sparkwerx-desktop-policy" plan chatgpt claude-desktop
sudo -- "$manager/bin/sparkwerx-desktop-policy" apply chatgpt claude-desktop
"$manager/bin/sparkwerx-desktop-policy" plan chatgpt claude-desktop
```

Plan prints JSON with the restriction, boot service enablement, on-disk ownership and kernel status. A normal user may see `loaded: null` when Ubuntu restricts the kernel inventory. A privileged plan verifies that state. Apply writes its root-owned profile under `/var/lib/sparkwerx-assistant-policy/`, registers the matching symlink in `/etc/apparmor.d/`, and loads that profile. It checks AppArmor 4, boot enablement and each resulting kernel profile. A conflicting file, symlink or administrator override stops the operation. After an interruption, rerun the same command to reconcile the staged files and kernel state. The service loads the saved profile on boot.

Keep the previous release's helper available while rolling back its profile. Close the app before retiring an attachment. With the old release's `manager`, run `sudo -- "$manager/bin/sparkwerx-desktop-policy" rollback chatgpt` or select both names. Rollback removes this generation's owned links, files and kernel entries. Recheck a launch from the actual login after activation and again after reboot.

### Graphical acceptance

- In the normal user's GNOME session, open each app, complete its vendor login, close it and reopen it. Confirm the app's account, window grouping and clipboard. Keep login tokens and callback URLs private.
- Run `gio mime x-scheme-handler/codex` and `gio mime x-scheme-handler/claude` **in the graphical login**. Look for `chatgpt.desktop` and `com.anthropic.Claude.desktop` among the registered handlers. Also check `gio mime x-scheme-handler/https` for the user's browser. Exercise each real sign-in callback from that browser. An explicit choice of a different handler takes precedence.
- ChatGPT uses XWayland by default when available in a Wayland session. OpenAI labels native Wayland experimental. Claude Quick Entry on native Wayland depends on the compositor's GlobalShortcuts portal. The package launchers supply no unconditional display-backend or sandbox flags. [OpenAI Wayland support](https://learn.chatgpt.com/docs/linux/linux-app#wayland-support) · [Claude Linux limitations](https://support.claude.com/en/articles/10065433-install-claude-desktop)
- Confirm graphics acceleration, keyring access and portal-mediated file access on the physical Spark. Claude Cowork has additional KVM access, QEMU, firmware, virtiofsd, storage and memory requirements. Verify those separately when needed. [Anthropic installation requirements](https://support.claude.com/en/articles/10065433-install-claude-desktop)

### Disposable ARM64 verification

An ordinary Ubuntu 24.04 account exercised the public `userland plan`, `apply` and repeat-plan sequence with the shipped Home Manager defaults. Before the registration fix, `xdg-mime query default` named both launchers while `gio open` rejected both schemes. With the corrected generation, `gio open codex://` and `gio open claude://` each reopened the intended native application from a closed state. Both renderers ran under the account with nested PID namespaces, `NoNewPrivs=1` and seccomp filter mode 2. The user's browser preferences stayed byte-identical.

Clicking ChatGPT's sign-in control opened the fixture's chosen HTTPS browser at OpenAI's authorization endpoint. Claude opened its offline connection screen. Completing either vendor login, returning an authorized callback and reopening a signed-in session require the operator's account. The guest used X11 with a virtual display.

Both Nix outputs built under an unprivileged builder account. Their main executables and `resources/app.asar` matched the signed-index Debian archives byte for byte. On Ubuntu 24.04.5 ARM64 with kernel `6.8.0-151-generic`, AppArmor 4 and systemd, the Ubuntu loader resolved GTK 3. A separate merged-profile test also resolved Claude's MCP bundle type.

With Ubuntu's namespace restriction enabled and the attachments absent, Chromium refused both launches. Applying the profiles opened visible ChatGPT and Claude windows. Observed renderers had nested PID namespaces, `NoNewPrivs=1` and seccomp filter mode 2. After a guest reboot, the stock AppArmor service loaded both profiles and both windows reopened. Rolling back ChatGPT retained Claude's attachment. Rolling back the remaining attachment restored both launch refusals. The global restriction stayed enabled and Ubuntu's existing user-namespace profile retained its digest. This test used no vendor login or DGX hardware. Factory GNOME, XWayland, the NVIDIA graphics path and authenticated workflows still need the physical checks above.

## Release provenance

Observed on November 29, 2026. Both vendors distribute the full desktop app as proprietary native binaries. Their public CLI sources cover different products. The recipes fetch the vendor archives directly for authorized local use and preserve the application executables, archives and license notices. Keep proprietary downloads and closures out of public release assets and binary caches. Applicable terms depend on the account agreement. [OpenAI terms](https://openai.com/policies/terms-of-use/) · [OpenAI service terms](https://openai.com/policies/service-terms/) · [Anthropic terms](https://www.anthropic.com/legal)

| Application | Signed stable feed candidate | Locked Nixpkgs comparison |
| --- | --- | --- |
| ChatGPT Linux preview | [26.1120.50957 ARM64 Debian archive](https://persistent.oaistatic.com/codex-app-prod/linux/deb/pool/main/c/chatgpt/chatgpt_26.1120.50957_arm64.deb) | [26.1117.41037](https://github.com/NixOS/nixpkgs/blob/113c61690ba6e41a3ad5d24e97c0e34f87667543/pkgs/by-name/ch/chatgpt/source.json). Reuses its writable bundled-plugin cache launcher. The factory build uses the vendor runtime and bundled Codex. |
| Claude Desktop Linux beta | [6.28899.6 ARM64 Debian archive](https://downloads.claude.ai/claude-desktop/apt/stable/pool/main/c/claude-desktop/claude-desktop_6.28899.6_arm64.deb) | The [locked package directory](https://github.com/NixOS/nixpkgs/tree/113c61690ba6e41a3ad5d24e97c0e34f87667543/pkgs/by-name/cl) has Claude Code and no native Claude Desktop recipe. |

The [feed check](../nix/assistants/desktops/check-feeds.py) authenticates each APT InRelease with its vendor fingerprint, checks the signed SHA-256 and size of the ARM64 Packages index, and selects the highest published numeric version. OpenAI publishes its fingerprint in its [official Linux installer](https://persistent.oaistatic.com/codex-app-prod/linux/install-arch.sh). Anthropic publishes its fingerprint in its [installation guide](https://support.claude.com/en/articles/10065433-install-claude-desktop). Nix verifies the selected Debian archive against its [committed SHA-256](../nix/assistants/desktops/pins.json) on every fresh fetch.

```sh
python3 nix/assistants/desktops/check-feeds.py > /tmp/sparkwerx-assistant-pins.json
diff -u nix/assistants/desktops/pins.json /tmp/sparkwerx-assistant-pins.json
python3 -B -m unittest discover -s nix/assistants/desktops
```

On an update, review the candidate and Nixpkgs again, compare vendor desktop entries and maintainer scripts, then build and repeat the unprivileged graphical checks. Reuse a newer locked recipe when it satisfies the factory loader, driver, sandbox and desktop contracts.

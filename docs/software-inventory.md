# Managed software inventory

The legacy manifest recorded what was installed, what was selected for a particular profile, what had only been built, and what was still a proposal. The permanent CLI base consisted of three packages. The pilot's effective environment additionally included the management foundation and a personal overlay. This reconstruction uses legacy main `fd5cf97` and the graphics branch `d7fbd9d`; old version numbers describe that historical snapshot. [Legacy manifest](https://github.com/armenr/sparkwerx/blob/fd5cf97b50dacac4692f270aeb76cd6acd4b6d5d/docs/software-manifest.md) · [Graphics manifest](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/docs/software-manifest.md)

| Layer | Inventory | Historical state and intended treatment |
| --- | --- | --- |
| Factory substrate | DGX OS, kernel and firmware, NVIDIA driver, CUDA, ConnectX support, Docker, NVIDIA Container Toolkit, DGX Dashboard, Ubuntu GNOME/GDM | Supplied by NVIDIA. Inspect and use the supported factory stack. Headless operation preserves the installed desktop. |
| Fleet management | Official Nix installer, Nix runtime/daemon and flakes, Home Manager, scoped System Manager roles, Tailscale and Tailscale SSH | Nix, the home profile, root generations and Tailscale SSH were active on the pilot. Tailscale was selectable per host in the earlier repo. The proposed first-run journey installs or adopts it and guides enrollment on the DGX. |
| Fleet CLI | **ncdu**, **lazydocker**, **Devbox** | The entire permanent base. The recorded versions were 2.9.2, 0.25.2 and 0.18.0. Installing lazydocker grants no additional Docker access. Devbox uses the selected Nix installation. |
| Personal tools | OpenAI Codex CLI | Active through the pilot owner's all-modes overlay. Personal Codex policy, authentication and mutable settings have separate ownership. |
| Desktop modes | Headless, factory GNOME, Hyprland with Xwayland and optional Hyprland/GTK portals, Ghostty for graphical profiles | Headless was retained on the pilot. The graphical home profiles were evaluated and built. KDE Plasma appeared as a future mode without a selected implementation. Optional admin settings included Home Manager CLI and manpages. |
| Personal graphical apps | Chromium, Zed, LM Studio desktop; ChatGPT desktop; 1Password extensions for Firefox and Chromium | Chromium, Zed and LM Studio had package builds. Activation and graphics/sandbox checks had open gates. ChatGPT desktop and the Firefox extension were recorded as manual installations. The Chromium extension was selected without a managed policy. |
| Remote desktop | Sunshine on the Spark, Moonlight on the client, Tailscale transport, optional Hyprland session and NVIDIA KMS controls | Selected on the pilot and optional for others. Historical hardware trials covered capture, encoding, input and a client session. Reconnect freeze and latency remained open. FFmpeg, capture fixtures and input probes were qualification tools. [Attached-seat setup](attached-stream.md) · [Historical reconnect evidence](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/remote-desktop/validation/2026-09-23-moonlight-reconnect.md) |
| Development environment | Git, jq, ripgrep, Nix formatting, shell/Python/Actions quality tools and hooks | Scoped to development. These tools were separate from the three permanent fleet packages. |
| Planned workloads | Isaac Sim, Isaac Lab, and additional Omniverse components | Selected but disabled. Headless LM Studio `llmster` remained an open decision. VS Code, NIM and NVIDIA AI Enterprise were explicitly excluded. Workstation-branch model controls remain parked. |
| New cluster runtime | NCCL plus the local GPU and distributed qualification workers | The rewrite adds a GB10-targeted release and two-node acceptance evidence. Neither model serving nor a remote desktop session is required to validate the cluster. [Dependency policy](dependencies.md) · [Physical qualification](qualification.md) |

## Selected for v1

All three roles start with factory GNOME and its existing settings. The common user environment adds Codex CLI, ChatGPT desktop, Claude Code and Claude Desktop alongside ncdu, lazydocker and Devbox.

| Login choice | v1 acceptance |
| --- | --- |
| Factory Ubuntu GNOME | Launch the existing NVIDIA-provided desktop with its settings, keyring and portals. |
| Hyprland | Register a native ARM64 session at login. Verify its Wayland environment, portal, XWayland clients and logout. |
| Noctalia | Deliver Shell, Umbriel compositor, the Umbriel desktop portal, Luciole Files and Noctalia Greeter as one packaged experience. Verify the shell and file manager inside the dedicated session. |

Noctalia Greeter uses greetd. It can become the default after real logins and logouts succeed for all three sessions and GDM recovery works. Upstream describes GNOME under greetd as best-effort. Keep desktop configuration scoped per session. Headless mode and hardware-accelerated remote desktop follow graphical v1. [Noctalia projects](https://github.com/noctalia-dev) · [Greeter compatibility](https://docs.noctalia.dev/greeter/troubleshooting/) · [Post-v1 delivery](https://github.com/armenr/sparkwerx-next/issues/7)

Prefer building an upstream source release natively for ARM64 through the flake. Where the publisher supplies only a native executable or desktop package, use its verified ARM64 payload and install through the same Nix generation. Keep desktop entries, MIME/URL handoffs, per-user credentials and sandbox behavior working in the factory session. Check the current upstream channel independently of the lock before promotion. The v1 desktop qualification includes launching the actual applications as the ordinary desktop user.

OpenAI offers a native ARM64 Ubuntu package. XWayland is its documented default in a Wayland session and its native Wayland mode is experimental. Anthropic offers Claude Desktop for ARM64 Ubuntu and Debian on its Linux beta channel. [ChatGPT desktop for Linux](https://learn.chatgpt.com/docs/linux/linux-app) · [Claude Desktop on Linux](https://support.claude.com/en/articles/10065433-install-claude-desktop) · [Claude Code installation](https://code.claude.com/docs/en/setup)

The setup wizard should show a release-specific plan for the chosen machine. Report which packages and services it will install, which it can reuse, what user or host state they own, and which steps still need human interaction.

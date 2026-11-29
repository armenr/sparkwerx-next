# Local graphical sessions on DGX OS

Start from a factory Ubuntu installation with GNOME and GDM working on the attached display. SparkWerx can add **Hyprland (SparkWerx)** and **Noctalia (Umbriel)** to that login screen. Both use the native Noctalia Shell launcher and the Luciole file manager. Choosing GNOME starts the ordinary Ubuntu desktop. Registration is a per-node operation and works independently of cluster membership.

## Add the two choices to GDM

On the Spark, from the reviewed checkout, build the operator and run the read-only preflight as the ordinary account.

```sh
operator="$(nix build --no-link --print-out-paths .#sparkwerx)/bin/sparkwerx"
"$operator" sessions preflight
"$operator" sessions status
```

The preflight checks the GB10 DRM device pair, the factory driver userspace, Ubuntu login PAM policy and desktop tools. The factory NVIDIA kernel hides the loaded DRM modeset parameter from ordinary accounts on some installations. `nvidiaModeset: null` means the current account could not establish its value. Run `sudo -H "$operator" sessions preflight` for the privileged read. A reported `false` or a GDM `WaylandEnable=false` finding means the native Wayland sessions need a separate platform decision. Keep using GNOME while resolving that prerequisite. Read `gdm.observedWaylandBlockers` in `sessions status` for the GDM policy checks. The setup uses the existing driver, kernel and system Python.

```sh
bundle="$(nix build --no-link --print-out-paths .#local-sessions)"
"$operator" sessions plan "$bundle"
sudo -H "$operator" sessions register "$bundle"
"$operator" sessions status
```

Both `status` and `plan` run as the ordinary account. On a clean installation the plan reports `register`. On a settled rerun it reports `unchanged`, and `currentVerified` identifies whether the exact Nix output and its public links match the recorded registration. Inspect `findings` on a blocked plan. An older registration with a private journal can report `reconcile` for its exact installed bundle.

Registration publishes the two `.desktop` entries to `/usr/share/wayland-sessions` and the corresponding per-desktop portal preferences, implementation descriptors and user D-Bus activation files. A single selected package link controls the version used by all entries. The bundle also pins its complete optional greeter under `share/sparkwerx/greeter-bundle`. GDM remains selected until a separate greeter trial. The registrar checks existing files before modifying them and keeps package generations rooted for active sessions and rollback. A collision identifies an existing owner for investigation. Preferences use the compositor-specific screen-sharing portal and Luciole's file chooser with Ubuntu GTK fallback. The host's GDM, GNOME and vendor portal configuration stay available.

Save your work and log out. At GDM choose the account, open its session selector, and select the desired entry before authenticating. GDM can cache the list in its current greeter process. If an eligible session does not appear in a new login screen, inspect `sessions status` for the effective Wayland policy and refresh GDM during a planned console maintenance window. GDM may remember your last choice. Select Ubuntu again at login to return to GNOME.

## Verify a login on the attached display

In Hyprland use **Super+Q** for the terminal, **Super+E** for Luciole and **Super+R** for the Noctalia launcher. In Umbriel use **Super+Return** for the terminal, **Super+E** for Luciole and **Super** for the launcher. The package uses the available Ubuntu `x-terminal-emulator` alternative.

From a terminal inside the alternative session, run the operator from the checkout or the same immutable package.

```sh
./sparkwerx sessions verify
```

Verification requires an active seat0 login, a compositor output matching a connected physical display, and a Wayland EGL client context reporting the factory NVIDIA GB10. It queries the live Noctalia IPC service, executes Luciole, and introspects the file chooser and screen-sharing portal interfaces. Complete the visible workflow too. Open and dismiss a file picker from a portal-aware app, request screen sharing, select the intended output, then lock and unlock the desktop. Log out and select Ubuntu again. Record each session choice and outcome separately. Portal interface activation on its own does not establish that a chooser was usable or a frame reached a client.

## Update, recover or unregister

Build the new `.#local-sessions` result and repeat `sessions plan` and `sessions register` with that exact output. Start a new graphical login to verify the updated programs. `sudo -H "$operator" sessions rollback` restores the previous selection or recovers an interrupted publication. `sudo -H "$operator" sessions unregister` removes the SparkWerx registration. Resolve an active alternate-greeter trial before changing its available sessions.

## Optional Noctalia Greeter

GDM is the default manager and can start both sessions. Test those choices, GNOME and a working console recovery before trying a different login manager. The native Noctalia Greeter runs under a locked system identity. The greetd daemon and the Noctalia lock-screen helper use Ubuntu's host loader and native PAM stack. This keeps the login policy and authentication modules consistent with the factory OS.

```sh
greeter="$(readlink -f "$bundle/share/sparkwerx/greeter-bundle")"
"$operator" sessions greeter plan --bundle "$greeter"
```

Save work, log out of all local user sessions, and run the reviewed trial from a separate administrative connection while the local console is available.

```sh
sudo -H "$operator" sessions greeter apply --bundle "$greeter" --console-ready
sudo -H "$operator" sessions greeter status
```

The trial has a ten-minute rollback guard and retains GDM as the boot selection until explicit confirmation. Log in at the physical greeter and exercise the desktop. Note the logind session ID printed by `echo "$XDG_SESSION_ID"` in its terminal. Confirm with the ID and visible-desktop acknowledgement only after seeing a functioning graphical login. Ubuntu/GNOME under greetd is best effort upstream. GDM remains the supported GNOME recovery route. [Upstream greeter installation and verification](https://docs.noctalia.dev/greeter/installation/)

```sh
sudo -H "$operator" sessions greeter confirm --session-id "$session_id" --desktop-visible
```

Use `sudo -H "$operator" sessions greeter rollback` to restore the original GDM selector and service. Keep the console or separate administrative connection available and save graphical work before switching managers. Rollback leaves the locked greeter account and its appearance data available for another trial.

## Package origins and verification

The [source inventory](../nix/sessions/sources.json) records the upstream and locked version, exact source hash and reason for each selection. The checked Noctalia Shell 5.6.0, Noctalia Greeter 1.7.1, Hyprland 0.57.2 and Hyprland portal 1.5.0 match their stable upstream releases. Luciole, Umbriel and the Umbriel portal had no tagged release on 2026-11-29. SparkWerx pins one reviewed revision of each and invokes its upstream Nix source recipe against the repository's package set. The Umbriel portal revision includes Luciole file selection. Recheck release channels and build, login, portal, unlock and rollback acceptance after each update. [Noctalia Shell release](https://github.com/noctalia-dev/noctalia/releases/tag/v5.6.0) · [Noctalia Greeter release](https://github.com/noctalia-dev/noctalia-greeter/tree/v1.7.1) · [Hyprland release](https://github.com/hyprwm/Hyprland/releases/tag/v0.57.2) · [Hyprland portal release](https://github.com/hyprwm/xdg-desktop-portal-hyprland/releases/tag/v1.5.0)

Disposable ARM64 Ubuntu 24.04 tests registered a package fixture through the actual distro Nix client and queried the packaged GDM 46.2 session enumeration library. With a simulated graphical seat, it listed both SparkWerx entries alongside Ubuntu and Ubuntu Xorg, filtered the Wayland entries under Xorg-only policy, and retained Ubuntu after rollback. The native Noctalia lock-screen helper accepted a correct disposable account password, rejected a wrong one and refused an incompatible protocol. A native greetd trial authenticated an ordinary fixture account through the real IPC and host PAM stack. The ARM64 EGL client also identified Mesa llvmpipe over a disposable Weston display, which the physical verification rejects. Console rendering, visible session selection, physical lock/unlock, screen sharing, durable greeter selection and return to GNOME require a run on the target Spark.

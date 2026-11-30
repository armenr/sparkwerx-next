# Local graphical sessions on DGX OS

Start from a factory Ubuntu installation with GNOME and GDM working on the attached display. SparkWerx registers **Hyprland (SparkWerx)** and **Noctalia (Umbriel)**. Both use the native Noctalia Shell launcher and the Luciole file manager. Which login screen can offer them depends on the installed display manager and its Wayland policy. Registration is a per-node operation and works independently of cluster membership.

## Add the two choices to GDM

On the Spark, from the reviewed checkout, build the operator and run the read-only preflight as the ordinary account.

```sh
operator="$(nix build .#sparkwerx --out-link result-session-operator --print-out-paths)/bin/sparkwerx"
"$operator" sessions preflight
"$operator" sessions status
```

The preflight checks the GB10 DRM device pair, the factory driver userspace, Ubuntu login PAM policy and desktop tools. The factory NVIDIA kernel hides the loaded DRM modeset parameter from ordinary accounts on some installations. `nvidiaModeset: null` means the current account could not establish its value. Run `sudo -H "$operator" sessions preflight` for the privileged read. A reported `false` or a GDM `WaylandEnable=false` finding means the native Wayland sessions need a separate platform decision. Keep using GNOME while resolving that prerequisite. Read `gdm.observedWaylandBlockers` in `sessions status` for the GDM policy checks. The setup uses the existing driver, kernel and system Python.

```sh
bundle="$(nix build --no-link --print-out-paths .#local-sessions)"
"$operator" sessions plan "$bundle"
```

The full setup wizard already runs the registrar. For a separate session installation, a plan of `register` or `reconcile` can be applied with `sudo -H "$operator" sessions register "$bundle"`. Recheck `"$operator" sessions plan "$bundle"` as the ordinary account. Proceed to the console when `action` is `unchanged`, `currentVerified` is `true` and `current` matches the selected bundle. Inspect `findings` on a blocked plan. An older registration with a private journal can report `reconcile` for its exact installed bundle.

Registration publishes the two `.desktop` entries to `/usr/share/wayland-sessions` and the corresponding per-desktop portal preferences, implementation descriptors and user D-Bus activation files. A single selected package link controls the version used by all entries. The bundle also pins its complete optional greeter under `share/sparkwerx/greeter-bundle`. GDM remains selected until a separate greeter trial. The registrar checks existing files before modifying them and keeps package generations rooted for active sessions and rollback. A collision identifies an existing owner for investigation. Preferences use the compositor-specific screen-sharing portal and Luciole's file chooser with Ubuntu GTK fallback. The host's GDM, GNOME and vendor portal configuration stay available.

Read `gdm.sessionRoute.action` in the plan or status before logging out.

| Reported action | What to do at the console |
| --- | --- |
| `verify-at-gdm` | Save work and log out. At GDM choose the account, open the session selector and select the desired entry before authenticating. Check each alternative and the stock Ubuntu desktop. A preference for Xorg alone does not prove GDM will hide Wayland. |
| `offer-guarded-greetd` | GDM explicitly disables Wayland. Its ordinary login screen can filter both SparkWerx entries even after successful registration. Confirm that stock GNOME works first. Use the guarded Noctalia Greeter trial below to try the alternatives on the physical display. |
| `recover-factory-gdm` | Re-establish the factory graphical login and verify stock GNOME before trying a replacement manager. Installed desktop files alone cannot establish a working recovery path. |
| `resolve-wayland-prerequisites` or `inspect-gdm` | Inspect the reported driver or display-manager findings and verify the factory console first. A change of login manager cannot enable a disabled kernel capability. |

GDM can cache its session list in the current greeter process. If the route is `verify-at-gdm` and an entry is absent at a fresh login screen, inspect the effective policy and refresh GDM during a planned console maintenance window. Select Ubuntu again at GDM to return to GNOME.

### When NVIDIA modesetting is off

If the privileged preflight reports NVIDIA DRM modesetting disabled, keep GDM selected. On the pilot this condition left the GB10 with zero connectors even though the factory framebuffer was driving HDMI. An attached one-boot test can establish whether this Spark exposes the required output.

1. Save local work, confirm the stock Ubuntu login works, and arrange a reboot of this Spark with the operator present. On a pair, account for the interruption of two-node GPU work.
2. At the DGX GRUB menu, highlight the normal vendor boot entry and press **E**. On its kernel command line, set `nvidia-drm.modeset=1` for this boot. Preserve the selected kernel, initrd and other arguments. **Ctrl+X** boots the edited entry. **Esc** discards the edit. [DGX boot menu](https://docs.nvidia.com/dgx/dgx-spark/boot-repair.html#boot-from-the-grub-menu) · [GRUB menu entry editor](https://www.gnu.org/software/grub/manual/grub/grub.html#Menu-entry-editor)
3. On return, repeat the privileged preflight and check the GB10 has a connected output with advertised modes. At GDM, select the account, open its gear menu and inspect the choices before entering the password. If the factory policy allows Wayland, try the two desktops directly from GDM. Preview a separate Noctalia Greeter trial only after stock GNOME and its recovery path work.

The physical pilot tested the same single kernel argument through a temporary GRUB entry. The next ordinary boot follows the factory entry. The greeter trial's ten-minute timer returns to GDM within the current boot. Keeping the kernel option across boots requires a separate per-node decision. [Measured pilot result](qualification.md#attached-console-on-november-30)

## Attended console checks

Start at the physical factory GDM screen. Choose the stock Ubuntu entry and sign in. Open Activities, a terminal and Files. In the separate administrative terminal on the same Spark identify the active physical login. Expect `Seat=seat0`, `Active=yes`, `Service=gdm-password` (or `gdm-autologin`) and the appropriate `Type`. Record whether the factory login is X11 or Wayland. Log out and observe the return to GDM.

```sh
session_id="$(loginctl show-seat seat0 --property=ActiveSession --value)"
loginctl show-session "$session_id" -p Seat -p Active -p Type -p Service
```

Exercise **Hyprland (SparkWerx)** and **Noctalia (Umbriel)** separately. For `verify-at-gdm`, select each from the GDM session menu. For `offer-guarded-greetd`, use the reversible trials below. If GDM omits a choice, record which was missing and the reported route. A visible login through one manager qualifies that manager only.

1. Open a terminal with **Super+Q** in Hyprland or **Super+Return** in Umbriel. From the release checkout run `./sparkwerx sessions verify`. Expect exit zero, the chosen desktop and `driverRenderer` containing NVIDIA GB10. This checks the physical connector, live Noctalia IPC and portal interfaces. Press **Super+E**, navigate in Luciole and open the checkout’s `README.md`.
2. From the same desktop, run `xdg-open "$PWD/dev/console-portals/index.html"` in a Wayland browser. In the terminal start the two filters below. In the browser choose the checkout’s `README.md` and verify the page shows its filename. Click **Share a display**, select the attached monitor, move the Luciole window across it and watch that movement in the preview. Click **Stop sharing** and verify the browser releases the capture. The [local check page](../dev/console-portals/index.html) keeps the file and display on the Spark. If the browser restricts local-file access, serve **only** `dev/console-portals` with `python3 -m http.server 8765 --bind 127.0.0.1 --directory dev/console-portals`, open `http://127.0.0.1:8765` and stop the server after the check.
3. Stop `dbus-monitor` with **Ctrl+C**. Match the destinations of `OpenFile` and `Start` to the Luciole and active compositor services respectively. `busctl --user list` shows their well-known and unique connection names. A fallback chooser, a tab-only share or a missing method keeps that operation open. Record only the backend and outcome.
4. Run `noctalia msg session lock`. Observe the lock screen, unlock with the local account and return to the same open window. Save work, run `noctalia msg session logout` and observe the greeter. Repeat in the other desktop. [Pinned Noctalia session commands](https://github.com/noctalia-dev/noctalia/blob/a5444b9a2c2bc7c1aed5c59298a268e45de14055/docs/user/ipc/shell.mdx)

```sh
dbus-monitor --session --profile \
  "type='method_call',interface='org.freedesktop.impl.portal.FileChooser',member='OpenFile'" \
  "type='method_call',interface='org.freedesktop.impl.portal.ScreenCast',member='Start'"
```

Stop the monitor with **Ctrl+C**. Check the destinations of the two method calls. `OpenFile` should reach `org.freedesktop.impl.portal.desktop.luciole`. `Start` should reach the provider ending in `.hyprland` or `.umbriel` for the selected desktop. If the destination is a numeric bus name such as `:1.42`, match it to the provider’s connection in `busctl --user list`. A chooser or browser-tab preview with no corresponding backend request leaves that portal unverified. If the destination is a unique bus ID such as `:1.42`, match it in the connection column of `busctl --user list` while the provider is running. A native browser picker, an absent call or a static preview leaves the corresponding portal check open.

For each alternate record the candidate revision, manager, desktop, GB10 verifier result, Luciole window, chooser provider/result, monitor preview, lock/unlock and logout. Record the stock GDM login before and after recovery separately. A timeout or an unobserved interaction is an incomplete trial.

## Update, recover or unregister

Build the new `.#local-sessions` result and repeat `sessions plan` and `sessions register` with that exact output. Start a new graphical login to verify the updated programs. `sudo -H "$operator" sessions rollback` restores the previous selection or recovers an interrupted publication. `sudo -H "$operator" sessions unregister` removes the SparkWerx registration. The `retained` list in status includes historical bundle GC roots. Unregistering removes the menu and portal links and keeps those generations available to open sessions and rollback. Resolve an active alternate-greeter trial before changing its available sessions.

## Optional Noctalia Greeter

GDM is the default manager. On a node where its runtime NVIDIA policy filters Wayland, GDM can still provide the stock GNOME/Xorg recovery login. From the attached display, confirm that GNOME works through GDM and that a separate administrator connection can recover it. The trial runs the Noctalia Greeter under a locked system identity. The greetd daemon and the Noctalia lock-screen helper use Ubuntu's host loader and native PAM stack. The trial leaves NVIDIA's GDM udev policy, GDM runtime configuration and GNOME session files in place.

```sh
greeter="$(readlink -f "$bundle/share/sparkwerx/greeter-bundle")"
"$operator" sessions greeter plan --bundle "$greeter"
```

Keep the physical attendee and the separate administrative connection on the same Spark. Before **each** trial, save work, log out of local desktops and leave the console at GDM. In the administrative terminal run

```sh
sudo -H "$operator" sessions greeter apply --bundle "$greeter" --console-ready
sudo -H "$operator" sessions greeter status
systemctl list-timers --all 'sparkwerx-greeter-recover-*.timer'
```

The ten-minute timer starts before greetd takes the seat. GDM remains selected for boot throughout the trial. Allow a fresh window for each login. If time runs out, the guard may end the current session. Repeat its unfinished checks in a new trial after restoring GDM.

| Trial | At the physical display | End of trial |
| --- | --- | --- |
| Each alternative hidden by GDM | Select the named Hyprland or Umbriel entry, sign in and complete the attended checks above. | After logout, observe Noctalia Greeter and run the rollback below. Start a new trial for the next entry. |
| Stock Ubuntu through Noctalia Greeter | Select the distinct **Ubuntu on Xorg** entry when GDM disables Wayland. The generic **Ubuntu** entry can choose Wayland. Open a terminal and Files. Check that the active login reports `Service=sparkwerx-greetd` and `Type=x11` for the Xorg choice. | Log out and deliberately restore GDM even when everything succeeded. |
| Return to the factory desktop | At the restored GDM screen, sign in again to stock GNOME. Verify the visible desktop and active GDM login service, then log out. | Keeping GDM as default completes the manager trial. |

Use the rollback from the administrative terminal after a successful trial or when the console is unusable. If testing automatic expiry, leave an idle Noctalia Greeter, wait for the timer and check `status` for the restored GDM service. Record whether recovery was manual or automatic.

```sh
sudo -H "$operator" sessions greeter rollback
sudo -H "$operator" sessions greeter status
```

**Optional retention.** After all three desktops and the return login through factory GDM pass, start one fresh trial. Sign in and stay at the visible desktop. On the Xorg-only route use **Ubuntu on Xorg**. The administrator obtains the current seat ID and confirms **before** logout or expiry. Confirmation checks this live login. The earlier attended results establish the rest of the release evidence. Ubuntu/GNOME under greetd remains best effort upstream. [Greeter installation and verification](https://docs.noctalia.dev/greeter/installation/)

```sh
session_id="$(loginctl show-seat seat0 --property=ActiveSession --value)"
sudo -H "$operator" sessions greeter confirm --session-id "$session_id" --desktop-visible
sudo -H "$operator" sessions greeter status
```

To return later from a confirmed greeter, first log out of local graphical sessions and run the same rollback command. The locked greeter account and its appearance data remain available for another trial.

## Package origins and verification

The [source inventory](../nix/sessions/sources.json) records the upstream and locked version, exact source hash and reason for each selection. The checked Noctalia Shell 5.6.0, Noctalia Greeter 1.7.1, Hyprland 0.57.2 and Hyprland portal 1.5.0 match their stable upstream releases. Luciole, Umbriel and the Umbriel portal had no tagged release on 2026-11-29. SparkWerx pins one reviewed revision of each and invokes its upstream Nix source recipe against the repository's package set. The Umbriel portal revision includes Luciole file selection. Recheck release channels and build, login, portal, unlock and rollback acceptance after each update. [Noctalia Shell release](https://github.com/noctalia-dev/noctalia/releases/tag/v5.6.0) · [Noctalia Greeter release](https://github.com/noctalia-dev/noctalia-greeter/tree/v1.7.1) · [Hyprland release](https://github.com/hyprwm/Hyprland/releases/tag/v0.57.2) · [Hyprland portal release](https://github.com/hyprwm/xdg-desktop-portal-hyprland/releases/tag/v1.5.0)

Disposable ARM64 checks covered the following paths.

- Built the complete native login bundle. Hyprland and Umbriel parsed their generated configurations. An ordinary account validated the real bundle through the registrar and Nix daemon, including its menu entries, portal activation files and the retained greeter. Both login wrappers rejected a launch without a graphical logind session.
- On Ubuntu 24.04, the registrar installed a package fixture through the actual distro Nix client and queried the packaged GDM 46.2 session enumeration library. With a simulated graphical seat, it listed both SparkWerx entries alongside Ubuntu and Ubuntu Xorg, filtered the Wayland entries under Xorg-only policy, and retained Ubuntu after rollback.
- The native Noctalia lock-screen helper accepted a correct disposable account password, rejected a wrong one and refused an incompatible protocol. A native greetd trial authenticated an ordinary fixture account through the real IPC and host PAM stack. With Noble’s Ubuntu session files, the pinned greeter distinguished the Ubuntu on Xorg choice. On that path an authenticated child reached a `startx` capture fixture with Ubuntu’s GNOME session command, the factory X server, seat0 and VT1.
- On a software Wayland test display, the real Noctalia Shell answered its IPC status query. The ARM64 EGL client also identified Mesa llvmpipe over a disposable Weston display, which the physical verification rejects.

On November 30 the owner verified the corrected Noctalia greeter, Umbriel desktop and Files on the pilot's attached monitor. The trial returned to the factory login screen at its deadline. Lock/unlock, an actual portal screencast, a fresh stock GNOME login after recovery and optional greeter retention have separate acceptance steps. [Attached-seat results and tested revisions](qualification.md#attached-console-on-november-30)

Read-only observation on two Sparks on 2026-11-29 found the GB10 userspace and stock Ubuntu/GNOME Wayland and Xorg entries on both. The ordinary accounts could not read the kernel modeset parameter. One had inactive GDM and a runtime preference for Xorg. The other had active GDM with an explicit runtime `WaylandEnable=false` and an Xorg preference. Both had the distinct Ubuntu Xorg entry, executable factory `startx`, `xinit`, `xauth`, the X launcher and the Xorg server. On the pilot, enabling NVIDIA modesetting for a single boot exposed both SparkWerx choices in factory GDM. Check the actual card, connector and factory login before trialing a different manager.

# Stream the attached DGX Spark desktop

Sunshine captures the GB10’s connected display and Moonlight shows it on the client over Tailscale. The local monitor and remote client see the same seat. An operator who needs the GDM login screen must run the streaming service independently of the graphical login. A Sunshine process started inside a GNOME or Noctalia user session can end at logout. The September private-compositor trial established GB10 encoding and Mac pairing, and recorded a frozen reconnect. It did not exercise GDM. [Historical measurements](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/remote-desktop/validation/2026-09-23-moonlight-reconnect.md)

## Build and check the host

Build the opt-in controller on ARM64 Linux with the selected checkout. It includes the attached-display Sunshine package. Save its immutable launcher path for the commands below.

```sh
seat_root=$(nix build .#sunshine-seat --out-link result-sunshine-seat --print-out-paths)
controller="$seat_root/bin/sparkwerx-sunshine-seat"
"$controller" status
loginctl show-seat seat0 --property=ActiveSession
sudo cat /sys/module/nvidia_drm/parameters/modeset
tailscale ip -4
```

Expect an enrolled Tailscale IPv4 address and an active connected display. Check the seat’s current session type, connector and mode. For a Wayland user session, KMS capture needs an active framebuffer on the selected GB10 connector. [Physical display checks](local-sessions.md)

Wake the attached display before the first KMS test. On the pilot’s GDM Wayland greeter, HDMI remained connected and NVIDIA modesetting reported `Y` while Mutter had powered the display down. Waking it restored the active CRTC and two framebuffer IDs. In the Sunshine journal, `Found HEVC encoder` gives the encoder that passed validation. A request for `nvenc` can fall back to Vulkan if direct NVENC validation fails. Check the selected encoder and the client’s rendered frames separately. [Wake a sleeping display](#wake-a-sleeping-display) · [Pinned encoder selection](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/video.cpp#L3320-L3460)

On the pilot the factory GDM Xorg greeter reported 3840×1080 at 120 Hz while its DRM framebuffer was off, even with NVIDIA modesetting `Y`. The interim server passed its HEVC encoder probe. The Mac paired, negotiated HEVC and received Opus audio, then timed out before sustained live video. The first video read stalled. Xorg logged a failed NVIDIA push-buffer allocation and aborted. The kernel reported that it was waiting for GPU progress, and the X display stopped answering ordinary clients. The subsequent physical test succeeded with GDM on Wayland. [Attached-desktop delivery #16](https://github.com/armenr/sparkwerx-next/issues/16)

The controller follows the default GDM greeter and supported logins on physical `seat0`. Its tests cover GNOME on Xorg and registered Wayland sessions for GNOME, Hyprland and the logged-in Noctalia desktop using Umbriel. If the optional Noctalia greetd login screen is active, the controller waits for a supported session. On the physical pilot, the operator signed in through streamed GDM Wayland and the Mac reconnected to the resulting GNOME Wayland desktop. Hyprland and Umbriel still need equivalent streaming trials. An authorized X11 capture uses the session owner’s `DISPLAY` and `XAUTHORITY`. Wayland capture uses the selected DRM card and render node, NVIDIA GPU and UVM devices, and the `CAP_SYS_ADMIN` capability. The upstream keyboard and mouse backend opens `/dev/uinput` read/write, using separate relative and absolute pointing devices. If it cannot open the devices, it tries XTEST on an authorized X server.

The controller exposes `libcuda.so.1`, `libnvidia-encode.so.1` and its dependency `libnvcuvid.so.1` from the running factory driver in the service’s graphics library directory. It uses the matching NVIDIA EGL/GBM libraries and pinned Nix libraries from the session bridge.

### If Moonlight returns 404 when opening Desktop

On the physical Wayland pilot, Moonlight's launch request reached Sunshine. The client reported “Failed to start the specified application” and the server logged `Couldn't find app with ID`. Earlier in that same worker's startup, `No such node (env)` identified an invalid application list. The packaged list now declares the required `env` object and uses Sunshine's original Desktop name and artwork. Together they preserve the app ID `881448767` expected by already-paired clients. Apply the corrected controller and open **Desktop** using the existing pairing. [Sunshine's app ID calculation](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/process.cpp#L633-L661)

Moonlight 6.1.0 on macOS can initially show a cached list. If the launch still returns 404, leave the paired host online in Moonlight’s GUI through a refresh, usually about 30 seconds. Quit Moonlight normally, then run `/Applications/Moonlight.app/Contents/MacOS/Moonlight list --csv <host>` with the paired host’s name or address. Look for `"Desktop",881448767`. In a paired ARM64 fixture, the shipped server returned that ID from its app list, accepted its launch and returned an encrypted RTSP session URL. [Moonlight’s host polling](https://github.com/moonlight-stream/moonlight-qt/blob/v6.1.0/app/backend/computermanager.cpp#L52-L125)

Codec discovery is a separate check. Waking the pilot through Mutter activated one CRTC and two framebuffers. Sunshine could then probe HEVC through Vulkan. Its NVENC probe still failed because the factory encoder library required `libnvcuvid.so.1` and that dependency was missing from the service's library path. The revised package includes that exact factory dependency. Check the chosen encoder in the new worker's journal and verify received frames in Moonlight.

## Configure the attached stream

Read the plan on the host. Administrative read access can be needed to inspect the active greeter’s private Xauthority. If the interim `sparkwerx-sunshine.service` exists, its owner must stop and disable it before adoption. This interrupts the interim stream, so keep an independent administrative connection. On first apply the controller can import its certificate, private key, pairing and admin state. The original files stay in place. New installations create a dedicated identity. Keep that state private.

```sh
sudo "$controller" plan
sudo "$controller" apply
"$controller" status
journalctl -u sparkwerx-sunshine-seat.service -u sparkwerx-sunshine-capture.service -b
```

The default Xorg backend is `x11`. Check that a fresh X client can query the display using the active greeter account’s authority. If Xorg exits or loses its listening socket, recover the physical greeter before retrying. For a driver-supported X screen or output, select the alternative with `sudo "$controller" apply --x11-backend nvfbc`. It loads the factory driver’s matching `libnvidia-fbc.so.1` at runtime. Verify capture on the actual GPU and driver. The Wayland path uses KMS when the active seat exposes a readable framebuffer. [Pinned X11 backend](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/platform/linux/x11grab.cpp) · [Pinned NvFBC backend](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/platform/linux/cuda.cpp)

The controller configures NVENC, the enrolled Tailscale IPv4 address, mandatory stream encryption and a **Desktop** application with keyboard and mouse. UPnP, gamepads and automatic desktop mode changes are disabled.

Start the attached-seat service and inspect its journal. Verify the capture backend, output and NVENC selection and check its listeners. With default ports, the GameStream HTTP endpoint listens on the selected Tailscale IPv4 at TCP 47989 and the administration UI listens on `127.0.0.1` at TCP 47990. The attached package passed an ARM64 socket test that also checked the admin port refused connections at the stream address. Require a tailnet policy permitting only the intended client identities to reach the stream. Pair from the client through a separate SSH tunnel to the pilot’s administration UI. `SPARK_LOGIN` is the verified ordinary account and assigned Tailscale DNS name.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:47990:127.0.0.1:47990 "$SPARK_LOGIN"
```

Open `https://localhost:47990` on the client. Set private Sunshine administration credentials when prompted. In Moonlight, add the Spark’s Tailscale IPv4 manually, start pairing and enter Moonlight’s PIN in the tunneled Sunshine UI. Select **Desktop**. The browser credentials and pairing PIN stay local to this exchange. [Sunshine setup](https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2getting__started.html) · [Moonlight setup](https://github.com/moonlight-stream/moonlight-docs/wiki/Setup-Guide)

### Wake a sleeping display

With the controller installed and running, use an administrative shell on the Spark, including over Tailscale SSH, to wake the attached GDM or GNOME Wayland display before opening **Desktop** in Moonlight.

```sh
sudo "$controller" wake
```

The command verifies that the active compositor owns the display service on its private session bus. It asks Mutter to wake the monitor once if asleep, then checks that the GB10 has an active display controller with a primary or overlay framebuffer. The desktop’s normal idle policy continues to apply.

If the command reports that the framebuffer is active, connect or resume in Moonlight. If it reports that it requested fresh capture, reconnect after Sunshine starts. It requests a restart only when the capture process exited or its DRM worker dropped the permission needed to read frames. An unrecognized bus owner or a seat change stops the request. Check the current seat before retrying. Xorg, Hyprland and Umbriel require their own display wake controls.

### Fit a laptop display

Moonlight’s resolution setting determines the video frame size. While Sunshine captures the physical monitor, Noctalia or GNOME still lays windows out at that monitor’s dimensions. On the pilot, a 2560×1600 Moonlight connection to a 3840×1080 GNOME output still showed the ultrawide desktop.

For a laptop-shaped work area in a logged-in Noctalia session, Umbriel can add a virtual monitor. It has its own workspaces and shares the user’s applications and files. Windows already on HDMI stay there. Open an application on the new workspace or move a window there to use it remotely. [Umbriel virtual outputs](https://github.com/noctalia-dev/umbriel/blob/5cfc484df9e74a0b5f495749beb06e3ae7896fd2/docs/user/outputs.md#virtual-outputs)

To make both displays selectable in the ordinary Moonlight app, enable the preset catalog once on the Spark.

```sh
controller=/nix/var/nix/gcroots/sparkwerx-sunshine-seat/bin/sparkwerx-sunshine-seat
sudo "$controller" apply --moonlight-presets
```

1. Open the paired Spark in Moonlight and choose **Desktop**. At the NVIDIA login screen, use the gear menu to select **Noctalia (Umbriel)** and sign in. The greeter stream ends when the desktop starts.
2. Open the same Spark again. Choose **MacBook Desktop** for the separate 2560×1600 workspace, or **Desktop** for the physical monitor. If Moonlight still shows only the old list, keep its window in front through a host refresh. Click inside the MacBook workspace and press **Super+Enter** to open a terminal there.
3. In Moonlight Settings, select **2560×1600**, **60 FPS**, and **Optimize mouse for remote desktop** for the tested MacBook layout. Moonlight 6.1.0 uses these client settings for every saved PC. The two tiles select which Spark display supplies the picture. [Moonlight streaming preferences](https://github.com/moonlight-stream/moonlight-qt/blob/v6.1.0/app/settings/streamingpreferences.cpp)

The controller prepares the MacBook workspace on eligible, unlocked Umbriel logins. The default GDM greeter and other supported desktops offer the attached **Desktop**. Both entries use the existing pairing and share the logged-in user's keyboard focus. Moonlight shows a **Resume** button for the current entry and asks before ending it to switch to another. [Moonlight’s app chooser](https://github.com/moonlight-stream/moonlight-qt/blob/v6.1.0/app/gui/AppView.qml)

On a Mac, **Control+Option+Shift+Z** releases the mouse and keyboard while the stream keeps running. Click the picture to capture input again. **Control+Option+Shift+Q** disconnects the stream. [Moonlight keyboard shortcuts](https://github.com/moonlight-stream/moonlight-docs/wiki/Setup-Guide#keyboard-shortcuts)

To return to a single entry, move any windows you want to keep on a particular workspace and run `sudo "$controller" apply --no-moonlight-presets`. Umbriel moves windows from a removed output to a surviving workspace. [Umbriel output removal](https://github.com/noctalia-dev/umbriel/blob/5cfc484df9e74a0b5f495749beb06e3ae7896fd2/docs/user/outputs.md#virtual-outputs)

#### Select an output manually

With the preset catalog off, an operator can choose a custom virtual mode for the current Umbriel login. The original **Desktop** entry then streams the selected output.

```sh
controller=/nix/var/nix/gcroots/sparkwerx-sunshine-seat/bin/sparkwerx-sunshine-seat
sudo "$controller" virtual --width 2560 --height 1600 --fps 60
sudo "$controller" status
```

Once the capture source reads `virtual` and the listeners read `verified`, open **Desktop**. Repeating the same request reuses the current output. To return to the physical display, run `sudo "$controller" attached` and reopen **Desktop** after the source reads `attached`.

The capture worker requires the exact virtual output name. A controller interruption during the same login suspends the manual selection. Request the same mode again to recreate it or use `attached` to select HDMI. Logging out returns capture to the supported greeter.

#### Pilot measurements

On the physical pilot, the compositor created a second 2560×1600 output at 60 Hz to the right of HDMI. HDMI retained its 3840×1080 mode at 119.999 Hz, position and scale. A capture of the new output produced a full 2560×1600 RGB frame. The GB10 passed Sunshine’s HEVC NVENC probe for that same named output. The pinned CUDA encoder opens the selected GPU’s primary DRM node for its buffer allocator. The successful probe used the ordinary account, that device and an empty Linux capability set. [Sunshine CUDA device selection](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/platform/linux/cuda.cpp#L354-L389)

The deployed controller then created its own 2560×1600 monitor. Umbriel reported an active workspace and shell surfaces on it. The paired Sunshine session selected that exact monitor and used `hevc_nvenc`. Moonlight reported a 2560×1600 stream with a 60 FPS target and selected Apple VideoToolbox HEVC decoding. The first video packet arrived after 100 ms and the first audio packet after 300 ms. The operator confirmed that the desktop filled the MacBook window at 16:10 and input worked on the new workspace.

At `651dc57`, the pilot's running Sunshine service used a two-entry catalog in the active Noctalia login. **Desktop** mapped to the connected 3840×1080 HDMI output at 119.999 Hz. **MacBook Desktop** mapped to the 2560×1600 output at 60 Hz. The controller verified the existing listeners and Sunshine selected HEVC NVENC. On a separate native ARM64 test host, a paired client fetched both entries, launched and resumed each exact output, and switched back to **Desktop**. The two app IDs were `881448767` and `10836060`, respectively. A fresh stream from the physical Mac’s app grid is pending for this revision.

## Verify the physical session and recover

On an M1 Max Mac, select HEVC and hardware decoding in Moonlight. Use the captured output’s aspect ratio. A 2560×1600 virtual output is one 16:10 choice for a 16-inch MacBook. Start at 60 FPS, verify changing frames and input, then select 120 FPS when the captured output and the Mac display both support it. Record Moonlight’s received and rendered FPS, dropped frames and decoding latency using its statistics overlay. Record the actual codec and host encoder.

The pilot used native GB10 NVENC and Mac hardware decoding at 3840×1080 with a 60 FPS target. During the 24 Mbps greeter connection, Moonlight averaged 50.67 rendered FPS and reported 9.50% network frame loss. A subsequent 12 Mbps GNOME connection averaged 59.51 rendered FPS, 1.14% network frame loss and 2.32 ms decoding time. These were short sessions at different times. Choose a bitrate using the client's own measurements.

Signing in or logging out replaces the capture process because the owner of the graphical seat changes. In the physical login trial, Sunshine's desktop service was listening again about six seconds after the greeter stream ended. Reopen **Desktop** under the same paired Spark in Moonlight. If its tile shows a play button, select **Resume**. Moonlight 6.1.0 does not reopen the next session automatically. [Moonlight's session exit handling](https://github.com/moonlight-stream/moonlight-qt/blob/v6.1.0/app/gui/StreamSegue.qml)

Verify a changing picture at GDM, pointer movement and a nonsecret keystroke. Complete login privately. Open a window in the existing physical desktop and confirm it appears on both displays. Disconnect and reconnect Moonlight, check fresh frames and input, then log out and confirm that the remote stream returns to the attached greeter. If capture stops across a display-mode or login transition, record which step failed and whether the stream service required a restart. Keep an independent administrative connection during the test.

If Moonlight shows a frozen picture, first check the local desktop and inspect `sudo "$controller" status` and the two service journals. Status reports the capture process and its TCP listeners. A healthy process and sockets can coexist with a stalled video read. If the physical desktop responds, `sudo "$controller" apply --retry` explicitly restarts capture and interrupts any connected client. Plain apply preserves an active session with the expected listeners when the deployment already matches.

For an isolated Xorg diagnostic on a responding display, run a temporary capture unit with `SystemCallFilter=~shmget` and `SystemCallErrorNumber=EPERM`. The packaged Sunshine logs `shmget failed` and falls back to core X11 `GetImage`. An ordinary ARM64 process exercised that path on a synthetic X server and received two image replies. The diagnostic changes a single process’s capture path. If Xorg has aborted or stopped serving new clients, recover the physical display first. [Pinned fallback implementation](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/platform/linux/x11grab.cpp#L828-L923)

To retire the controller, remove the client through Sunshine’s pairing page first if its access should be revoked. Disconnect Moonlight, close the SSH tunnel and run the packaged rollback. It stops capture, removes the managed service and package pin, and restores its input ACL. It retains private pairing state for a later rollout. Verify the listeners have closed and ordinary local login still works.

```sh
sudo "$controller" rollback
"$controller" status
```

## Source and patch checks

The locked Nixpkgs recipe and the upstream stable release both selected `v2026.914.233613` on 2026-11-30, at commit `63d35f702ee9e362e43263742981836ec0710384`. The build uses upstream Linux input and the locked ARM64 FFmpeg artifacts. `sparkwerx audit` checks the upstream release on subsequent reviews. [Upstream release](https://github.com/SunshineStream/Sunshine/releases/tag/v2026.914.233613) · [Package recipe](../nix/remote-desktop/default.nix)

- The GB10 CUDA patch selects `sm_121` for Sunshine’s conversion kernel. Remove it when the unpatched build produces a native `sm_121` cubin under the selected toolkit and the hardware encode test passes. [CUDA patch](../nix/remote-desktop/gb10-cuda.patch)
- The administration patch gives only the configuration server a separate IPv4 loopback listener. Remove it when upstream supports an independent local-only administration bind. Test that port from both loopback and the selected stream address, and independently check that the GameStream port still uses the selected address. [Administration patch](../nix/remote-desktop/loopback-admin.patch)
- The named Wayland output patch lets the controller require one exact output on every capture initialization. If that virtual monitor disappears, capture of it stops. Remove the patch when upstream can enforce this selection across display enumeration, hotplug and client display switching. [Named output patch](../nix/remote-desktop/strict-wlr-output.patch)
- The app output patch carries a trusted catalog entry’s Wayland output through encoder probing, launch, capture and resume. This lets one paired Spark offer two displays. Remove it when upstream can bind those operations to the same named output for each app. Qualify both tiles, resume and removal of the selected output before switching implementations. [App output patch](../nix/remote-desktop/app-wlr-output.patch)

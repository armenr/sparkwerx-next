# Stream the attached DGX Spark desktop

Sunshine captures the GB10’s connected display and Moonlight shows it on the client over Tailscale. The local monitor and remote client see the same seat. An operator who needs the GDM login screen must run the streaming service independently of the graphical login. A Sunshine process started inside a GNOME or Noctalia user session can end at logout. The September private-compositor trial established GB10 encoding and Mac pairing, and recorded a frozen reconnect. It did not exercise GDM. [Historical measurements](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/remote-desktop/validation/2026-09-23-moonlight-reconnect.md)

## Build and check the host

Build on ARM64 Linux with the selected checkout. Keep the output link for as long as the service uses it.

```sh
sunshine_root=$(nix build .#sunshine-attached --out-link result-sunshine-attached --print-out-paths)
"$sunshine_root/bin/sunshine" --version
loginctl show-seat seat0 --property=ActiveSession
sudo cat /sys/module/nvidia_drm/parameters/modeset
tailscale ip -4
```

Expect an enrolled Tailscale IPv4 address and an active connected display. Check the seat’s current session type, connector and mode. For a Wayland user session, KMS capture needs an active framebuffer on the selected GB10 connector. [Physical display checks](local-sessions.md)

On the pilot the factory GDM Xorg greeter reported 3840×1080 at 120 Hz while its DRM framebuffer was off, even with NVIDIA modesetting `Y`. The interim server passed its HEVC encoder probe. The Mac paired, negotiated HEVC and received Opus audio, then timed out before sustained live video. The first video read stalled. Xorg logged a failed NVIDIA push-buffer allocation and aborted. The kernel reported that it was waiting for GPU progress, and the X display stopped answering ordinary clients. GDM video and input still require a live test. [Attached-desktop delivery #16](https://github.com/armenr/sparkwerx-next/issues/16)

Use `result-sunshine-attached/bin/sunshine` with a dedicated configuration file. The service must follow the active seat when its owning account or session type changes at login and logout. An authorized X11 capture uses that account’s `DISPLAY` and `XAUTHORITY`. KMS capture needs access to the selected DRM card and render node, NVIDIA GPU and UVM devices, and the `CAP_SYS_ADMIN` capability. Scope device access and capabilities to the selected backend. The upstream keyboard and mouse backend opens `/dev/uinput` read/write, using separate relative and absolute pointing devices. If it cannot open the devices, it tries XTEST on an authorized X server. Gamepads can stay disabled. Independently verify pointer and keyboard at the greeter and after login.

For the Nix executable, expose `libcuda.so.1` and `libnvidia-encode.so.1` from the running factory driver in the service’s private graphics library directory. Use the matching NVIDIA EGL/GBM libraries and pinned Nix GBM/DRM libraries from the session bridge. A host-wide `LD_LIBRARY_PATH` changes the libraries used by unrelated software. Keep the service’s config, pairing state, certificate and key in a private directory writable by its service account. The service can start and stop independently of the factory display manager.

## Configure the attached stream

For an Xorg greeter trial, select `capture = x11` and check that a fresh X client can query the display using the active greeter account’s authority. If Xorg exits or loses its listening socket, recover the physical greeter before retrying. The CUDA build also includes `capture = nvfbc` for a driver-supported X screen or output. It loads the factory driver’s matching `libnvidia-fbc.so.1` at runtime. Verify capture on the actual GPU and driver. For Wayland, use `capture = kms` only when the active seat exposes a readable framebuffer. [Pinned X11 backend](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/platform/linux/x11grab.cpp) · [Pinned NvFBC backend](https://github.com/SunshineStream/Sunshine/blob/63d35f702ee9e362e43263742981836ec0710384/src/platform/linux/cuda.cpp)

Set `encoder = nvenc`, `address_family = ipv4`, `upnp = disabled`, `origin_web_ui_allowed = pc`, `wan_encryption_mode = 2` and `lan_encryption_mode = 2`. Set `bind_address` to the literal address printed by `tailscale ip -4`. For multiple displays, set `output_name` to the attached output identified by the selected backend. Keep desktop mode changes disabled with `dd_configuration_option = disabled`. Offer a **Desktop** application with no launch command. Use `keyboard = enabled`, `mouse = enabled` and `controller = disabled` for desktop control.

Start the attached-seat service and inspect its journal. Verify the capture backend, output and NVENC selection and check its listeners. With default ports, the GameStream HTTP endpoint listens on the selected Tailscale IPv4 at TCP 47989 and the administration UI listens on `127.0.0.1` at TCP 47990. The attached package passed an ARM64 socket test that also checked the admin port refused connections at the stream address. Require a tailnet policy permitting only the intended client identities to reach the stream. Pair from the client through a separate SSH tunnel to the pilot’s administration UI. `SPARK_LOGIN` is the verified ordinary account and assigned Tailscale DNS name.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:47990:127.0.0.1:47990 "$SPARK_LOGIN"
```

Open `https://localhost:47990` on the client. Set private Sunshine administration credentials when prompted. In Moonlight, add the Spark’s Tailscale IPv4 manually, start pairing and enter Moonlight’s PIN in the tunneled Sunshine UI. Select **Desktop**. The browser credentials and pairing PIN stay local to this exchange. [Sunshine setup](https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2getting__started.html) · [Moonlight setup](https://github.com/moonlight-stream/moonlight-docs/wiki/Setup-Guide)

## Verify the physical session and recover

On an M1 Max Mac, select HEVC and hardware decoding in Moonlight. Match the client resolution to the active display. Start at 60 FPS, verify changing frames and input, then select 120 FPS when the physical mode supports it. For the pilot’s 3840×1080 mode, use that exact aspect ratio. Record Moonlight’s received and rendered FPS, dropped frames and decoding latency using its statistics overlay. Record the actual codec and host encoder. Sunshine’s encoder discovery and the HDMI refresh rate alone cannot establish the delivered frame rate.

Verify a changing picture at GDM, pointer movement and a nonsecret keystroke. Complete login privately. Open a window in the existing physical desktop and confirm it appears on both displays. Disconnect and reconnect Moonlight, check fresh frames and input, then log out and confirm that the remote stream returns to the attached greeter. If capture stops across a display-mode or login transition, record which step failed and whether the stream service required a restart. Keep an independent administrative connection during the test.

To end a trial, disconnect Moonlight, close the SSH tunnel and stop only the attached Sunshine service. If it was enabled for this trial, disable it. Remove any device grants or network rules introduced for that service. Verify its listeners have closed and the local display manager and ordinary login still work. Remove a client through Sunshine’s pairing page before shutdown if its access should be revoked. Retain pairing state for an intended reconnect, or explicitly remove this service’s private state when retiring it.

## Source and patch checks

The locked Nixpkgs recipe and the upstream stable release both selected `v2026.914.233613` on 2026-11-30, at commit `63d35f702ee9e362e43263742981836ec0710384`. The build uses upstream Linux input and the locked ARM64 FFmpeg artifacts. `sparkwerx audit` checks the upstream release on subsequent reviews. [Upstream release](https://github.com/SunshineStream/Sunshine/releases/tag/v2026.914.233613) · [Package recipe](../nix/remote-desktop/default.nix)

- The GB10 CUDA patch selects `sm_121` for Sunshine’s conversion kernel. Remove it when the unpatched build produces a native `sm_121` cubin under the selected toolkit and the hardware encode test passes. [CUDA patch](../nix/remote-desktop/gb10-cuda.patch)
- The administration patch gives only the configuration server a separate IPv4 loopback listener. Remove it when upstream supports an independent local-only administration bind. Test that port from both loopback and the selected stream address, and independently check that the GameStream port still uses the selected address. [Administration patch](../nix/remote-desktop/loopback-admin.patch)

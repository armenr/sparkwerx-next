# Optional graphics on one Spark

Compute and clustering work with the factory desktop as supplied. Run the SparkWerx commands on the Spark you select, using its console or an existing SSH session. The client tunnel and Moonlight run on your viewing device. A graphics change on one node has no peer step. Start with the read-only inventory in the local checkout.

```sh
./sparkwerx desktop inventory
./sparkwerx desktop mode status
./sparkwerx desktop kms plan
```

The inventory emits JSON schema version 1. `dgxSpark` reports recognition of the local factory platform. `mode` can be `factory`, `headless`, `transition`, or `unverified`. `loadedModeset` reads the loaded NVIDIA module and returns `true`, `false`, or `null` when unavailable. A mode can be `unverified` on a working machine with partial manual changes. Keep the observation in the local wizard session. Inventory is read-only. Each change below requires its own command.

## Switch the operating mode

Choose headless when the Spark should stop GDM and the Dashboard GUI. The controller verifies the separate Dashboard Admin service, Docker, Tailscale and NVIDIA persistence through the transition. Switching back restores the original factory graphical boot target and services. This controller owns the native service transition. Older System Manager desktop generations retain their original recovery path.

Use an already reviewed checkout. Build the operator as the normal account and resolve its immutable path before running privileged commands. Keep a second management session available.

```sh
operator="$(nix build --no-link --print-out-paths .#sparkwerx)/bin/sparkwerx"
"$operator" desktop mode plan headless
sudo -H "$operator" desktop mode apply headless
"$operator" desktop mode status
```

Confirm from the surviving session after checking the reported mode, SSH access and the services you use. An unconfirmed switch has a ten-minute host-side rollback timer. Use `sudo -H "$operator" desktop mode confirm` to retain the change, or `sudo -H "$operator" desktop mode rollback` to restore the preceding mode immediately. For a later return to the factory desktop, use `plan factory`, `apply factory`, `status`, then `confirm`. A reboot between application and confirmation requires recovery or rollback. Read `status` before trying again.

## Stage an NVIDIA DRM modesetting trial

The temporary compositor needs NVIDIA DRM kernel modesetting (KMS) enabled in the running kernel. `desktop inventory` can report that state even when the factory GRUB layout is ineligible for a change. On a factory baseline with KMS off, open the local console and verify access to the firmware/GRUB menus before staging a trial. Use the reviewed value of `grubSha256` printed by `check` and inspect `armFinding`. A finding describes the condition that needs resolving.

```sh
sudo -H "$operator" desktop kms check
sudo -H "$operator" desktop kms arm --console-ready --reviewed-grub "$reviewed_sha256"
sudo -H "$operator" desktop kms status
```

`TRIAL_ARMED` means a one-use entry is staged. Reboot separately when ready. A successful trial reports `KMS_TEST_BOOT` and the loaded mode `Y`. `cancel` removes the owned selection and temporary entry. The ordinary factory configuration takes effect on the next normal boot. If the console or GRUB environment cannot satisfy the checks, the graphics experiment ends at the preflight finding. Previously installed KMS scripts, custom entries or changed recovery files need their owning controller.

For a deliberate persistent choice, complete and cancel the one-boot rehearsal first. Inspect `check` again, review its current digest and use `enable --console-ready --reviewed-grub "$reviewed_sha256"`. After the separately scheduled reboot, verify `PERSISTENT_KMS_ACTIVE`. The generated GRUB menu includes `sparkwerx-factory-kms-off`, five seconds on normal boots and thirty seconds after a recorded failure. Use `disable` to regenerate the factory configuration with the currently installed kernels. `recover` uses the private transaction journal after an interrupted persistent change. Preserve `/var/lib/sparkwerx-desktop-kms` during recovery. Stop active streaming and finish pending mode transitions before changing boot settings.

## Try the private virtual display

The ARM64 stream package starts a temporary Hyprland compositor, a changing test canvas and Sunshine. Keyboard and pointer input terminate at that compositor. The normal account runs the applications with session-only access to the selected devices. Audio, gamepads and host application launching are outside this trial. The factory desktop services must already be inactive and KMS must already be loaded. The launcher checks the NVIDIA PCI device, its card and render pair, CUDA UVM, and the Tailscale interface. Re-evaluate those checks after a kernel, driver or firmware update.

```sh
stream="$(nix build --no-link --print-out-paths .#desktop-stream)/bin/sparkwerx-stream"
sudo -H "$stream" start 4k60
sudo -H "$stream" status
```

Wait for `READY_FOR_PAIRING`. The session installs a dedicated nftables guard before the listener starts. Discovered Tailscale IPv4 carries the stream. A loopback SSH forward carries the administration connection. On the client, set `peer` to the node's Tailscale DNS name and `account` to the permitted Unix login. Run the tunnel in a separate terminal.

```sh
peer_ip="$(tailscale ip -4 "$peer")"
tailscale ssh "$account@$peer" -N -o ExitOnForwardFailure=yes \
  -L "127.0.0.1:47990:$peer_ip:47990"
```

Open `https://localhost:47990` in the client browser, create credentials for this temporary session, add the Spark's Tailscale IPv4 manually in Moonlight, then enter Moonlight's displayed PIN in Sunshine. Select **Private test screen**. Check the animation and input counters, record received and rendered FPS in the client's overlay, disconnect, and reconnect while the session is running. Start at 4K60. The other presets are `1440p120` and `4k120`.

On the Spark run `sudo -H "$stream" stop`, then `sudo -H "$stream" diagnose`. A systemd deadline bounds each session to 30 minutes. Stop the client SSH tunnel when finished. Pairing credentials are temporary. Private diagnostic snapshots live under `/var/lib/sparkwerx-stream`. The report emits selected event names and numeric measures. Record client FPS separately from the canvas submission rate and keep raw session logs private.

## Verify a saved changing-frame capture

On a machine with access to the private capture directory, build the portable verifier and decode the H.264, HEVC and AV1 elementary streams with FFmpeg. Use the matching preset. The original PR7 producer's outputs use the legacy receipt format.

```sh
nix run .#sparkwerx-capture -- verify "$capture_dir" --preset 4k120 --legacy
```

The verifier checks decoded geometry, packet/frame ordering, and repeated transitions between the recorded red and green test frames across all three codecs. A richer per-packet receipt also binds the expected input bytes by SHA-256. The result describes the supplied files. Producing fresh no-network changing-frame recordings on this server version and measuring a paired client's displayed FPS are separate hardware acceptance steps. [Capture format and verifier](../desktop/capture/README.md)

## Verification of the rewrite

On 2026-11-29 the ARM64 Nix build produced the private Sunshine executable, a native `sm_121` CUDA image, the Hyprland compositor and the installed stream launcher. The Wayland client/server fixture passed keyboard, modifier, pointer, scroll, teardown and invalid-session cases. The packaged Hyprland parser accepted all three presets. All eight saved-capture tests passed on ARM64 with the locked FFmpeg, including actual encode/decode for three codecs and rejection of static video and inconsistent packet boundaries.

An ARM64 QEMU guest with no external NIC exercised the packaged nftables 1.1.7 rules across synthetic LAN, Tailscale and loopback interfaces. All 36 IPv4/IPv6 TCP/UDP probes passed, including loopback administration and cleanup that preserved an unrelated table. [Network fixture](../tests/test_desktop_stream_netns.py)

An unprivileged ARM64 systemd 252 test constructed the factory and headless cold-boot job graphs. It retained Dashboard Admin, Docker, Tailscale, NVIDIA persistence and the rollback timer, and scheduled GDM and the Dashboard GUI only in the factory graph. Removing the Dashboard conflict in a negative control scheduled the GUI in headless mode. Runtime timer expiry, real console recovery, GPU rendering, pairing and client reconnect still need a run on the target DGX OS release.

## Evidence carried forward

| Legacy observation | What still needs to be repeated |
| --- | --- |
| Factory-to-headless mode switching preserved the separate Dashboard Admin and management services. [Original transition](https://github.com/armenr/sparkwerx/blob/fd5cf97b50dacac4692f270aeb76cd6acd4b6d5d/root/desktop/validation/2026-09-05-confirmed-headless-integration.md) | Test both directions on this implementation and rehearse expiry without a live SSH session. |
| A one-boot trial enabled KMS and a later ordinary boot restored factory KMS. An ordinary persistent boot on kernel 6.17.0-1031-nvidia and driver 580.173.02 reported KMS enabled. [One-boot trial](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/root/graphics/validation/2026-09-06-kms-test-boot.md) · [Persistent boot](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/root/graphics/validation/2026-09-22-persistent-kms-host.md) | Boot the factory-off fallback from the physical console. Requalify the new controller on the exact OS/GRUB layout. |
| Sunshine 2026.516.143833 with Hyprland 0.56.2 captured changing 4K frames through Wayland and CUDA. H.264, HEVC and AV1 NVENC samples decoded locally. [Frame capture](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/remote-desktop/validation/2026-09-07-sunshine-frames-host.md) | Verify the same decoded changing frames on the pinned current release and factory driver. |
| A Mac client received, decoded and rendered 4K HEVC at 32.44 FPS. A separate 4K120 trial had roughly 114–120 canvas submissions/s, around 46 ms mean host processing time and a user-observed frozen reconnect. [Client overlay](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/remote-desktop/validation/2026-09-07-moonlight-client.md) · [Reconnect timeline](https://github.com/armenr/sparkwerx/blob/d7fbd9dfe0dd2f661f6e77ea83e4ad23c92aa139/remote-desktop/validation/2026-09-23-moonlight-reconnect.md) | Reconnect with working input and changing client video, then measure client-rendered FPS for each preset. The cause of the freeze is open. |

## Pinned sources and patches

On 2026-11-29 the locked Nixpkgs Sunshine release matched upstream stable 2026.914.233613 (`63d35f702ee9e362e43263742981836ec0710384`), and Hyprland matched upstream stable 0.57.2. Moonlight Qt 6.2.0 was the upstream client release. Operators install Moonlight on the viewing device. The ARM64 server reuses the Nixpkgs source, Web UI and FFmpeg recipe. CUDA 13.0 targets the GB10 `sm_121` architecture. The Spark supplies its vendor display driver. [Sunshine release](https://github.com/SunshineStream/Sunshine/releases/tag/v2026.914.233613) · [Hyprland release](https://github.com/hyprwm/Hyprland/releases/tag/v0.57.2) · [Moonlight release](https://github.com/moonlight-stream/moonlight-qt/releases/tag/v6.2.0)

| Local patch | Qualification and removal condition |
| --- | --- |
| [Private Wayland input](../desktop/sunshine/private-session.patch) replaces the upstream Linux input backend in this optional package. The adapter reuses the release's MIT-licensed Linux keyboard translation. | Run the private Wayland protocol fixture and a real paired-input trial. Retire this patch when an upstream backend provides equivalent keyboard and pointer input confined to the explicit compositor and output. |
| [GB10 CUDA selection](../desktop/sunshine/gb10-cuda.patch) selects native `121-real` in the pinned Sunshine build. | The derivation checks the compiled CUDA object for native `sm_121` code. Retire the patch when upstream honors the requested CMake architectures and the same binary check passes. |

The server build also checks for the CUDA conversion and private input objects, the encoder symbol, installed shaders, and Web UI. Its protocol fixture exercises key mapping, pointer actions and refusal of an unexpected output or missing compositor protocol. Re-run those checks on each update and repeat the physical acceptance steps before declaring a new driver/package pair qualified. [Dependency policy](dependencies.md)

# Existing-pair acceptance

On November 29, 2026, the public `sparkwerx onboard --apply` command commissioned two physical NVIDIA DGX Sparks over the existing port 0 cable. Each GB10 had previously passed the local cuBLAS test with all 1,048,576 float results checked. The control workstation used separate Tailscale SSH logins. NCCL used both ConnectX-7 paths for the payload.

| Observation | Pilot | Sibling |
| --- | --- | --- |
| DGX OS | 7.5.0 | 7.6.0 |
| Kernel | 6.17.0-1031-nvidia | 7.0.0-1019-nvidia |
| NVIDIA driver | 580.173.02 | 580.178.04 |
| CUDA runtime and driver API | 13.0 | 13.0 |
| NCCL | 2.32.7 | 2.32.7 |
| Negotiated socket rate | 200 Gb/s | 200 Gb/s |
| Rank transport | NET/IB, RoCE v1, GID index 0 | NET/IB, RoCE v1, GID index 0 |
| Peer send / receive channels | 2 / 2 | 2 / 2 |
| First HCA TX / RX delta (bytes) | 18,007,208 / 18,006,836 | 18,006,836 / 18,007,208 |
| Second HCA TX / RX delta (bytes) | 18,005,356 / 18,005,504 | 18,005,504 / 18,005,356 |
| Eight timed 4 MiB all-reduces | 11.280 ms | 11.341 ms |

Both ranks verified every element of the reduced vector. Dividing the 32 MiB timed payload per rank by the slower rank's elapsed time gives **2.96 GB/s** application-level throughput for this short commissioning check. The per-HCA values are port-counter observations. The sibling had the vendor advisory mitigation `kho=off` active for its installed kernel. [NVIDIA advisory](https://forums.developer.nvidia.com/t/dgx-spark-update-advisory/383254)

The selected interfaces had no assigned IP addresses during the accepted run. The RoCE v2 queue pair could not reach its peer using the default link-local GID. Selecting their common layer-2 RoCE v1 mode and bounding the two ranks' buffers to fit the existing 8 MiB locked-memory limit let both ranks complete with ordinary user privileges. The settings apply only to the short-lived qualification workers.

The subsequent `onboard --plan` with reversed node order reported `Configuration plan: no-change` and a current receipt. The NCCL binaries were built against each Spark's factory CUDA 13.0.88 toolkit in separate user-owned venvs. This observation covers the existing fleet. Repeat the same sequence after the pilot's factory recovery to qualify the cold rejoin.

## After an ordinary pilot reboot

Tailscale SSH reconnected to the pilot with a new kernel boot ID. Its single-node plan verified the existing venv and reported zero changes. Its standalone GPU check verified all 1,048,576 floats. The first pair plan found no current receipt for the new boot.

At revision `528c313`, the Mac ran `nix run . -- onboard --apply` with both destinations. The ranks discovered matching RoCE v2 GIDs at index 3. Each rank reported two NET/IB send and two receive channels, with all 1,048,576 reduced values correct. The slower rank completed eight 4 MiB reductions in 3.098 ms, equivalent to 10.83 GB/s of timed payload per rank.

| Counter increase in bytes | Pilot TX / RX | Sibling TX / RX |
| --- | --- | --- |
| First HCA | 18,298,604 / 18,298,520 | 18,298,524 / 18,298,604 |
| Second HCA | 18,296,716 / 18,296,388 | 18,296,388 / 18,296,716 |

The flake's subsequent reversed-order plan verified both venvs, reported zero configuration changes and found a qualification receipt for the current boot. These short measurements describe the commissioning workload on the observed fabric configurations.

A later run in the same boot at revision `70a3b84` selected RoCE v1 at index 0. It again verified both ranks and both hardware paths, completing eight reductions in 3.136 ms on the slower rank. This revision binds each rank's receipt to a digest of its eligible GID mappings. The reversed-order plan reread those mappings and reported a current receipt and zero changes.

## One portable NCCL build on both Sparks

At revision `36126fa`, the workstation ran the public `./sparkwerx onboard --apply --runtime-bundle DIR` command against both physical Sparks using the existing fabric. Both Sparks installed NCCL 2.32.7. Each `libnccl.so.2` matched the selected bundle's library SHA-256, `bd7688f7042ce0938fc3a67d41678e0e37e27365a8ac0fdd2ae9608373669956`.

Both ranks completed eight 4 MiB all-reduces over RoCE v1 at GID index 0. Each rank verified all 1,048,576 float results and reported two send channels and two receive channels over `NET/IB`. Both physical HCAs carried traffic. The table sums their byte-counter increases on each rank.

| Rank | Transmitted bytes | Received bytes |
| --- | ---: | ---: |
| 0 | 36,012,860 | 36,012,932 |
| 1 | 36,012,936 | 36,012,860 |

The subsequent read-only plan selected the same bundle and reversed the two destinations. It reported `Configuration plan: no-change` and `Qualification record for this boot and setup: present`. This run qualifies workstation deployment to an existing pair. Fresh on-box setup remains a separate hardware qualification. [Runtime bundle procedure](cluster-onboarding.md#select-a-portable-nccl-runtime)

## On-box preview on the existing fleet

Both ordinary accounts cloned revision `1ddb1b6` into temporary directories on their own Sparks and ran `./sparkwerx setup --plan`. The pilot previewed the first-member role and the sibling previewed standalone. Both plans recognized their GPU runtimes and returned zero runtime changes. Factory firmware discovery identified NVIDIA Founders Edition hardware, an active AC supply and three cached update offers per node. [Firmware evidence](firmware.md)

The full baseline plans returned `insufficient`. The sibling had no Nix installation and its system manager reported `starting` while graphics and firmware services were running. The pilot retained a legacy Nix installer receipt with different planner settings. On both Sparks Tailscale SSH started a child of the active daemon in a separate login session scope. Earlier service inspection treated this child as a separate daemon. These findings came from read-only plans before local role activation.

Graphics preflight confirmed the factory NVIDIA userspace on both Sparks. The pilot's earlier headless setting left GDM inactive. The sibling's active GDM runtime policy disabled Wayland. Both retained the native Ubuntu on Xorg entry and the executables needed for the guarded greeter trial. A successful physical login requires its own observation. [Local sessions and fallback](local-sessions.md)

## Standalone, first member and direct join from the public checkout

On November 29, 2026, both ordinary accounts ran the wizard from public revision `d3b86cd20f194767774b07a766ee736e4e81d0a0`. The sibling's full factory plan completed and identified the software it would install. We used `--cluster-only` for the physical commissioning rehearsal to preserve the existing account environments, Tailscale enrollments and factory services.

1. On the pilot, `setup --apply --cluster-only --role standalone` verified 1,048,576 local floats. The subsequent standalone plan reported zero changes.
2. On the same pilot, `setup --apply --cluster-only --role first` verified the local GPU again and issued its cluster ID, hardware fingerprint, port 0 and assigned login. The joining Spark used that handoff directly.
3. The joining Spark verified its own GPU, then ran eight 4 MiB reductions with the first member over the attached cable. Each rank verified all 1,048,576 values, negotiated RoCE v1 at local GID index 0 and reported two send and two receive NET/IB channels. Both HCAs carried traffic on both machines.
4. The wizard wrote and reread matching membership evidence on both Sparks. The saved-role plan on the joining machine and the independently invoked workstation join plan both reported `Join plan: no-change`. The workstation used the first member's assigned login from the handoff and confirmed a current qualification record.

| Direct join rank | Timed reductions | Transmitted bytes | Received bytes |
| --- | ---: | ---: | ---: |
| Joining Spark, rank 0 | 2.987 ms | 36,012,636 | 36,013,304 |
| First Spark, rank 1 | 2.982 ms | 36,013,304 | 36,012,640 |

The workstation retained both matching receipts, the private recovery handoff and a copy of the selected portable NCCL library verified against its SHA-256. This records the pre-wipe pair. Full application installation, physical desktop logins and rejoin after factory recovery have their own acceptance checks. [Recovery procedure](factory-recovery.md)

At `bde6338`, the joining Spark's full setup plan selected the release's `#nccl-portable`. Its cluster-only plan verified the installed runtime. The workstation repeated the role-aware join with the archived bundle. Both GPUs verified all 1,048,576 results over two send and two receive NET/IB channels per rank. Eight 4 MiB reductions took 3.034 ms on the slower rank. The workstation and joining Spark both reread the new receipt and reported `Join plan: no-change`.

The joining Spark separately reported `Local setup plan: insufficient` because its existing Tailscale 1.102.4 service had `NeedDaemonReload=yes` in systemd. It was active, enabled, and reachable over SSH. After the sibling rebooted, the unit reported `NeedDaemonReload=no` and its local GPU passed again. [Management inspection](management-bootstrap.md#enroll-from-the-spark-console)

## Physical cold rejoin and pilot reboot

On November 29, 2026, the recovered first member returned to the factory graphical desktop on DGX OS 7.6.0. The new ordinary account reproduced the original cluster UUID, physical GB10 and port 0 handoff. Pinned Nix 2.36.0 and Tailscale 1.104.7 were active. The workstation verified the replacement's assigned DNS, stable Tailscale ID and Unix account after the tailnet administrator restored its machine tag and permitted that account in the SSH rule. The local `--cluster-only` setup plan returned no changes.

The pre-wipe role transitions ran at `d3b86cd`. Two fixes encountered on the stock image brought the recovery checkout to `cb7257f` with the original portable NCCL 2.32.7 runtime. The independent workstation used `qualify` for the pilot and `cluster join --plan`, `--apply`, then `--plan` in first/join order. Only the pilot rebooted between the first two runs below. Its enrolled identity persisted, its boot ID changed, and the surviving member's boot ID stayed the same.

| Workstation run | RoCE version | Slowest rank, 8 × 4 MiB | Rank 0 TX / RX bytes | Rank 1 TX / RX bytes |
| --- | --- | ---: | ---: | ---: |
| Cold rejoin, `cb7257f` | v1 | 3.047 ms | 36,012,716 / 36,012,340 | 36,012,340 / 36,012,716 |
| After pilot reboot, `cb7257f` | v2 | 3.931 ms | 36,649,072 / 36,648,912 | 36,648,912 / 36,649,072 |
| Integrated delivery, `eb83947` | v2 | 2.933 ms | 36,589,004 / 36,589,088 | 36,589,088 / 36,589,004 |

Each run verified 1,048,576 reduced values **on each GPU**, two send and two receive NCCL NET/IB channels per rank, and increasing TX and RX counters on each of the two selected HCAs per node. The table sums those hardware counters per rank. The timing covers eight reductions and is a functional qualification measurement.

On the new boot, the previous proof required renewal. After the collective, both accounts returned the same fresh receipt for their original roles, partner and socket. Every repeat join plan reported `no-change`. The integrated delivery used the normal workstation command with the verified installed runtimes. After reboot the factory display manager, Nix socket and Tailscale service were active. The NVIDIA telemetry service was disabled and inactive, and both optional consent markers were absent.

This rehearsal covered cluster-only commissioning. Initial setup on the recovered Spark used manually verified LAN SSH. The first-contact trial with no prearranged LAN session and the physical Hyprland/Noctalia logins have separate acceptance. [First contact](https://github.com/armenr/sparkwerx-next/issues/10) · [Graphical baseline](https://github.com/armenr/sparkwerx-next/issues/3)

## Enrolled pair and full setup refusal

The workstation tested revision `20946b95da069f3bf92dc410273d61fb048c17c0` on the existing two Sparks. Both physical GPUs, boots and installed runtime fingerprints still matched the earlier records. The eligible RoCE GID sets had changed on both members. The preflight reported zero configuration changes and requested fresh qualification. The public `cluster join --apply` ran eight 4 MiB all-reduces over RoCE v1 and NVIDIA NET/IB. Each rank verified 1,048,576 values, reported two send and two receive channels, and showed TX and RX traffic on both HCAs. The slower rank took 2.954 ms for the eight reductions. Both nodes returned matching fresh receipts and the repeat `cluster join --plan` reported `no-change`.

The full-setup refusal was exercised separately through the public wizard in a disposable two-member fixture. A pre-existing ChatGPT desktop launcher caused the ordinary account preflight to refuse installation. Both members retained their records and receipts, and the fleet plan stayed at `no-change`. Removing the conflict allowed the first member to complete full setup and its GPU check. Other cases covered failed management repair, failed GPU qualification, a changed boot and changed runtime. The combined source suite ran 394 tests with two conditional skips. The Darwin packaged operator check and GitHub ARM64 operator check passed. [Readiness regressions](../tests/test_setup.py) · [ARM64 check](https://github.com/armenr/sparkwerx-next/actions/runs/46288336407)

As a control for the private handoff, a fresh workstation client used the earlier, independently verified enrollment record for the recovered Spark. The public verifier matched its actual account and device. With a stale expected device ID, the verifier rejected both the SparkWerx-managed pilot and the sibling with its distribution Tailscale provider. Each invocation used an empty client profile, no user SSH config or agent, and the current host key supplied by the authorized Tailscale client. These checks cover the previously verified enrollment and stale identity controls. [Console procedure](management-bootstrap.md)

### Physical console handoff

On November 29, 2026 at 17:25 UTC, the attended replay passed on the enrolled pilot at `20946b95da069f3bf92dc410273d61fb048c17c0`. The operator used the private `management handoff` values from the Spark. On the authorized Mac, `management verify` opened a fresh Tailscale SSH session and matched the effective Unix account, assigned DNS name and stable device ID. The Mac used an empty temporary profile with no saved SSH host details or agent. The private receipt recorded the revision, successful exit and isolated profile. First contact beginning with an unenrolled Spark on stock media remains open in [issue #10](https://github.com/armenr/sparkwerx-next/issues/10).

## Recovered pilot graphical preview

The workstation reverified the enrolled device and ordinary Unix account, then ran the public full first-member plan on the pilot at `20946b95`. Its management, setup, session and firmware code matched the reviewed `8df9f93` checkout. The pilot’s saved cluster-only role was ready, and its live GPU and recorded partner matched the recovery packet. The account had no Home Manager generation or pending transaction. Nix 2.36.0 and its local daemon were verified.

The full plan returned `insufficient`. The systemd-managed Tailscale service was active, enabled and current, but the ownership check refused a legitimate SSH process tree. The service’s main process had a root `be-child ssh-monitor` child in the same service cgroup. Its declared UID matched the ordinary SSH user. The unprivileged `be-child ssh` worker was the monitor’s child in that user’s logind session scope. The existing check required the worker to be a direct child of the main process. The next test must recognize that specific topology and retain refusal of an unrelated daemon. [Provider ownership](../bootstrap/management.py) · [Setup acceptance](delivery-proposal.md#graphical-pilot-acceptance)

Factory GDM was active, with runtime Wayland selection disabled. The additional sessions were unregistered. The ordinary-user graphical preflight verified the GB10 userspace, and its kernel modeset observation remained unknown. The selected physical route was a guarded greetd trial with recovery to GDM. The factory firmware provider was ready with ten reported devices and zero offered targets. Its enabled stable catalog was about three hours old. The AC state was unknown and the firmware schedule was unenrolled. These are pre-installation observations. [Graphical trials](local-sessions.md) · [Firmware pilot](firmware.md#observe-a-check-only-pilot-in-gnome)

The workstation repeated the same full setup preview at `0c80ad4fa25d6909961bdb498bb1f789e2e4c40b` after verifying the same account, enrolled device, first-member GPU and stored partner. The management provider recognized the legitimate monitor and session worker. The public plan reported verified management, a proposed account environment, check-only firmware enrollment, desktop policy and session registration, and the selected portable GPU runtime. It returned `Local setup plan: changes` with exit 0. The pilot retained cluster-only readiness. The workstation also staged the selected graphical package cache in the ordinary account, where Nix verified contents and signatures for all 537 store paths. Full setup, physical logins and pair requalification were pending at the time of this preview. [Fix and regression](https://github.com/armenr/sparkwerx-next/commit/b28b1b0) · [Pilot acceptance](delivery-proposal.md#graphical-pilot-acceptance)

## Full graphical installation on the recovered pilot

On November 29, 2026 at 20:20 UTC the recovered first member completed `./sparkwerx setup --apply --role first` at `67afd9ddaf35a2198fd5d134fa71df7efb8d4b28`. The wizard exited successfully. The first member recorded full readiness and the sibling retained cluster-only readiness. The ordinary account ran Codex CLI 0.172.0 and Claude Code 2.1.326. GLib resolved both desktop callback schemes to their installed launchers. Session registration matched the Nix output and factory GDM was active. The public greeter plan confirmed that GDM explicitly disabled Wayland and that the Ubuntu on Xorg menu entry and native Xorg tools were present. It selected the guarded greetd route with a ten-minute fallback. A repeat full setup plan requested a privileged read of the loaded AppArmor profiles. The separate SSH session required attended sudo for that read. The frozen source suite passed 406 tests with two conditional skips. [ARM64 operator check](https://github.com/armenr/sparkwerx-next/actions/runs/46305206200)

The pilot passed standalone cuBLAS qualification. The first fleet join plan found the fabric and runtime current and requested fresh proof for this setup. The public join command then completed eight 4 MiB NCCL 2.32.7 all-reduces over RoCE v2. Both GB10s verified 1,048,576 values. The slower rank completed the eight reductions in 2.946 ms. Each rank recorded two send and two receive NET/IB channels. Both accounts held matching receipts and the repeat join plan reported `no-change`. [Pair qualification procedure](cluster-onboarding.md)

The firmware schedule matched the frozen check-only package. Systemd reported its first daily check due November 30 at 09:00 UTC. At the post-install observation, the timer was active and its first report was pending. The pilot was at the factory login screen. Physical assistant sign-in and callback delivery, the two additional graphical sessions, return to factory GDM and desktop notification of a genuine firmware event have separate acceptance records. [Graphical acceptance](https://github.com/armenr/sparkwerx-next/issues/3) · [Firmware acceptance](https://github.com/armenr/sparkwerx-next/issues/8)

## Remote graphical checks on the installed pilot

On November 29, 2026 the ordinary account exercised the installed packages at `67afd9d` on the recovered Spark. Factory GDM was at its login screen. The tests used temporary displays, private home directories and private session buses.

| Check | Observation on the Spark |
| --- | --- |
| Desktop launch and callback registration | The installed ChatGPT and Claude launchers each opened a window. After both applications exited, `gio open` on `codex://` and `claude://` reopened the corresponding windows. Two renderers per application matched the expected executable and ancestry and ran with seccomp filtering, no new privileges and a nested PID namespace. |
| Signed-out controls | Clicking ChatGPT’s **Continue to sign in** opened an HTTPS link to `chatgpt.com` in the test account’s browser handler. Claude’s **Get started** changed its welcome screen. The handler received no Claude browser request during the ten-second observation. Both vendor sign-ins and their authenticated callbacks remain open. |
| Desktop components | Factory GNOME Shell started on a private Wayland socket. On a separate software-rendered Wayland display, the Noctalia launcher opened and closed with observable pixel changes. Luciole opened a visible window for the test folder and closed. The packaged Hyprland configuration parsed. SSH lacked access to the buffer allocator Umbriel needed, and the isolated Hyprland launch could not start. Physical GNOME, Hyprland and Noctalia logins, portals, lock/unlock and return to GDM still need an attached-seat trial. |
| GPU rendering | The factory EGL driver rendered two colors offscreen on the NVIDIA GB10. Both pixel readbacks matched. This test measured the GPU separately from the desktop applications. |

A fresh two-GPU all-reduce verified 1,048,576 values on each Spark over eight 4 MiB RoCE v2 reductions. The slower rank took 3.105 ms. Both members saved the same receipt. Two read-only join plans initially reported the proof absent because live RoCE GID fingerprints differed on both nodes. The boot, runtime and fabric configuration still matched. Subsequent sequential and concurrent surveys matched the recorded fingerprints, and the final public `cluster join --plan` reported current proof and zero changes without another apply. The cause of the temporary difference is unknown. [Pair qualification](cluster-onboarding.md)

The check-only firmware discovery found ten devices and zero offered updates. The packaged notification watcher ran as the ordinary account through a full polling interval. It received no reportable event. The enrolled timer was active and pointed to the frozen check command, with its first run due November 30 at 09:00 UTC. Systemd flagged both units for a daemon reload, and the ordinary SSH session required attended sudo for the packaged repair. The scheduled report and delivery of a genuine notification remain open. [Firmware pilot procedure](firmware.md#observe-a-check-only-pilot-in-gnome)

## Attached console on November 30

The owner logged into Ubuntu GNOME through factory GDM on the recovered pilot. Both ChatGPT and Claude opened on the monitor. The physical session used X11. Both applications had ordinary-account renderer processes with seccomp filtering, no new privileges and nested PID namespaces. The firmware notification watcher was running in that login. A later firmware status read found the exact enrolled check-only timer current and due at 09:00 UTC. The oneshot had no recorded start or exit at that observation. Vendor account sign-in, authenticated callback delivery and a notification for a genuine firmware event remain open.

| Display test on the recovered pilot | Observed result |
| --- | --- |
| Factory boot and first guarded Noctalia greeter trial | GDM offered GNOME, GNOME Classic and Ubuntu. A privileged read found NVIDIA DRM modesetting off. The NVIDIA card had no connectors and only the simple framebuffer exposed an active output. The trial lost HDMI when wlroots could not open the selected NVIDIA KMS device. The independent rollback timer was armed. The operator restored GDM over SSH and the owner saw the NVIDIA screen again. |
| Same factory kernel and initrd with one diagnostic boot option | The owner authorized one pilot reboot with `nvidia-drm.modeset=1`. GRUB consumed its one-shot selection. The GB10 exposed an enabled HDMI connector with 26 modes. Factory GDM offered **Hyprland (SparkWerx)** and **Noctalia (Umbriel)**. The normal boot default remained Ubuntu and the temporary entry was removed. |
| Desktop sessions selected in factory GDM at `67afd9d` | The owner signed into both native Wayland sessions, opened a terminal in each and logged out with `loginctl`. Super+Enter opened the Umbriel terminal and Super+Q opened the Hyprland terminal. Umbriel used NVIDIA EGL. Noctalia Shell and Luciole both reported an EGL display initialization error, leaving the desktop bare. |
| Guarded Noctalia greeter at `67afd9d` on the KMS-enabled boot | The frontend connected to its Wayland compositor and loaded its assets. The owner saw grey, multicolored static. The operator restored GDM and verified its active factory greeter and boot selector. The owner also reconnected HDMI around the recovery. |
| Corrected physical greeter at `d381d01` | The owner saw the Noctalia chooser on HDMI and authenticated into Noctalia. The greeter reported NVIDIA EGL and a presented frame. The link was running at 3840×1080 at 120 Hz. The same display also advertised 5120×1440. The trial used the selected output mode. |
| Full Noctalia desktop and Files at `d381d01` | The owner saw the welcome screen, top bar and menus, and opened Luciole Files with Super+E. From the active Umbriel Wayland login on seat0, the packaged `sparkwerx sessions verify` passed. It identified the NVIDIA GB10 renderer, a responding Shell, the file manager, the Umbriel screencast backend and the Luciole file chooser backend. |
| Timed recovery at `d381d01` | The owner saw the login screen return after the ten-minute trial. The packaged greeter status confirmed Ubuntu GDM active and selected for graphical boot. Logind showed its factory greeter on the physical seat, the alternate manager was inactive and the recovery timer had retired. |

The factory NVIDIA Wayland EGL library needs `libwayland-server.so.0`. It failed to load inside the original Nix client environment. The corrected flake exposes that single library from the matching Nix Wayland package to both greeter and desktop clients. The physical run above used these corrected packages on the same one-boot KMS test. The next normal boot uses the NVIDIA factory policy. [Graphics fix and test results](https://github.com/armenr/sparkwerx-next/pull/14)

Remaining attached-seat checks include using a portal file dialog, sharing a changing frame, locking and unlocking, and exercising the corrected Hyprland session. Test Ubuntu on Xorg through the alternate manager and sign into GNOME after recovery before considering a persistent greeter selection. A fresh factory deployment also needs a repeatable choice for NVIDIA modesetting across boots.

The configured ordinary administrator now has the owner-requested SparkWerx passwordless sudo rule on the pilot. The operator verified UID 0 from a fresh Tailscale SSH session while bypassing cached sudo credentials, checked the exact installed rule and its root ownership and 0440 mode, and validated the full policy with `visudo`. The Nix-packaged policy preview recognized the installed rule and reported no changes. [Configurable wizard policy](https://github.com/armenr/sparkwerx-next/pull/13)

The owner also saw repeated **Activation of network connection failed** alerts, including at GDM. During a five-minute observation, NetworkManager made four failed IP configuration attempts on each of the two Ethernet interfaces selected for the cable. Their active runtime profiles had autoconnect and automatic IPv4 and IPv6 enabled. Wi-Fi stayed connected and NetworkManager continued reporting full connectivity. The exact timing of an on-screen alert was unavailable. [Direct-link follow-up](https://github.com/armenr/sparkwerx-next/issues/15)

After the trial, the frozen fleet command requalified the same two GB10s. Both verified 1,048,576 floats in eight 4 MiB RoCE v2 all-reduces. The slower rank took 3.078 ms. Both members stored the same fresh receipt. Pair qualification on a new boot established `cluster-only` readiness. The pilot's earlier full software installation and its later attached-desktop verification are recorded separately. An immediate read-only plan found zero fabric or runtime configuration changes, but both live RDMA address fingerprints differed from the newly accepted receipt, so the plan requested fresh evidence. [Cluster receipt diagnostics](https://github.com/armenr/sparkwerx-next/pull/11)

During a subsequent five-minute sample, both Sparks exposed only RoCE v1 when the selected interfaces were disconnected in NetworkManager. RoCE v2 became available during IP setup and the saved address fingerprint matched while it was available. From 08:07 to 08:12 UTC, eight public fleet plans all reported zero configuration changes. Three found the proof current and five requested fresh qualification. Consistently current proof across these cycles is still open. [Direct-link measurements and acceptance](https://github.com/armenr/sparkwerx-next/issues/15) · [Disposable NetworkManager rehearsal and physical trial criteria](direct-link-rehearsal.md)

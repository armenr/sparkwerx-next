# Recover one DGX Spark

Use the NVIDIA Founders Edition recovery procedure to start from a vendor image and reproduce a SparkWerx release on one physical machine. On November 29, 2026, both nodes identified themselves as NVIDIA-built DGX Sparks with P4242 boards. Confirm the target's chassis label when selecting the physical box. An OEM-branded Spark requires the image supplied by that manufacturer. [NVIDIA system recovery](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Choose the target

**The pre-wipe pair passed. The owner approved factory recovery of the pilot only.** At `d3b86cd`, the pilot completed standalone commissioning and became the first member. The sibling joined, and both nodes recorded the same GPU proof. The workstation saved the private handoff, membership evidence and exact runtime for recovery. Keep the sibling available while rehearsing the pilot's USB restore, first boot and rejoin. [Pre-wipe evidence](qualification.md#standalone-first-member-and-direct-join-from-the-public-checkout)

Before wiping, keep the following on the management workstation or other private storage outside the pilot.

- The selected SparkWerx Git revision and the exact runtime bundle used for acceptance, including its manifest and library SHA-256. Save the OS, kernel, driver and firmware observations. Record the cable port, negotiated rate, rank results, transport channels, counter deltas and timed workload from the accepted pair.
- For a declared pair, save the cluster UUID, which physical Spark has role `first`, which has role `join`, both GPU identity digests, the shared QSFP socket and the verified setup scope on each member. Save the full handoff `UUID/FIRST_GPU_DIGEST/PORT` and each machine's authorized Unix account and assigned Tailscale DNS name. The display name alone cannot reconstruct the cluster UUID.
- Verify the role-aware pair before the wipe with `./sparkwerx cluster join --plan "$FIRST_LOGIN" "$JOIN_LOGIN"` from the pinned workstation checkout. Add `--runtime-bundle "$NCCL_BUNDLE"` when selecting that artifact. Look for a current qualification receipt and `Join plan: no-change`. Plain `onboard` can qualify a pair with no role declarations. If that is the only evidence available, establish and verify the intended first/join pair before treating the rehearsal as a rejoin. A genuinely standalone Spark needs just its single-node plan and GPU result.

If the original handoff was lost, read the existing ordinary account's declaration on each member from the checkout before proceeding. This prints only the fields needed for the private recovery record. Compare the UUID and port across the two records. Each `partner` must match the other's `gpu`. The `first` member's `gpu` supplies the middle field of the handoff. New installations rebuild runtime and membership evidence from the hardware.

```sh
python3 -B - <<'PYTHON'
from lib.setup_state import read
s = read()
if not s:
    raise SystemExit("No role declaration for this account")
for key in ("role", "ready_scope", "cluster", "gpu", "partner", "port"):
    print(key, s[key])
PYTHON
```

Confirm console access and who can approve a new Tailscale device. Save any specific legacy diagnostics the owner wants. The rehearsal assumes disposable testbed work data. Record the recovery outcome before a separate OTA trial. [Post-reboot checks](cluster-onboarding.md#recheck-after-a-reboot)

## Prepare the USB on the Mac

1. Get a disposable USB drive with at least 16 GB, a display, and a keyboard that plugs directly into the Spark. Use the official [DGX Spark recovery download](https://www.nvidia.com/en-us/drivers/dgx-spark-recovery-software/). On November 29 NVIDIA listed archive version **1.155.49**, dated October 21, 2026, at 5.9 GB. Record the archive version and a local SHA-256; when NVIDIA supplies an expected digest, compare it. Archive and DGX OS version numbers are different.
2. Extract the downloaded `.tar.gz` on the Mac. Run the included `CreateUSBKeyMacOS.sh` with administrator privileges as instructed. Check the selected USB device by name and capacity before confirming. Creating the key erases that USB drive. Label the finished media with its image version. [Media creation instructions](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

The staged Founders Edition 1.155.49 download for this rehearsal was 6,372,258,034 bytes. Its locally computed SHA-256 was `43ba19088676550a76c1a25cd9aa25cbb01cbd6bab572b0d8b391a8b6f4b5de7`. All 255 files listed in the archive's NVIDIA `checksum.txt` matched after extraction. This records the media used for comparison on rejoin. [Official download](https://www.nvidia.com/en-us/drivers/dgx-spark-recovery-software/)

Inspection of the image's ext4 filesystem found CUDA 13.0.88 with `sm_121` support, GCC 13.3, GNU Make 4.3, Python 3.12.3, the CUDA runtime and cuBLAS, and the mlx5 RDMA userspace provider. On disposable ARM64 Linux the extracted Python created and ran a pip-free venv, and the extracted compiler listed the GB10 target. OpenSSH socket activation is enabled in the image. Tailscale requires enrollment after first boot. These image checks precede the physical cold-start test.

For the pilot rehearsal the Mac wrote the 1.155.49 key, remounted it read-only, verified all 255 payload hashes and checked the EFI recovery marker before ejection. The archived SparkWerx checkout repeated the role-aware pair plan with the saved runtime and again reported a current receipt and zero changes. Record the console recovery result and the fresh pair proof separately. [Recovery work item](https://github.com/armenr/sparkwerx-next/issues/1)

## Restore the selected Spark

1. Disconnect external storage from the target Spark. Attach the display and wired USB keyboard and insert the recovery USB. For the pair rehearsal, disconnect the direct link from the target until the wiring checkpoint.
2. At power-on, hold **Esc** or **Del** to enter UEFI. Under **Save & Exit**, restore defaults, confirm, and save and reset. Hold **Esc** or **Del** again during the restart to re-enter UEFI.
3. On the same UEFI page, use **Boot Override** to select the USB drive. If the listed drive boots the installed OS instead, NVIDIA documents a conditional Secure Boot workaround. Follow that section only if needed and verify Secure Boot after recovery. [UEFI instructions](https://docs.nvidia.com/dgx/dgx-spark-uefi/save-exit-tab.html)
4. In the recovery environment, advance from the welcome screen. **START RECOVERY is the destructive checkpoint.** It reflashes the internal SSD and restores the factory software and firmware. Verify the physical target and the owner's wipe authorization before selecting it. The exit option is available on that screen. Let the process finish, review its result, and restart when prompted. [Recovery screens](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Prove the cold start

The pilot booted the stock desktop after recovery from the 1.155.49 key. A console-verified SSH host key led to the new ordinary administrator. The hardware probe matched the pre-wipe GB10 identity and observed a different boot. DGX OS 7.6.0 reported kernel `7.0.0-1019-nvidia` and driver `580.178.04`. Both optional telemetry consent markers were absent and the service was disabled and inactive.

On this installation, `/etc/dgx-release` supplied `DGX_SWBUILD_VERSION` before any OTA update. The pre-wipe revision read only `DGX_OTA_VERSION`. Recovery revision `2abae13` adds the factory-build fallback to that revision's shared probe. The local package index listed 547 upgradable packages and the current firmware metadata showed zero offers. Record this checkpoint before applying elective updates so a later comparison can identify changes to the driver, kernel or fabric. [NVIDIA update procedure](https://docs.nvidia.com/dgx/dgx-spark/os-and-component-update.html)

Complete NVIDIA first boot on the pilot. Create the standard local administrator `sparkle` and set the pilot’s intended hostname. The private recovery record contains the old Unix login. Use the newly verified account and assigned Tailscale DNS name when restoring access. Switch off optional analytics/usage and crash reporting in NVIDIA’s **Information Sharing Settings**. On Founders Edition releases using the NVIDIA consent files, verify that both `functional_consent` and `technical_consent` are absent from the readable `/opt/nvidia/dgx-telemetry/` directory. Check the telemetry service’s active and enabled states separately. If the settings cannot be read, record them as unverified. Connect the ordinary management network. Record the OS, kernel and driver shown after first boot, including any critical updates NVIDIA required during setup. Keep the console available through the first verified reboot. [NVIDIA first boot](https://docs.nvidia.com/dgx/dgx-spark/first-boot.html) · [Cloud-init option for a separate rehearsal](https://docs.nvidia.com/dgx/dgx-spark/enterprise-custom-install.html)

Nix 2.36.0 installed on the recovered Spark and enabled its daemon socket. During first enrollment, enabling the Tailscale service left systemd's `NeedDaemonReload=yes`. The wizard stopped before issuing a sign-in URL. This was reproduced on Ubuntu Noble ARM64. At `cb7257f`, setup reverified the installed SparkWerx files, reloaded the unit and reached the browser authorization step on the physical pilot. Fresh activation also rechecks the effective unit after enabling it and before starting it. A verified `NeedsLogin` state plus a sign-in link from the daemon identifies the browser handoff.

On the recovered Spark, clone the public repository and check out the selected recovery revision. Set `RELEASE_REV` to that saved Git revision. The rehearsal started at the pre-wipe revision and advanced to `cb7257f` for the two factory-only fixes above. Use the same recovery code on the workstation and keep the pre-wipe runtime pin. For the previously accepted portable runtime, place its directory on each machine that will *run* a plan or apply command and set `NCCL_BUNDLE` there. Its filesystem path can differ between controllers. [Portable runtime procedure](cluster-onboarding.md#select-a-portable-nccl-runtime)

```sh
git clone https://github.com/armenr/sparkwerx-next.git
cd sparkwerx-next
git checkout --detach "$RELEASE_REV"
git rev-parse HEAD
```

Start the local wizard as the ordinary user. It guides Nix setup, Tailscale enrollment, the user environment and local GPU qualification. Use the role from the private record. Complete browser approval and any local sudo prompts in the Spark's terminal. With management access already established, an authenticated interactive terminal from the workstation can run the same checkout commands on the Spark. The [bootstrap procedure](management-bootstrap.md) also provides an independent route to first enrollment and an identity check from the workstation.

At the recovered Spark console, run `./sparkwerx management handoff` as the intended Unix user. On the workstation, run `./sparkwerx management verify` and enter its assigned login and new stable Tailscale node ID. Repeat the console command if the enrollment output is lost. A fresh device may receive a different DNS name. Keep the verified replacement login, the saved physical GPU identities and the original cluster UUID separate. Reconnect the cable to the same numbered QSFP socket at both ends before pair qualification. Review the survivor's observations during the plan and resolve any unexpected change to its runtime or fabric before applying. Its system and user environment stay in service throughout the rehearsal. [Cable diagram and checks](cluster-onboarding.md#connect-the-cable)

For a tagged fleet, record the pilot's assigned Tailscale tags before the wipe. Browser enrollment can create a new untagged device on the correct tailnet while the old offline registration retains its tags. Match the new enrollment to the console and have a tag owner assign the intended existing tag to that device in **Machines → Edit tags**. Verify workstation SSH using the new assigned DNS and actual Unix account. [Tailscale device tags](https://tailscale.com/docs/features/tags)

The recovered first member at `cb7257f` reproduced the original cluster handoff, verified 1,048,576 cuBLAS results and returned a no-change local setup plan. Restoring the device tag made the replacement visible to the workstation. The tailnet's SSH rule also needed to permit the new Unix user. Once both permissions were in place, the workstation verified the device ID and login, rejoined the pair and repeated qualification after a pilot reboot. [Cold rejoin measurements](qualification.md#physical-cold-rejoin-and-pilot-reboot)

### Restore the pilot's recorded role

Use **one** row. `FIRST_LOGIN` and `JOIN_LOGIN` below mean the verified *current* logins in role order. `CLUSTER_UUID`, `HANDOFF` and `PORT` come from the pre-wipe private record. The public rehearsal recorded `ready_scope=cluster-only` on both members. The examples reproduce that scope with the accepted portable build. For a member recorded as `full`, omit `--cluster-only` on that member to restore its full account and graphical baseline. If the members had different scopes, use each member’s own record. Use that bundle when reproducing `d3b86cd`. Starting with `bde6338`, full local setup selects the pinned checkout's `#nccl-portable` when you omit the bundle argument. The workstation-assisted join can use the verified runtimes already installed by local setup.

| Pilot's pre-wipe role | On the recovered pilot | Where to complete the proof |
| --- | --- | --- |
| Standalone | Run `./sparkwerx setup --plan --cluster-only --role standalone --runtime-bundle "$NCCL_BUNDLE"`. Review it, then repeat with `--apply`. | Verify the local cuBLAS result and repeat the standalone plan. A standalone installation is complete at this point. |
| First member | Run `./sparkwerx setup --plan --cluster-only --role first --cluster "$CLUSTER_UUID" --port "$PORT" --runtime-bundle "$NCCL_BUNDLE"`. Review it, then repeat with `--apply`. Compare its new handoff with the saved full handoff. | Keep the survivor in its existing joining role. From its terminal run `./sparkwerx setup --plan --cluster-only --role join --cluster "$HANDOFF" --peer "$FIRST_LOGIN" --runtime-bundle "$NCCL_BUNDLE"`, then repeat with `--apply` if its baseline is as expected. The workstation route below can use the survivor's already-ready role directly. |
| Joining member | Run `./sparkwerx setup --plan --cluster-only --role join --cluster "$HANDOFF" --peer "$FIRST_LOGIN" --runtime-bundle "$NCCL_BUNDLE"`. Review the selected first GPU and socket, then repeat with `--apply`. | The local wizard qualifies the recovered GPU, then contacts the surviving first member for the collective. If direction-specific SSH policy blocks that connection, finish from the workstation after the local baseline succeeds. |

With a replacement first login, the joining Spark verifies the same physical first GPU and cluster UUID. It commits the new login with successful pair acceptance. Failure to authenticate, an identity mismatch or a failed collective leaves the previous login intact. A different physical Spark bound as partner requires a separately reviewed reassignment. Historical receipts describe the old installation.

The public CLI regression exercises an empty first-member account, a new boot ID, a missing runtime and a replacement login. The survivor keeps its old receipt while the first member restores its saved cluster UUID. After a new collective, both accounts hold the same new receipt and the repeat join plan reports zero changes. This test uses simulated hardware. Record the USB recovery and physical collective separately. [Recovery regression](../tests/test_setup.py)

### Complete or verify the same rejoin from the workstation

The workstation needs independent Tailscale SSH authorization to both current Unix logins. This route uses the two local role declarations. A wiped machine must complete its own local baseline first. Before Tailscale enrollment, the joining Spark's plan may be unable to reach the first Spark. Review the local baseline and proceed with local apply to complete enrollment. If the joining wizard then reports that its local GPU passed and the first member is unreachable, keep that ready declaration and use the following commands. If both nodes already completed the direct join, the plan alone verifies their current records.

```sh
./sparkwerx cluster join --plan --runtime-bundle "$NCCL_BUNDLE" "$FIRST_LOGIN" "$JOIN_LOGIN"
# When a new proof or membership reconciliation is required:
./sparkwerx cluster join --apply --runtime-bundle "$NCCL_BUNDLE" "$FIRST_LOGIN" "$JOIN_LOGIN"
./sparkwerx cluster join --plan --runtime-bundle "$NCCL_BUNDLE" "$FIRST_LOGIN" "$JOIN_LOGIN"
```

Supply the first member first. The saved declarations supply the socket. Both routes require live verification of two distinct GPUs over the selected ConnectX paths and a matching proof on both accounts. If the collective succeeds but the second membership write is interrupted, repeat the same join apply and then the plan.

### Record acceptance across reboot

Record the recovered GPU's 1,048,576 verified cuBLAS values. For a pair, record the correct reduced values on both ranks, `NET/IB` send and receive channels, negotiated RoCE mode, selected-interface TX/RX counter increases, workload and elapsed time. Expect `Cluster membership verified and recorded on both Sparks.` on join apply and `Join plan: no-change` on its follow-up plan. An unprivileged local plan can report insufficient evidence when the kernel's desktop AppArmor inventory is unreadable. Use the pinned helper's privileged **plan** to distinguish an installed profile from a loaded one, and record the actual result. [Desktop policy check](assistant-desktops.md#review-the-electron-sandbox-attachment)

Reboot **only the pilot** in the accepted maintenance window. Recheck the verified management login and local GPU. For a standalone Spark, repeat its local setup apply and plan with the same recorded scope. For a clustered pilot, a workstation `./sparkwerx qualify "$RECOVERED_LOGIN"` reruns local cuBLAS independently of the survivor. A pair plan should now require fresh proof. Repeat the role-aware join apply and plan on the new boot. Record the updated receipt and empty join plan. Keep raw identities, enrollment links and account details in the private record. Report the physical cold recovery as complete only after these checks succeed.

# Recover one DGX Spark

Use the NVIDIA Founders Edition recovery procedure to start from a vendor image and reproduce a SparkWerx release on one physical machine. On November 29, 2026, both nodes identified themselves as NVIDIA-built DGX Sparks with P4242 boards. Confirm the target's chassis label when selecting the physical box. An OEM-branded Spark requires the image supplied by that manufacturer. [NVIDIA system recovery](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Choose the target

For a standalone installation, save the checkout revision, verified runtime version, local GPU result and no-change plan across an ordinary reboot. For a pair, select one member for recovery and keep the other available for the rejoin. Save the accepted pair's software versions, socket and negotiated speed, correct collective result, transport channels, interface counters, elapsed time and no-change plan. Keep private inventory on the management workstation. [Pre- and post-reboot checks](cluster-onboarding.md#recheck-after-a-reboot)

**The first fleet rehearsal is pending.** Both managed runtimes passed local and distributed acceptance. The pilot runs the older factory release and is the planned first target. Obtain separate owner authorization for that physical machine before starting recovery. [Pre-wipe baseline](qualification.md)

Before the first physical run, identify the SparkWerx source revision and what counts as a pass. Save the few legacy configuration details or diagnostic artifacts the owner wants. There is no planned migration of work data from the disposable testbed. Confirm local console access and how to authorize a newly enrolled Tailscale node. The incoming installation will need its own management access. Record the recovery result separately from any later OTA update.

## Prepare the USB on the Mac

1. Get a disposable USB drive with at least 16 GB, a display, and a keyboard that plugs directly into the Spark. Use the official [DGX Spark recovery download](https://www.nvidia.com/en-us/drivers/dgx-spark-recovery-software/). On November 29 NVIDIA listed archive version **1.155.49**, dated October 21, 2026, at 5.9 GB. Record the archive version and a local SHA-256; when NVIDIA supplies an expected digest, compare it. Archive and DGX OS version numbers are different.
2. Extract the downloaded `.tar.gz` on the Mac. Run the included `CreateUSBKeyMacOS.sh` with administrator privileges as instructed. Check the selected USB device by name and capacity before confirming. Creating the key erases that USB drive. Label the finished media with its image version. [Media creation instructions](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

The staged Founders Edition 1.155.49 download for this rehearsal was 6,372,258,034 bytes. Its locally computed SHA-256 was `43ba19088676550a76c1a25cd9aa25cbb01cbd6bab572b0d8b391a8b6f4b5de7`. All 255 files listed in the archive's NVIDIA `checksum.txt` matched after extraction. This records the media used for comparison on rejoin. [Official download](https://www.nvidia.com/en-us/drivers/dgx-spark-recovery-software/)

Inspection of the image's ext4 filesystem found CUDA 13.0.88 with `sm_121` support, GCC 13.3, GNU Make 4.3, Python 3.12.3, the CUDA runtime and cuBLAS, and the mlx5 RDMA userspace provider. On disposable ARM64 Linux the extracted Python created and ran a pip-free venv, and the extracted compiler listed the GB10 target. OpenSSH socket activation is enabled in the image. Tailscale requires enrollment after first boot. These image checks precede the physical cold-start test.

## Restore the selected Spark

1. Disconnect external storage from the target Spark. Attach the display and wired USB keyboard and insert the recovery USB. For the pair rehearsal, disconnect the direct link from the target until the wiring checkpoint.
2. At power-on, hold **Esc** or **Del** to enter UEFI. Under **Save & Exit**, restore defaults, confirm, and save and reset. Hold **Esc** or **Del** again during the restart to re-enter UEFI.
3. On the same UEFI page, use **Boot Override** to select the USB drive. If the listed drive boots the installed OS instead, NVIDIA documents a conditional Secure Boot workaround. Follow that section only if needed and verify Secure Boot after recovery. [UEFI instructions](https://docs.nvidia.com/dgx/dgx-spark-uefi/save-exit-tab.html)
4. In the recovery environment, advance from the welcome screen. **START RECOVERY is the destructive checkpoint.** It reflashes the internal SSD and restores the factory software and firmware. Verify the physical target and the owner's wipe authorization before selecting it. The exit option is available on that screen. Let the process finish, review its result, and restart when prompted. [Recovery screens](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Prove the cold start

1. Complete NVIDIA first boot locally, connect the management network, and create the intended local account. For the first rehearsal, capture the image's OS, kernel and driver before applying the supported OTA updates. A later automation rehearsal can use the documented Founders Edition cloud-init path. [First boot](https://docs.nvidia.com/dgx/dgx-spark/first-boot.html) · [Cloud-init installation](https://docs.nvidia.com/dgx/dgx-spark/enterprise-custom-install.html)
2. Restore access with the [flake-built Tailscale bootstrap](management-bootstrap.md). Enroll the new node using the intended account and tailnet rules. From the Mac, verify that the management alias reaches this physical machine and intended Unix account. Resolve any leftover alias or ACL association before using it for deployment. Keep the console available through the first verified reboot.
3. On the Mac, use the pre-wipe checkout revision and set `SPARK_A` to the recovered user's Tailscale destination. Run the single-node sequence below. On a clean installation the plan should propose building the user-owned NCCL venv. After apply, expect the local cuBLAS check to verify all 1,048,576 values and the final plan to report `Configuration plan: no-change`. [Single-node prerequisites](cluster-onboarding.md#inspect-one-spark)

   ```sh
   ./sparkwerx onboard --plan "$SPARK_A"
   ./sparkwerx onboard --apply "$SPARK_A"
   ./sparkwerx qualify "$SPARK_A"
   ./sparkwerx onboard --plan "$SPARK_A"
   ```

4. Reboot the recovered Spark, wait for its Tailscale login to return, then repeat the single-node qualify and plan. Record both results. This completes the standalone recovery check.
5. For a rejoin, set `SPARK_B` to the surviving member's existing destination. Reconnect the supported cable to the same socket on both Sparks. Use the pre-wipe profile and port. If the accepted profile was managed IPv4, follow its plan, apply and qualify sequence, then repeat its plan. For the default existing fabric, use the commands below. Add `--port 1` throughout when using that socket. [Cable checkpoint](cluster-onboarding.md#connect-the-cable) · [Managed IPv4 workflow](cluster-onboarding.md#manage-ipv4-addresses-on-the-direct-link)

   ```sh
   ./sparkwerx onboard --plan "$SPARK_A" "$SPARK_B"
   ./sparkwerx onboard --apply "$SPARK_A" "$SPARK_B"
   ./sparkwerx onboard --plan "$SPARK_A" "$SPARK_B"
   ```

6. Confirm that both ranks verified the result over `NET/IB` and compare the selected interfaces, counter deltas and timed result with the pre-wipe evidence. Verify `Configuration plan: no-change` for the accepted profile. For the default existing fabric, also check for a present qualification receipt for the current boot.

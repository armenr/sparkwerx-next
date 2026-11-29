# Recover one DGX Spark

Use the NVIDIA Founders Edition recovery procedure to start from a vendor image and reproduce a SparkWerx release on one physical machine. On November 29, 2026, both nodes identified themselves as NVIDIA-built DGX Sparks with P4242 boards. Confirm the target's chassis label when selecting the physical box. An OEM-branded Spark requires the image supplied by that manufacturer. [NVIDIA system recovery](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Choose the target

For a standalone installation, record the release and the result of its local GPU and reboot checks. Restore that one machine and verify it independently. For a pair, select one member, retain the working sibling, and capture the pair's collective, transport, interface counters and no-change result for comparison after the rejoin.

**Our first fleet rehearsal** follows successful automated commissioning of the existing pair. Use the pilot first because it runs the older factory release. Keep the sibling configured as its rejoin partner. The same procedure can exercise the other member in a later rehearsal.

Before the first physical run, identify the SparkWerx source revision and what counts as a pass. Save the few legacy configuration details or diagnostic artifacts the owner wants. There is no planned migration of work data from the disposable testbed. Confirm local console access and how to authorize a newly enrolled Tailscale node. The incoming installation will need its own management access. Record the recovery result separately from any later OTA update.

## Prepare the USB on the Mac

1. Get a disposable USB drive with at least 16 GB, a display, and a keyboard that plugs directly into the Spark. Use the official [DGX Spark recovery download](https://www.nvidia.com/en-us/drivers/dgx-spark-recovery-software/). On November 29 NVIDIA listed archive version **1.155.49**, dated October 21, 2026, at 5.9 GB. Record the archive version and a local SHA-256; when NVIDIA supplies an expected digest, compare it. Archive and DGX OS version numbers are different.
2. Extract the downloaded `.tar.gz` on the Mac. Run the included `CreateUSBKeyMacOS.sh` with administrator privileges as instructed. Check the selected USB device by name and capacity before confirming. Creating the key erases that USB drive. Label the finished media with its image version. [Media creation instructions](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Restore the selected Spark

1. Disconnect external storage from the target Spark. Attach the display and wired USB keyboard and insert the recovery USB. For the pair rehearsal, disconnect the direct link from the target until the wiring checkpoint.
2. At power-on, hold **Esc** or **Del** to enter UEFI. Under **Save & Exit**, restore defaults, confirm, and save and reset. Hold **Esc** or **Del** again during the restart to re-enter UEFI.
3. On the same UEFI page, use **Boot Override** to select the USB drive. If the listed drive boots the installed OS instead, NVIDIA documents a conditional Secure Boot workaround. Follow that section only if needed and verify Secure Boot after recovery. [UEFI instructions](https://docs.nvidia.com/dgx/dgx-spark-uefi/save-exit-tab.html)
4. In the recovery environment, advance from the welcome screen. **START RECOVERY is the destructive checkpoint.** It reflashes the internal SSD and restores the factory software and firmware. Verify the physical target and the owner's wipe authorization before selecting it. The exit option is available on that screen. Let the process finish, review its result, and restart when prompted. [Recovery screens](https://docs.nvidia.com/dgx/dgx-spark/system-recovery.html)

## Prove the cold start

1. Complete NVIDIA first boot locally, connect the management network, and create the intended local account. For the first rehearsal, capture the image's OS, kernel and driver before applying the supported OTA updates. A later automation rehearsal can use the documented Founders Edition cloud-init path. [First boot](https://docs.nvidia.com/dgx/dgx-spark/first-boot.html) · [Cloud-init installation](https://docs.nvidia.com/dgx/dgx-spark/enterprise-custom-install.html)
2. Enroll the new Tailscale node using the intended account and tailnet rules. From the Mac, verify that the management alias reaches this physical machine and intended Unix account. Resolve any leftover alias or ACL association before using it for deployment. Keep the console available through the first verified reboot.
3. Use the same pinned SparkWerx release as before the wipe. Start with the [public onboarding preview](cluster-onboarding.md#inspect-one-spark). Once provisioning is available, apply the release and verify a local GPU job and management access after reboot. For a standalone recovery, finish by verifying an empty change plan on rerun.
4. For a rejoin, select both members in the public workflow. Reconnect the cable at the wiring checkpoint, rerun the two-rank all-reduce against the surviving member, and confirm the transport and interface counters. Verify an empty change plan on both nodes and compare with the pre-wipe evidence.

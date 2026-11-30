# Preview one Spark or a two-Spark cluster

Use this guide to inspect, provision and qualify one standalone Spark or a directly connected pair. Before power-on, prepare the SparkWerx checkout, Python 3 and the Tailscale CLI on the management workstation. For a first boot, complete local setup and enroll each Spark in Tailscale. For an existing installation, boot the current OS and use its existing SSH login.

Set `SPARK_A` in your workstation shell to the destination in `USER@PEER` form. For a pair, set `SPARK_B` to the second destination. Each value uses the intended Unix account and its Tailscale DNS name. Keep these values and raw command output local. Run the following commands from the checkout.

## Inspect one Spark

The release entry point is `nix run . --` followed by the command and its arguments, such as `nix run . -- onboard --plan alice@spark-a`. Use a pinned checkout for delivery and recovery. The workstation supplies its existing authenticated Tailscale CLI on `PATH`. The `./sparkwerx` commands below run the same operator from source with workstation Python 3. The remote installer receives the same release manifest in both cases.

Start with a read-only plan. Check the reported login, OS hostname, DGX OS, running kernel and GB10 GPU. The destination name can differ from the OS hostname.

```sh
./sparkwerx onboard --plan "$SPARK_A"
```

A successful node inspection prints `Standalone: inspected`. The subsequent `Configuration plan` reports whether the pinned user environment needs work. Both installation paths use the factory ARM64 Python 3.12 or newer. For a new source build, the Spark also needs `make`, `g++`, an `nvcc` with `sm_121` support, and access to the pinned NVIDIA source archive. To install a prebuilt library, follow [Select a portable NCCL runtime](#select-a-portable-nccl-runtime).

```sh
./sparkwerx onboard --apply "$SPARK_A"
./sparkwerx qualify "$SPARK_A"
./sparkwerx onboard --plan "$SPARK_A"
```

When a source build is needed, apply verifies the archive, builds NCCL 2.32.7 against factory CUDA and activates a dedicated venv under `~/.local/share/sparkwerx/current`. The build log is `~/.local/share/sparkwerx/build.log` on that Spark. Qualify uses factory cuBLAS to scale a vector on the local GPU and checks all 1,048,576 returned values. Look for `Qualification: standalone cuBLAS vector scaling verified` and `Configuration plan: no-change`. The local run works with the cluster cable unplugged. [Pinned build recipe](../lib/standalone_node.py)

Before first workstation access, run `./sparkwerx management handoff` on the Spark as the intended Unix user. Enter its private login and stable device ID at the workstation's `./sparkwerx management verify` prompts. The local hardware probe alone cannot verify a workstation SSH login. [First-contact procedure](management-bootstrap.md#verify-first-contact-from-a-workstation)

## Select a portable NCCL runtime

Use `--runtime-bundle DIR` to deploy the same NCCL library across Sparks. From the pinned checkout, build the portable output with an ARM64 Linux Nix builder.

```sh
nix build .#packages.aarch64-linux.nccl-portable --out-link result-nccl-portable
```

If you build on a separate machine, copy the contents of `result-nccl-portable/` into a directory on the management workstation. Keep the relative paths `runtime.json`, `lib/libnccl.so.2` and `share/licenses/nccl/LICENSE.txt` together. Set `NCCL_BUNDLE` to that directory. For a build with the output link on the workstation, use `NCCL_BUNDLE="$PWD/result-nccl-portable"`. [Portable build recipe](../nix/nccl-portable.nix)

For one Spark, select the bundle on each plan and apply. The standalone GPU check uses factory cuBLAS.

```sh
./sparkwerx onboard --plan --runtime-bundle "$NCCL_BUNDLE" "$SPARK_A"
./sparkwerx onboard --apply --runtime-bundle "$NCCL_BUNDLE" "$SPARK_A"
./sparkwerx qualify "$SPARK_A"
./sparkwerx onboard --plan --runtime-bundle "$NCCL_BUNDLE" "$SPARK_A"
```

For a cabled pair, pass both destinations. Pair apply installs the selected runtime where needed and runs a two-rank NCCL all-reduce. The last command checks both environments and the qualification receipt with the destinations reversed.

```sh
./sparkwerx onboard --plan --runtime-bundle "$NCCL_BUNDLE" "$SPARK_A" "$SPARK_B"
./sparkwerx onboard --apply --runtime-bundle "$NCCL_BUNDLE" "$SPARK_A" "$SPARK_B"
./sparkwerx onboard --plan --runtime-bundle "$NCCL_BUNDLE" "$SPARK_B" "$SPARK_A"
```

The workstation checks the release manifest, ARM64 library and SHA-256. Plan compares the selected bundle with each installed runtime. On apply, each Spark that needs the bundle receives the library and license over its existing SSH connection. It verifies the transferred files, loads the library and checks its NCCL version before switching the active venv. The target uses its factory CUDA installation and can install the bundle without a compiler. [Existing-pair hardware result](qualification.md#one-portable-nccl-build-on-both-sparks)

On the Spark, `./sparkwerx setup --plan --role standalone` selects this checkout’s `#nccl-portable` automatically. Repeat with `--apply` to realize and verify it. To supply a bundle from another trusted builder, pass `--runtime-bundle "$NCCL_BUNDLE"` on plan and apply. The lower-level workstation `onboard` command accepts a verified current venv and uses the pinned factory compiler recipe when a runtime is missing and no bundle was supplied.

## Inspect a pair

To add a sibling, supply both destinations to the same command. The Unix logins may differ, and you can list the nodes in either order. You can take the first inventory with the cluster cable unplugged.

```sh
./sparkwerx onboard --plan "$SPARK_A" "$SPARK_B"
```

`./sparkwerx cluster onboard` is an alias for `./sparkwerx onboard`. Keep the management connection available while you inspect the separate ConnectX-7 data link.

| Link result | Next action |
| --- | --- |
| `disconnected` | Follow the cable step below and rerun the preview. |
| `unknown` | Read the reported missing or ambiguous observation. Verify both ends before treating this as a cabling fault. |
| `connected-unverified` | Both ends report carrier. Check the socket, negotiated speed, two PCI paths and their RoCE devices, then run the pair qualification. |

Read the plan even when the command exits successfully. A pair preview can exit 0 with `Configuration plan: insufficient` if the link or configuration evidence is incomplete. A nonzero status on apply or qualify means that operation did not complete. Exit 2 indicates invalid arguments, including three or more destinations.

## Connect the cable

For two directly connected Sparks, use one supported QSFP112 DAC cable in Ethernet mode. On the rear of each Spark, **port 0 is the QSFP socket nearest the ordinary Ethernet jack**. Connect port 0 on one machine to port 0 on the other. If you use port 1, use port 1 at both ends. Keep both Sparks on the same ordinary LAN. [NVIDIA cabling guide and port diagram](https://build.nvidia.com/spark/connect-multiple-sparks/cable-devices)

After seating the cable, rerun the same preview. If the link remains down, check the port numbers and cable seating at both ends. If both ends show an active link, the next step is to identify the connected interfaces and confirm how they are configured. The preview leaves the network settings in place. NVIDIA's separate configuration helper changes network, SSH and Docker group settings. [NVIDIA manual configuration guide](https://build.nvidia.com/spark/connect-multiple-sparks/advance)

One physical QSFP port on a Spark maps to two Linux Ethernet interfaces. Seeing both for the selected port is expected. `ibdev2netdev` shows how the Ethernet names map to RoCE devices. Before commissioning a pair with different DGX OS releases, review the supported updates for each machine. NVIDIA recommends current system software on both. [ConnectX-7 interface mapping](https://docs.nvidia.com/dgx/dgx-spark/spark-clustering.html#full-correspondence-table) · [NVIDIA cluster prerequisites](https://build.nvidia.com/spark/connect-multiple-sparks/cable-devices)

## Commission a cabled pair

Onboarding a pair uses the existing fabric by default. Both Sparks should show both PCI paths on the same QSFP port. The default profile runs under the existing users and uses the current addresses, routes and MTU. On interfaces without IPv4 addresses, the fleet command uses Tailscale for rendezvous. The two GPU ranks prefer layer-2 RoCE v1 when both have a usable GID index across their own two HCAs. That mode works without an assigned IP address on the rails. If only RoCE v2 is common, both ranks require matching assigned link-local addresses on their respective rails. The run reports the mode, local GID index, channel count and per-interface counters. For port 1, add `--port 1` to every pair command. [NCCL 2.32.7 index selection](https://github.com/NVIDIA/nccl/blob/v2.32.7-1/src/transport/net_ib/connect.cc#L313-L345)

```sh
./sparkwerx onboard --plan "$SPARK_A" "$SPARK_B"
./sparkwerx onboard --apply "$SPARK_A" "$SPARK_B"
./sparkwerx onboard --plan "$SPARK_A" "$SPARK_B"
```

`Fabric plan` describes network settings. The combined `Configuration plan` reports `no-change` when both pinned user environments and the selected fabric profile match. A no-change plan can coexist with an absent qualification record.

Pair apply verifies or installs the two runtimes, then starts one rank on each GPU. A passing run prints `Qualification: two-GPU all-reduce verified`, the verified value count, peer send and receive channels over `NET/IB`, per-interface TX/RX byte deltas, and the size and elapsed time of the timed collectives. The negotiated cable speed is a separate measurement. Keep the checkout revision and a sanitized copy of the run results for comparison after reboot.

Successful default-profile apply saves the controller's latest qualification under `$XDG_STATE_HOME/sparkwerx/operator-fabric`. The state root defaults to `~/.local/state`. Look for both `Configuration plan: no-change` and `Qualification record for this boot and setup: present` on the next plan. For an explicit GID index, the plan rechecks the exact GID, version and interface at that index on each selected HCA. On numbered IPv4, NCCL selects its GIDs automatically, so every eligible IPv4-mapped v2 entry is checked. A change to the relevant mappings, either boot, runtime or qualification code requires fresh proof. Unreadable GID tables also yield an absent receipt. To run a fresh job independently, use `./sparkwerx qualify "$SPARK_A" "$SPARK_B"`. To refresh the controller's receipt, run pair apply.

Each member keeps the receipt its role accepted under `$XDG_STATE_HOME/sparkwerx/fabric`. Older releases also used that directory for controller runs. An upgraded controller can read its old receipt in place until it saves its first new run. Upgrade the checkout used for `onboard --apply` when running it from a member account. An older controller in that account can overwrite the member's accepted receipt. If this happened, use the upgraded `cluster join --apply` to verify the pair again, then confirm `Join plan: no-change` on a fresh preview.

### Recheck after a reboot

Use the same checkout, users and port so the results are comparable. SparkWerx leaves the reboot to the operator.

1. Before reboot, save the current local GPU result and plan for each node being checked. For an accepted pair, also save its successful pair apply and the following no-change plan with a present receipt.
2. Reboot the selected Spark during the intended maintenance window and wait for its Tailscale SSH login to return. Run its single-node plan and qualify commands again. A standalone reboot passes when the plan shows no changes and cuBLAS verifies the vector.
3. For a pair, run the pair plan again. The previous receipt applies to the previous boot, so expect `absent`. Run pair apply to perform the collective on this boot, then rerun the plan for `no-change` and a present receipt. If the collective fails, retain the failure stage and leave pair qualification open.

### Manage IPv4 addresses on the direct link

Select `--managed-ipv4` when your workload needs stable IPv4 assignments. This compares live IPv4 and effective Netplan settings. Read the proposed addresses for both PCI paths and both nodes. The planner reuses compatible settings and preserves the existing MTU. An incomplete observation yields `Configuration plan: insufficient`.

```sh
./sparkwerx onboard --plan --managed-ipv4 "$SPARK_A" "$SPARK_B"
./sparkwerx onboard --apply --managed-ipv4 "$SPARK_A" "$SPARK_B"
./sparkwerx qualify --managed-ipv4 "$SPARK_A" "$SPARK_B"
```

Managed apply runs a privileged network transaction. It records progress on each endpoint, applies the reviewed address changes, and checks the direct routes and interface-bound pings. Run the separate qualify command for GPU evidence. When the per-node users need a password for managed operations, add `--ask-sudo` in an interactive workstation terminal. It prompts separately for each Spark.

If a managed transaction is interrupted, resume with `./sparkwerx onboard --resume --managed-ipv4 "$SPARK_A" "$SPARK_B"`. To undo the recorded address changes, use `--rollback` in place of `--resume`. Use the same port and both destinations for recovery. [NVIDIA two-node NCCL playbook](https://build.nvidia.com/spark/nccl/two-nodes)

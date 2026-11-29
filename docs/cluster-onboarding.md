# Preview one Spark or a two-Spark cluster

Start with the Spark or Sparks booted into their current installations. On the management workstation, you need Python 3, the Tailscale CLI and working Tailscale SSH access to each Spark. Each Spark needs Python 3, readable device information under `/sys` and `nvidia-smi`. The preview runs as the ordinary user and works before installing Nix or restoring a factory image.

## Inspect one Spark

From the repository root on the workstation, replace `alice@spark-a` with your Unix login and the Spark’s Tailscale DNS name. The name you use to connect can differ from the hostname the Spark reports.

```sh
./sparkwerx onboard --plan alice@spark-a
```

Check the reported login, hostname, DGX OS, kernel and GPU. A successful inspection prints `Standalone: inspected`. If it prints `Standalone: unknown`, use the reported reason and next step to resolve the missing evidence. A single-node preview needs no cluster cable.

## Inspect a pair

To add a sibling to the preview, keep the first Spark's login and supply the second one to the same command. The Unix logins may differ, and you can list the nodes in either order. You can take the first inventory with the cluster cable unplugged.

```sh
./sparkwerx onboard --plan alice@spark-a bob@spark-b
```

The existing `./sparkwerx cluster onboard --plan alice@spark-a bob@spark-b` spelling runs the same preview. One and two Sparks are supported today. Keep the management connection available while you inspect the separate ConnectX-7 data link.

| Link result | Next action |
| --- | --- |
| `disconnected` | Follow the cable step below and rerun the preview. |
| `unknown` | Read the reported missing or ambiguous observation. Verify both ends before treating this as a cabling fault. |
| `connected-unverified` | Both ends have evidence of carrier. Verify which interfaces actually connect the two Sparks before configuring addresses. |

For either command, exit status 0 means the inventory completed for the requested host or pair. Exit 1 means a host check failed or the preview could not establish two distinct Sparks. Check the two destinations and the reported reason before retrying. Exit 2 indicates invalid arguments, including three or more hosts.

## Connect the cable

For two directly connected Sparks, use one supported QSFP112 DAC cable in Ethernet mode. On the rear of each Spark, **port 0 is the QSFP socket nearest the ordinary Ethernet jack**. Connect port 0 on one machine to port 0 on the other. If you use port 1, use port 1 at both ends. Keep both Sparks on the same ordinary LAN. [NVIDIA cabling guide and port diagram](https://build.nvidia.com/spark/connect-multiple-sparks/cable-devices)

After seating the cable, rerun the same preview. If the link remains down, check the port numbers and cable seating at both ends. If both ends show an active link, the next step is to identify the connected interfaces and confirm how they are configured. The preview leaves the network settings in place. NVIDIA's separate configuration helper changes network, SSH and Docker group settings. [NVIDIA manual configuration guide](https://build.nvidia.com/spark/connect-multiple-sparks/advance)

One physical QSFP port on a Spark maps to two Linux Ethernet interfaces. Seeing both for the selected port is expected. `ibdev2netdev` shows how the Ethernet names map to RoCE devices. Before commissioning a pair with different DGX OS releases, review the supported updates for each machine. NVIDIA recommends current system software on both. [ConnectX-7 interface mapping](https://docs.nvidia.com/dgx/dgx-spark/spark-clustering.html#full-correspondence-table) · [NVIDIA cluster prerequisites](https://build.nvidia.com/spark/connect-multiple-sparks/cable-devices)

## What comes next

SparkWerx currently provides read-only discovery. Standalone provisioning is planned. For a pair, the first deployment milestone is automatic network configuration, resume after interruption and end-to-end verification on the two existing installations, before factory recovery of the pilot.

The planned SparkWerx qualification runs a two-rank NCCL all-reduce with one GPU on each Spark. It must check the result, identify the transport and show traffic on the direct interfaces, then record software versions, message sizes and measured bandwidth. NVIDIA’s two-node example uses an all-gather collective. Both tests require a configured link. [NVIDIA two-node NCCL playbook](https://build.nvidia.com/spark/nccl/two-nodes)

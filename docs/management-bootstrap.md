# Restore Tailscale management after first boot

The inspected NVIDIA factory recovery image did not include Tailscale. After NVIDIA first boot, confirm ordinary network access and the Unix account you created. Keep the physical console or an independent LAN SSH session open. Each Spark enrolls separately, including the first member of a future pair.

## Enroll from the Spark console

From the public release checkout, run these commands as your ordinary Unix account. The plan works before Nix is installed. Complete local Nix setup before applying a fresh installation.

```sh
./sparkwerx management plan
./sparkwerx management apply
./sparkwerx management plan
```

On a clean Spark, the first plan identifies the selected Tailscale version and the service to install. Apply builds the locked `tailscale-bootstrap` flake output locally, keeps it rooted for the duration of enrollment and runs the release's digest-checked activation command. Approve sudo at the console. Open the private enrollment URL shown by Tailscale, choose your tailnet and complete any required administrator approval. Use the private handoff below when enrollment finishes. A packaged operator uses the flake source shipped with that release.

The final plan reports the selected and active daemon versions, systemd ownership, boot activation, enrollment, Tailscale SSH preference and kernel tunnel. For the SparkWerx provider, `no-change` also verifies the pinned hashes and ownership of both binaries and the unit, the expected systemd links, the active daemon version and disabled automatic updates. An older or altered managed installation needs review from its owning release. The SparkWerx CLI is available at `/opt/sparkwerx-tailscale/tailscale`. Use the workstation verification below to check the actual SSH route and Unix login. A sign-in attempt waits up to five minutes for approval. If it times out or the terminal closes, repeat the same apply command to resume. An existing compatible service that is ready at boot keeps its current version and owner. If its enrollment or SSH preference needs attention, the plan reports the missing evidence for its owner to resolve.

If an existing service reports `NeedDaemonReload=yes`, SSH can still work with the loaded configuration. Run `systemctl cat tailscaled.service` to review the on-disk unit and drop-ins with its owner. When those files are the intended configuration, its administrator can run `sudo systemctl daemon-reload` and repeat the management plan. This reloads systemd's unit definitions across the host. Keep the console available for any separate service maintenance.

## Verify first contact from a workstation

On the intended Spark, sign in as the ordinary Unix account you want to reach. Run this after browser enrollment, or any time you need to recover a lost handoff.

```sh
./sparkwerx management handoff
```

The command reads the current local daemon and shows the actual Unix account, assigned full DNS name, combined workstation login and stable device ID. It works with both the SparkWerx service and a compatible existing Tailscale installation. Keep these values in your private console or an independently trusted channel.

On your enrolled workstation, use the same release and a Tailscale CLI that can reach the Spark.

```sh
./sparkwerx management verify
```

At the prompts, enter the combined login and stable ID from the Spark. The verifier opens Tailscale SSH and compares the endpoint's ordinary Unix account, assigned DNS name and stable ID with the console values. Success confirms this workstation's access to that account on that enrollment. Repeat with the same values after an ordinary reboot. After a wipe or new enrollment, obtain a fresh handoff at the intended Spark and verify it before using it for fleet operations.

If SSH refuses the login, confirm that the workstation can see the new device, that any device approval or required tag is in place, and that its SSH rule permits the requested Unix user. Complete interactive Tailscale SSH reauthorization in a private terminal if required. An identity mismatch means the supplied handoff and the endpoint disagree. Return to the Spark console before retrying.

## Prepare the bundle on the management workstation

This also provides an installation path for a Spark that has factory Python and no local Nix. A management workstation can use the same bundle to verify the enrolled Spark's identity.

From the pinned SparkWerx checkout, run:

```sh
nix build .#tailscale-bootstrap --out-link result-management
ls -lh result-management/sparkwerx-management.pyz
```

Copy just `sparkwerx-management.pyz` to the new Unix account's home directory using a separate USB drive or authenticated LAN SSH. With LAN SSH, confirm the SSH host key against the physical console before the first copy. The target uses its factory Python and systemd. The workstation supplies the package, commands and trusted digests.

1. On the workstation, run `cat result-management/plan.txt`. At the Spark console or in the independent LAN session, change to the directory containing the copied file and paste that command. It checks a temporary private copy against the workstation digest before running the read-only plan. A provider, service override, existing tunnel or earlier enrollment needs its current owner's attention. The bootstrap leaves those in place.
2. On the workstation, run `cat result-management/apply.txt`. Paste that command on the same Spark when ready to activate its system network service. Sudo stages the bytes in a root-only temporary directory and verifies them before executing isolated Python. If checksum verification fails, recopy the bundle from the pinned workstation output.
3. On first enrollment, Tailscale displays a private browser URL in that terminal. Open it, select the intended tailnet and complete device approval if required. Tailnet access and SSH policy must permit your workstation identity to reach this Spark and log in as the created Unix user. The new enrollment can receive a suffix on its DNS name if an old registration still exists. As the ordinary Unix user on the Spark, run `python3 -I ./sparkwerx-management.pyz --handoff` to display the current private login and stable ID. Repeat it if you lose the output. Keep the browser URL, account, DNS name and ID out of repository records. [Tailscale SSH](https://tailscale.com/docs/features/tailscale-ssh)
4. On the workstation, run `python3 -I result-management/sparkwerx-management.pyz --verify`. Enter the created Unix account followed by `@` and the **assigned** DNS name, then the console's stable node ID. The bundle runs the same endpoint check as `./sparkwerx management verify` on a workstation. An older node or a different login fails the check. A stale prior registration can be reviewed separately by its tailnet administrator.
5. After an ordinary reboot, repeat the workstation verification with the same console identity, then run the [standalone onboarding plan](cluster-onboarding.md#inspect-one-spark). For a pair, continue through the [recovery and rejoin checks](factory-recovery.md#prove-the-cold-start).

An interrupted installation or browser login can resume by repeating the same apply command. Repeating apply on the same installed release verifies the package and active provider. An existing installation from a different release is reported for review. This bootstrap handles the first enrollment and reactivation of its own release.

## Owned host state and rollback

The installer publishes the two pinned binaries and the unit together under root-owned `/opt/sparkwerx-tailscale`. Systemd links `tailscaled.service` in `/etc/systemd/system`, enables it for `multi-user.target` and starts the daemon with kernel tunnel `tailscale0`. The service owns `/run/tailscale`, private state under `/var/lib/sparkwerx-tailscale` and its cache under `/var/cache/sparkwerx-tailscale`. The daemon manages the tunnel, routes and firewall rules it needs for tailnet traffic. First enrollment leaves DNS management with the existing OS configuration. The provider enables Tailscale SSH and pins its client updates to the selected release.

To deactivate, use the console or independent LAN SSH. On the trusted workstation, print `result-management/rollback.txt` and paste the command on the Spark from the directory containing the same bundle. This stops the verified provider and removes its boot activation and unit links. It retains the pinned files and private enrollment for reactivation with the same identity. Deactivation drops access through this tunnel. The bootstrap does not log out the machine or delete a tailnet registration.

The legacy SparkWerx migration handled a different starting point, an existing apt-managed daemon with enrolled state in `/var/lib/tailscale`. It checked provider ownership, kept enrollment private and exercised rollback before replacing the unit. This cold-start path uses those ownership and recovery checks, and creates its own state only on a clean host. The factory workflow does not require the old System Manager generations.

## Pin and platform

On November 29, 2026, the stable ARM64 feed and upstream release both listed Tailscale **1.104.7**. The locked Nixpkgs revision `113c616` also specified 1.104.7. The flake packages the vendor's static ARM64 binaries so the same payload can be prepared on a Mac or Linux workstation and run on DGX OS. Its pinned archive SHA-256, `d6bed2720310b328b861f943d7b4016c5358a9bad60575eb51e8143b79068484`, matched the vendor checksum and the downloaded archive. [Upstream stable feed](https://pkgs.tailscale.com/stable/?mode=json) · [Release](https://github.com/tailscale/tailscale/releases/tag/v1.104.7) · [Vendor checksum](https://pkgs.tailscale.com/stable/tailscale_1.104.7_arm64.tgz.sha256) · [Static installation](https://tailscale.com/docs/install/static)

The Mac built the bundle with Nix and ran seven lifecycle tests. In a network-isolated ARM64 Linux container, both binaries reported 1.104.7, `systemd-analyze verify` accepted the shipped unit, and real `systemctl --root=/ enable` created the expected boot links. Repeated apply preserved the installed executable inode, rollback removed the owned links, and reactivation preserved the fixture's enrollment marker. A symlink through a writable directory was rejected. All three workstation-generated commands rejected a substituted executable archive. The disposable daemon used userspace networking, a simulated service manager and a stubbed enrollment step.

A separate ARM64 Debian rehearsal used real Nix, sudo, systemd and a kernel tunnel. An ordinary account ran the checkout and packaged management commands. A fresh apply activated the locally built bundle. With the test container disconnected from the network, the five-minute enrollment wait expired and released the install lock. A terminal interrupt removed the verified temporary archive, and a repeat apply kept the installed binary. The next plan observed the enabled service, active daemon version, SSH preference and tunnel, and reported enrollment pending. On the factory-recovered pilot, browser enrollment subsequently succeeded. The workstation verified the enrolled device and Unix account before and after the pilot reboot, and the enabled service returned without another sign-in. [Physical cold rejoin evidence](qualification.md#physical-cold-rejoin-and-pilot-reboot)

# Guarded System Manager generations

Use this optional role to try a small, reversible host change on one Spark. The factory OS continues to own the host. A standalone or clustered Spark can be commissioned without selecting this role. The same commands work from the local checkout on the first node before a sibling joins.

The supplied generation installs a marker at `/etc/sparkwerx/system-canary`, a service that checks the installed marker against its immutable source, and two System Manager targets. On activation it starts the canary. The default generation leaves boot activation disabled. A profile built with `boot = true` adds one dependency from `default.target` to `system-manager.target`. The temporary rollback timer has independent boot enablement during a trial. [Module](../nix/system/default.nix) · [Upstream version and patches](../nix/system/patches/README.md)

## Try a generation

Run on the target Linux machine from a reviewed SparkWerx checkout. The host needs systemd, Python 3.9 or later, a working multi-user Nix installation and local root access for changes. The canary checks for Ubuntu or Debian before activation. Build as your normal user. Keeping the output links until the trial ends protects the candidate and operator during this session.

```sh
nix build .#systemConfigs.canary --out-link ./result-system
nix build .#sparkwerx --out-link ./result-operator
generation=$(readlink -f ./result-system)
operator=$(readlink -f ./result-operator)/bin/sparkwerx

"$operator" system status
"$operator" system plan "$generation"
sudo "$operator" system apply "$generation"
"$operator" system status
cat /etc/sparkwerx/system-canary
systemctl is-active sparkwerx-system-canary.service
```

The plan prints JSON with the candidate marker, boot setting and host paths that would be linked or removed. `activate` starts a new trial, `resume` continues the existing trial of that exact candidate, and `no-change` means the requested generation is already accepted and installed. Supply the direct, realized Nix store path. Review the source and lock that produced it. Activation and registration execute code from that closure as root.

Within ten minutes, choose one outcome. Run `sudo "$operator" system confirm` to accept the generation after checking it. Run `sudo "$operator" system rollback` to end the trial and restore the prior generation immediately. After confirmation, switching back to an earlier retained generation is itself a trial. Pass its store path to `system plan` and `system apply`, then confirm it.

## How to read status

| Field | What it measures |
| --- | --- |
| `registered` | Numbered profile links in the host’s System Manager profile directory. |
| `selected` | Generation reached through the current profile selector. Registration can change this before activation completes. |
| `current_root` | Store path retained by System Manager’s current GC root. An interruption during registration can leave it pointing at the old generation. |
| `active` | Generation whose canary, unit links and service definitions match the observed host files and System Manager state. |
| `unit_states` | Current systemd runtime state for each service or target claimed by the activation. A confirmed profile with boot activation disabled can remain installed across a reboot with inactive units. |
| `accepted`, `pending` | Last confirmed generation and, while a trial is open, its previous generation, candidate, deadline and progress. |
| `retained` | Direct GC roots for confirmed generations and any pinned trial. Confirmed history is kept until a future explicit retention policy provides pruning. |

An empty first installation has no selected or active generation. A mismatched activation after interruption may have a selected path and a null active value. The controller checks the upstream current GC root independently when applying, confirming and restoring. It also checks exact numbered registrations on rollback.

## Recovery and ownership

Before registering or activating the candidate, SparkWerx records the old selection, asks Nix to pin the realized store closure with `nix-store --add-root`, and verifies a boot-enabled systemd timer. The timer runs a root-owned snapshot of the recovery helper under `/var/lib/sparkwerx/system-generations`. It survives loss of the terminal or checkout. An expired trial or a changed Linux boot ID triggers restoration the next time the guard runs. This requires the OS to reach systemd with its Nix store and state available. [Nix GC root semantics](https://nix.dev/manual/nix/latest/command-ref/nix-store/realise.html)

The first rollback removes the trial’s active links, numbered profile and trial GC root. A subsequent rollback reinstalls the exact previously accepted generation and restores its selection and registration history. If the process stops midway, rerun the same apply to finish an unexpired trial or use rollback. A second candidate waits for the first transaction to finish.

The controller checks the effective unit definitions, their dependencies, the engine’s ownership state, profile links and store paths. If another owner controls these resources, including an older System Manager pilot, `plan` reports the collision. Inspect that owner before migrating it. If drift appears during rollback, the controller reports the conflicting resource and retains the recovery journal. The local service log is available with `journalctl -u sparkwerx-system-guard.service`. The role owns its marker and systemd units only. Tailscale, desktop boot selection, user accounts, GPU drivers and the factory network configuration keep their existing owners.

## Build another canary

Import the same module with a distinct marker in another flake output. Keep the System Manager input and its lock from the reviewed SparkWerx flake. The marker identifies the live effects if two configurations otherwise install identical host files.

```nix
systemConfigs.boot-canary = import ./nix/system {
  inherit system-manager;
  system = "aarch64-linux";
  marker = "boot-trial";
  boot = true;
};
```

Use the same build, plan, trial and confirm sequence with `.#systemConfigs.boot-canary`. Adding a host responsibility requires an explicit change to the module, controller ownership checks and recovery tests. [Ownership checks](../system/observations.py) · [Disposable rehearsal](../tests/fixtures/system_generations/rehearse.sh)

## Verification

On November 29, 2026, the controller passed an offline rehearsal on disposable Debian 12 ARM64 with Nix 2.36 and systemd as PID 1. Both canaries used the pinned, patched System Manager 1.1.0 engine. The rehearsal restored an empty first installation, confirmed a generation, rolled back a boot-enabled trial on timer expiry, and verified both confirmed roots with Nix. An unrelated tmpfiles rule, account and running service provided checks for unintended host changes.

A separate container restart exercised the boot-enabled guard with a simulated change of Linux boot ID. The newly started systemd restored the exact accepted profile and its numbered registrations. A container restart preserves the underlying kernel. A DGX cold boot of this role still needs hardware qualification.

The legacy pilot exercised registration, switching, boot persistence and recovery through separate scripts tied to one machine. This controller carries their recovery requirements into one per-node transaction and keeps the accepted store paths in local state. [Legacy System Manager work](https://github.com/armenr/sparkwerx/tree/fd5cf97b50dacac4692f270aeb76cd6acd4b6d5d/root/system-manager)

# Operator journeys

Start a factory Spark at its terminal after NVIDIA first boot. Once access is established, an operator can use an authenticated interactive terminal from a workstation for the same on-node commands. A separate fleet command can complete a declared join when the workstation is authorized to reach both machines. The role and its verification records belong to each Spark's ordinary Unix account.

### First contact after a wipe

An operator should be able to go from first boot to a verified management login without hunting for a DHCP address, copying a host-key fingerprint to a workstation or setting up a temporary LAN SSH session by hand. If a supported deployment still needs a local-network connection, SparkWerx should guide discovery and verification of the intended machine in one flow. The physical recovery rehearsal used manually pinned LAN SSH so that the workstation operator could drive the Spark's local terminal.

On stock media today, open Terminal **on the Spark**, clone the repo and run the wizard there. Complete local sudo and browser enrollment. For a fleet, run `./sparkwerx management handoff` as the ordinary local user. At the workstation, run `./sparkwerx management verify` and enter the login and stable device ID shown on the Spark. A successful result checks the actual remote account, assigned DNS name and stable device ID over Tailscale SSH. Repeat the handoff at the console if the original enrollment output was lost. A replacement can need its previous machine tag and an SSH rule permitting the new Unix account. These are separate from browser sign-in.

Acceptance for a future cold-start trial starts with an operator who has no saved LAN address or SSH session. Record every manual handoff through the first verified fleet login. A prepared USB, first-boot setup on the device and guided discovery are candidates. The implementation remains open. [First-contact and recovery-media work](https://github.com/armenr/sparkwerx-next/issues/10)

## Operator account

Use `sparkle` as the human administrator on every freshly provisioned node. Give each node a distinct hostname. On NVIDIA’s **Information Sharing Settings** screen, switch off optional analytics, usage sharing and crash reporting before continuing. Verify the choices from the installed system after enrollment and reboot. [NVIDIA first boot](https://docs.nvidia.com/dgx/dgx-spark/first-boot.html#what-to-expect-during-setup) Run the wizard and desktop applications as this ordinary user, and use local `sudo` when a step changes host state. Tailscale SSH uses the operator’s authenticated tailnet identity and the local Unix destination `sparkle@<assigned-DNS-name>`. Each Spark has its own credentials and enrollment.

Scheduled work runs under the identity declared by its systemd unit. It needs no separate interactive maintenance login. Home Manager, the GPU runtime and the role records belong to the operator’s account. Keep the surviving member on its verified account throughout a peer recovery. Keep it as the comparison during graphical acceptance on the pilot. When its own account transitions, check the new SSH login, account-owned state and pair proof.

Full setup enables passwordless `sudo` by default for the existing local administrator named `sparkle`. This lets that account run any command as root without a password prompt. The first change uses its existing administrator authorization. Run `./sparkwerx setup --plan --no-passwordless-sudo` to preview opting out, then `./sparkwerx setup --apply --no-passwordless-sudo` to apply it. Include `--role standalone`, `--role first` or the join options on first use. An opt-out removes a SparkWerx-owned grant. An independently administered grant can still provide passwordless access, and setup reports it.

Once the full setup checks pass on apply, the wizard saves an explicit choice in the ordinary account’s `sudo-preference.json` under `${XDG_STATE_HOME:-$HOME/.local/state}/sparkwerx`. Later full runs resume that choice, including after an interrupted activation. Use `--passwordless-sudo` on a subsequent plan and apply to re-enable it. A preview or an unrelated provider refusal before activation does not save a choice. A factory wipe can erase this account state, so supply the opt-out again when provisioning a fresh home. Cluster-only setup skips sudo policy. Full setup under a different Unix login skips it too.

For this release, enter the username and hostname in NVIDIA first boot and supply the verified management destination to the CLI. A follow-up will let the CLI read a user-owned fleet configuration on the machine running it, whether that is a Spark or the operator’s workstation. It should express a fleet-wide operator account, its passwordless sudo preference, and each node’s hostname and management destination. The configuration and the CLI should feed the same sudo policy provider. Keep hardware and enrollment checks live. File format, path and schema are open. [Baseline and follow-up work](https://github.com/armenr/sparkwerx-next/issues/3)

## First run on a Spark

Connect the ordinary management network, sign in to the intended Unix account and clone the selected SparkWerx release. Run `./sparkwerx` from the checkout. On a recognized Spark, the wizard asks **what are you setting this Spark up to do?** It shows a plan and asks whether to apply. Factory Python runs the entry point. The private skills submodule is optional. `./sparkwerx setup --plan` and `--apply` provide the same workflow for explicit role selections.

| Choice | First plan on this Spark | Successful apply |
| --- | --- | --- |
| Standalone Spark | `./sparkwerx setup --plan --role standalone` | The shared baseline is installed or adopted, and the local GPU result is verified. |
| First member of a new cluster | `./sparkwerx setup --plan --role first --cluster render-lab --port 0` | The local GPU passes without a cable or sibling. Save the **cluster handoff printed by apply**. Obtain the assigned login with `./sparkwerx management handoff`. A display name creates a new cluster UUID. |
| Additional member | `./sparkwerx setup --plan --role join --cluster "$HANDOFF" --peer "$FIRST_LOGIN"` | The joining GPU passes locally. A successful direct join then verifies the collective and records a matching proof on both members. |

For the selected row, review the plan and run the same command with `--apply`. The first member can generate a UUID if no cluster identifier is supplied. Pass the resulting `UUID/FIRST_GPU_DIGEST/PORT` handoff privately to the joining operator. `FIRST_LOGIN` means the permitted Unix user and **assigned Tailscale DNS name** of the first member. The full handoff binds that lookup to a physical GPU and socket. Full setup selects the locked flake’s `#nccl-portable` output. Plan inspects the local cache offline. Apply realizes the output, verifies its manifest and library, and keeps it available through a direct join. To supply an existing build explicitly, pass `--runtime-bundle "$NCCL_BUNDLE"` on the machine running each command. [Runtime bundle](cluster-onboarding.md#select-a-portable-nccl-runtime)

A full plan that reports `insufficient` identifies a provider refusal. Resolve it and repeat the plan. A plan that reports `needs-privileged-read` means the ordinary account cannot verify the loaded AppArmor profiles. On apply, the wizard requests a read-only administrator check. If a pinned helper or session package is unavailable offline, apply prepares Nix and realizes the required output, then checks the candidate against the host. Account activation, management enrollment, the firmware timer, sandbox policy and graphical registration proceed after those checks pass.

### Shared baseline and enrollment

- Setup inspects the Spark, existing user environment and management provider. It uses the pinned Nix release, Home Manager and a dedicated NCCL venv. The firmware check and timer use the existing NVIDIA firmware provider. A firmware update or reboot has its own maintenance decision. [User environment](user-environment.md) · [Firmware delivery](https://github.com/armenr/sparkwerx-next/issues/8)
- Complete Tailscale enrollment and any browser or tailnet approval. Keep a terminal on the Spark available for privileged steps. A local GNOME terminal or an already authenticated interactive login runs those steps on that Spark. Check the console's assigned device identity and account when enabling a new workstation login. [Management bootstrap and verification](management-bootstrap.md)
- The graphical baseline includes the factory GNOME session, Codex CLI, Claude Code, ChatGPT and Claude Desktop. Their scoped AppArmor attachments may need local sudo. An ordinary account can verify their installed files while lacking permission to see the kernel's loaded profiles. In that case setup reports an incomplete plan and an apply can perform the privileged verification. Verify GUI sign-in on the physical display. [Assistant desktops](assistant-desktops.md)
- Hyprland and Noctalia are additional local sessions. Their GDM registration, graphical login tests and optional greeter cutover have distinct checks. Preserve working access to GNOME during qualification. [Local session and greeter procedure](local-sessions.md)

The first member can wait for the second without the cable. Before pair qualification connect the same QSFP socket on both machines and inspect both ConnectX paths. Port 0 is the default. An already connected cable can stay in place. The management login and the collective use their respective management and fabric interfaces. [Cable checkpoint](cluster-onboarding.md#connect-the-cable)

## Stage the cluster before the desktop

Add `--cluster-only` to the local setup commands when proving a cable or recovering an existing fleet first. Choose and preview the role on each node as usual. The first member supplies the same private handoff. Both nodes verify management access, their selected user-owned GPU runtime, and standalone computation. The join still requires a real distributed GPU result and matching records on both Sparks.

The wizard can adopt an existing verified Tailscale service and a current verified NCCL venv on a Spark with a separately owned profile or an older Nix installation. It checks each node’s library digest and ABI. A missing or drifted GPU runtime needs the pinned Nix bootstrap and `#nccl-portable`, or a trusted `--runtime-bundle DIR` supplied by the operator. A new management service uses the pinned Nix bootstrap and normal enrollment. The wizard records the completed scope. Return to the same account and run `./sparkwerx setup --plan` without the scope flag to preview the complete factory software, local sessions and firmware setup.

## Remote fleet administration

A workstation checkout with no arguments shows the fleet commands. For a reachable machine, `./sparkwerx onboard --plan "$LOGIN"`, `onboard --apply` and `qualify` inspect the runtime, provision it and test the GPU. The two-destination `onboard` path can provision and qualify a direct pair. These commands have physical acceptance evidence. The local setup wizard creates the ordinary user's role declaration and qualifies the complete local baseline. [Fleet commands](cluster-onboarding.md) · [Physical fleet evidence](qualification.md)

For a declared pair, use the same release on a workstation authorized for both logins. The **first member is the first argument**. The socket comes from its authenticated declaration.

```sh
./sparkwerx cluster join --plan "$FIRST_LOGIN" "$JOIN_LOGIN"
./sparkwerx cluster join --apply "$FIRST_LOGIN" "$JOIN_LOGIN"
./sparkwerx cluster join --plan "$FIRST_LOGIN" "$JOIN_LOGIN"
```

Use the `--runtime-bundle` option throughout if the deployment selected one. Read-only planning checks node identities, roles, cable, runtimes and available proof. Apply requires both roles to be locally ready, runs a fresh collective over the existing fabric, writes matching membership evidence on both machines and rereads it. A settled pair reports `Join plan: no-change`. A standalone `qualify` or generic pair `onboard` result cannot renew the two role records.

If the fabric and configuration plans show `no-change` but the join plan requests fresh proof, read the reason beneath the qualification record. When a live RoCE GID table is unavailable, check connectivity and repeat the read-only plan. When eligible GIDs differ from the receipt, the plan identifies the affected destination. Run the plan again to see whether the difference persists. A transient difference can clear without an apply. If the setup fingerprint changed or the live GIDs consistently differ, use `cluster join --apply` to qualify the current pair and record its result on both members.

If tailnet policy denies a direct SSH connection from the joining Spark to the first, the local wizard can finish its local baseline and print the workstation join command. Confirm the local GPU passed before switching controllers. A denial need not change either account's SSH authorization.

## Return visits and recovery

- **Same role or interrupted setup.** From the original ordinary account, run `./sparkwerx setup --plan` to inspect the saved selection. Run `--apply` to complete enrollment or verify the baseline. If a collective succeeded but the two membership writes were interrupted, retry the same join apply and plan.
- **Standalone grows into a cluster.** Deliberately choose `--role first` and a cluster name on the existing standalone Spark, review the plan and apply. It retains compatible installations and requalifies the local baseline before offering a handoff. An established `first` or `join` role is bound to its GPU and UUID. During recovery, restore the original role directly.
- **Reboot or lost access.** A saved partner and receipt describe a previous joint result. Verify both endpoints and refresh the role-aware proof after a reboot, runtime change or fabric identity change. If an endpoint cannot be reached, report current health as unknown.
- **Factory recovery.** Choose the authorized recovery target and preserve the other member. Save the cluster UUID, both physical GPU digests, original roles and selected port. Re-enroll the recovered account, verify its assigned login independently, and present the original handoff. If the first login changed, direct and workstation joins can update it after both original GPUs pass. A changed physical member requires separate reassignment review. [Pilot-only recovery and rejoin commands](factory-recovery.md#prove-the-cold-start)

The cluster-only role wizard and the workstation-assisted rejoin passed on the physical pair after the pilot's SSD was erased. A second pilot reboot required a new collective and both nodes retained matching proof. The stock trial used a manually verified LAN terminal for first contact. [Role and login tests](../tests/test_setup.py) · [Recorded hardware results](qualification.md#physical-cold-rejoin-and-pilot-reboot)

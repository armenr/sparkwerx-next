# Firmware on a DGX Spark

On first run, `sparkwerx firmware check` reads the installed versions, cached offers, power state and activation requirements. It works with the checkout and factory Python before installing Nix. An offered version comes from the factory provider for that device. A missing provider, stale catalog, unknown power state or running update is visible in the report. Run any check, status, apply, refresh or reconcile command with `--json` for structured output.

For a Founders Edition Spark, NVIDIA recommends **DGX Dashboard**, available on the local desktop at `http://localhost:11000`. It also documents the factory `fwupd` interface. For a partner system, follow its manufacturer's procedure. SparkWerx respects the Dashboard administrator policy, including `update.enabled = false`. [NVIDIA update guide](https://docs.nvidia.com/dgx/dgx-spark/os-and-component-update.html) · [Dashboard and administrator policy](https://docs.nvidia.com/dgx/dgx-spark/dgx-dashboard.html)

## Check and notify

```sh
./sparkwerx firmware check
nix build .#firmware --out-link result-firmware
fw=$(readlink -f result-firmware)/bin/sparkwerx-firmware
"$fw" schedule plan
sudo "$fw" schedule enable
sudo "$fw" refresh
"$fw" status
```

The default schedule checks daily at 09:00 UTC and catches up after downtime. The optional refresh asks the factory daemon to refresh the configured stable LVFS metadata when due. Disabled, redirected or unsigned remotes remain untouched. Each graphical login starts a notification watcher as the signed-in user. It displays new offers, missing prerequisites and update outcomes, including a report written while the user was away. From a workstation, `sparkwerx firmware status --node USER@TAILSCALE-NAME` reads the most recent saved report through an authorized ordinary account. The report includes its observation time.

To change policy or remove the schedule, run `sudo "$fw" schedule disable`. It checks whether the service has finished before removing its timer, autostart entry and Nix GC root. The local update receipt survives schedule removal. An unresolved flash or activation still needs reconciliation.

### Observe a check-only pilot in GNOME

From the pinned checkout on the pilot, take the ordinary account's baseline before full setup. The last command reads the stable LVFS metadata timestamp and the factory refresh interval in seconds.

```sh
./sparkwerx firmware check --json
./sparkwerx firmware schedule status
./sparkwerx firmware status --json
fwupdmgr --json --no-remote-check --no-metadata-check --no-unreported-check get-remotes |
  python3 -c 'import json,sys; print([{k:r.get(k) for k in ("Enabled","Mtime","RefreshInterval")} for r in json.load(sys.stdin)["Remotes"] if r.get("Id")=="lvfs"])'
```

Record the time in UTC, provider, power, state and offered versions. Keep raw inventories private. `provider=ready` requires the approved stable remote and a valid metadata age under 30 days. An empty target list with stale or unreadable metadata leaves the offer count unconfirmed. Record any existing timer policy and its package. An existing automatic window, foreign unit or different package needs review before choosing check-only.

Use the reviewed full setup to enroll the pilot. In `firmware schedule status`, verify `current=true`, `policy.mode=check` and the expected release's firmware store path. From a GNOME terminal after login, confirm the active local session and check the watcher command against that same store path. If setup enrolled the watcher while GNOME was already running, sign out and back in to exercise graphical autostart.

```sh
loginctl show-session "$XDG_SESSION_ID" -p Active -p Desktop -p Type
pgrep -a -u "$(id -u)" -f '[s]parkwerx-firmware notify --watch'
./sparkwerx firmware schedule status
```

Before the next firing, monitor just the SparkWerx notification method in the ordinary user's session. When observing delivery at login, start the same monitor from a second terminal belonging to that user before login, using `--address "unix:path=/run/user/$(id -u)/bus"` in place of `--session` if the user bus is already running.

```sh
dbus-monitor --session --profile "type='method_call',interface='org.freedesktop.Notifications',member='Notify',arg0='SparkWerx'"
```

The daily timer is due at 09:00 UTC with one minute of scheduling accuracy. A previous missed firing can run on activation. First enrollment can wait until the next day. After the trigger, compare the service result and the saved report from a second terminal.

```sh
./sparkwerx firmware schedule status
./sparkwerx firmware status --json
```

In the schedule output, `observations.timer` shows systemd's `last_trigger_utc` and `next_due_utc`. An active timer can have a next due time before its first firing. `observations.service` shows its `active_state`, `last_start_utc`, `last_exit_utc` and `result`. Timestamps are UTC strings or `null` when unavailable. A never-run oneshot has a null result. A completed service can still have `units.service.need_daemon_reload=true`, which makes the enrollment's `current` field false.

The timer and service observations come from separate systemd units. A manual service start can advance the service times independently. An attended refresh can update the saved report independently of either unit. To verify a calendar check, capture the schedule before and after the due time, look for an advanced trigger followed by a successful service exit, and compare the report's `observed_at` Unix timestamp with that interval, allowing for whole-second resolution. Record the metadata refresh result when present. Leave the timer on its normal schedule for this measurement.

For a new offer or other genuine reportable change, record one `Notify` call, confirm the notice on the GNOME desktop, and keep the monitor running for at least 125 more seconds to cover two watcher polls. A healthy `current` report with zero offers and no receipt, deferral or refresh failure can stay silent. An unchanged event already delivered to this account can also stay silent. If monitoring starts after delivery, record the missed observation and retain the user's notification cache for the next event.

## Authorize updates for the current membership

First-run checks, the check-only timer and notifications work before any update allowance is granted. To permit an attended or automatic update, use the installed `$fw` executable from the build above. Its absolute path under `/nix/store` selects the isolated launcher and pinned operator code. Run the plan while logged in as the ordinary Unix account that completed the setup wizard on this Spark.

**Standalone Spark.** Once the wizard has verified the standalone role, preview and authorize that local account.

```sh
owner=$(id -un)
"$fw" access plan --owner "$owner"
sudo "$fw" access allow --owner "$owner"
```

**Verified pair.** First run `sudo "$fw" refresh` on **both** nodes so each has a report its sibling can read. Then run the following commands independently on each node. Set `peer` to the ordinary account authorized on the *other* node and its full, lowercase Tailscale DNS name. Use that node’s actual login even if the two Unix usernames differ.

```sh
owner=$(id -un)
peer='operator@other-spark.example-tailnet.ts.net'
"$fw" access plan --owner "$owner" --peer "$peer"
sudo "$fw" access allow --owner "$owner" --peer "$peer"
```

Recovery assurance defaults to off. After physically confirming the console or recovery route for the node in front of you, repeat its plan and allow commands with `--recovery-ready` appended to each. This assurance is required before dispatch, and a rolling pair update requires it on both members. A first cluster member awaiting its sibling, or a joining member awaiting mutual qualification, can keep checking and notifying until the wizard verifies the pair.

The allowance binds the approved local account and management identities to the membership observed by the wizard. The firmware service rechecks that membership before dispatch. A root-owned permission marker in `status.json` identifies the binding. Its private policy lives in a matching root-owned file with mode `0600`. Each authorization change uses local sudo. Peer observations run as ordinary users through their existing management access.

**Before changing roles or replacing a sibling**, choose a time outside the automatic maintenance window. Reconcile any open grant or unfinished update on its original members, including an expired grant. An expired grant can still be awaiting the target’s acknowledgment. Run `sudo "$fw" reconcile` on the target, then on the old coordinator, and check both reports. Once the coordinator reports no open grant and both receipts are absent or terminal (`verified` or `declined`), run `sudo "$fw" access hold` on the **old coordinator first**, then on its sibling. On a standalone Spark, run the hold locally. Discovery and the check-only notifications continue during the hold. Keep the old management endpoints reachable through the change so each can verify retirement of the previous allowance. After the wizard verifies the new membership, repeat the appropriate plan and allow sequence.

## Apply one offered release

Use the device ID and version printed by `check`. Save work, drain applications, verify stable power, and make sure the local console or recovery route is available. Keep the system powered while the factory daemon writes firmware. The firmware flow updates one device per operation. DGX Dashboard remains the interface for releases requiring steps or privileges outside this workflow.

```sh
sudo "$fw" apply DEVICE_ID OFFERED_VERSION --work-drained
"$fw" status
sudo "$fw" reconcile
```

SparkWerx checks the current factory offer again at dispatch, including the hardware GUID, AppStream component, exact version, stable remote and strong checksum. The factory libfwupd client submits that specific upgrade with its normal signature and device requirement checks. The managed path recognizes the production NVIDIA embedded controller, SoC and USB-C power delivery components. Additional offers such as UEFI or TPM updates appear in the report with their applicable Dashboard guidance. Device problems, encryption recovery steps, detach instructions, unexpected origins, unavailable factory ABI or ambiguous versions withhold managed installation. [Factory client API](https://fwupd.github.io/libfwupd/method.Client.install_release.html) · [Upstream signature policy](https://github.com/fwupd/fwupd/blob/2.0.20/docs/only-trusted.md) · [Stable LVFS catalog](https://cdn.fwupd.org/downloads/firmware.xml.xz)

| Result | Operator action |
| --- | --- |
| Available | Review the offered version, activation and eligibility. Select a single version for attended apply, or use Dashboard for releases requiring manufacturer review. |
| Scheduled | A pair coordinator has reserved one member and one exact release. The target must accept the matching grant. |
| Applying or unknown | Keep power connected and inspect Dashboard. SparkWerx retains the transaction when the provider response is lost. Recheck the effective state before another attempt. |
| Staged | Perform the required reboot or power cycle yourself when work has drained. Use `reconcile --power-cycled` after completing an explicitly required physical power cycle. |
| Verification pending | The device reports the selected active version. Check management and GPU readiness, then rerun `reconcile`. Pairs also need a fresh fabric collective. |
| Verified | The active version and post-update numerical GPU check passed. In a pair the coordinator can advance once it sees the matching receipt. |

## Automatic maintenance

```sh
"$fw" schedule plan --auto-window 02:00-03:00
sudo "$fw" schedule enable --auto-window 02:00-03:00
```

Choose a daily UTC window of at least ten minutes. An existing check-only schedule must be disabled before changing its policy. The automatic timer wakes every five minutes to exchange progress. It throttles discovery outside the window and refreshes metadata at most daily during scheduled operation. An explicit `refresh` retries a failed metadata check. An already-running flash can finish after the window closes. Reboot and power cycling remain operator actions.

Automatic installation requires verified fleet membership, a verified recovery route, AC power, a compatible stable signed offer, an idle factory daemon and drained GPU work. When fwupd cannot report power, SparkWerx looks for an online kernel-reported mains input or system USB-PD supply. A discharging battery or missing evidence holds the update. Automatic checks also inspect logged-in user sessions for activity. Choose a window in which CPU services and other application jobs are drained. In a pair, configure overlapping windows on both members and ensure their existing ordinary management accounts can read each other’s reports. [Linux power supply interface](https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-power)

The verified coordinator publishes one durable grant. Both timers only read the sibling report over ordinary Tailscale SSH. Each member performs authorized work using its own local timer. An unavailable sibling, inconsistent membership or stale peer report holds the roll. The coordinator waits for a matching terminal receipt. An expired grant may be declined before dispatch. A lost response after dispatch keeps the sibling on hold through re-observation and qualification. This coordination covers SparkWerx operations. Schedule separate Dashboard or enterprise maintenance through the same operator window.

For an attended pair update, publish recent reports on both nodes with `refresh`. To update the coordinator, use the ordinary local `apply` command. To update its sibling, first run `apply DEVICE_ID OFFERED_VERSION --peer --work-drained` on the coordinator. Then run `apply DEVICE_ID OFFERED_VERSION --work-drained` on the sibling. A workstation operator can run these through two existing authorized sessions. An automatic timer cannot consume an attended grant.

## Fleet wizard integration

First-run discovery needs no topology and installs no persistent state. The firmware timer and provider consume the fleet wizard’s verified membership through `lib.firmware_topology.read_topology()`. An embedding caller can instead pass `Host(topology=read_topology)` to `firmware.cli.main`. The callback returns `None` for unknown, stale, ambiguous or unreadable membership. Discovery continues. Managed installation waits for fresh evidence.

| Adapter field | Required value |
| --- | --- |
| `verified`, `mode` | Boolean true and either `standalone` or `pair`. |
| `member_id`, `generation` | Stable physical member ID and verified membership revision. Both pair members use the same revision. IDs use 1–128 letters, numbers, periods, underscores or hyphens, starting with a letter or digit. |
| `local_account`, `recovery_ready` | Ordinary local operator account and a boolean confirming a usable recovery route. Standalone recovery runs `sparkwerx qualify local` as this account to verify the GPU on this Spark. |
| Pair fields | `coordinator_id`, `peer_id`, `local_destination`, `peer_destination` (each `USER@TAILSCALE-NAME`) and physical `port` (0 or 1). The coordinator must be one of the two members. |

The access adapter registers its commands through `add_arguments` and `dispatch`. For a new pair grant, the public permission marker must identify the same member, bind to the verified membership generation and report `held=false`. A held peer can still provide a terminal receipt. A fixed read-only helper checks root ownership and file permissions on the peer. An unreachable peer preserves the local report and postpones the update.

The package owns the controller, timer and graphical launcher. NVIDIA’s factory OS owns its firmware daemon, signing policy and hardware plugins. SparkWerx uses the local factory client ABI rather than installing another daemon over it. The adapter was exercised with Ubuntu Noble ARM64 fwupd 1.9.16 and 2.0.20. Recheck the factory and upstream versions when qualifying a new release. [Ubuntu factory distribution package](https://packages.ubuntu.com/noble-updates/fwupd) · [Upstream releases](https://github.com/fwupd/fwupd/releases)

The Nix closure supplies libnotify for desktop delivery. The locked Nixpkgs recipe selected libnotify 0.8.9, matching the GNOME stable release checked November 29, 2026. [GNOME release directory](https://download.gnome.org/sources/libnotify/0.8/)

## Verification

On November 29, 2026, read-only factory commands on two physical Sparks each returned 14 detected devices, 10 updatable devices, and three available updates. The embedded controller and two UEFI offers all required AC power and a reboot. On both hosts, an ordinary user read `PowerState=ac` from fwupd’s `GetReportMetadata` call. Both devices reported NVIDIA as the system manufacturer, `NVIDIA_DGX_Spark` as the product, and the NVIDIA/DGX Spark pair in the factory OOBE identity file. The capture used the existing metadata. It establishes factory identification, power observation and offer shape. Physical flash, reboot activation and post-flash GPU/fabric verification need an authorized maintenance window. [NVIDIA system identification reference](https://github.com/NVIDIA/dgx-spark-skills/blob/main/skills/dgx-spark-skills/references/identify-spark-system/references/spark-systems.yaml) · [Delivery and hardware evidence](https://github.com/armenr/sparkwerx-next/issues/8)

On disposable ARM64 Linux, the packaged systemd timer fired and wrote a report readable by an ordinary user. GIO launched the installed desktop entry, delivered a deduplicated D-Bus notification and released the watcher after disable. Exact-version flash responses, daemon loss, post-staging power-cycle instructions, grant expiry and alternating two-member qualification are covered by deterministic fixtures. [Timer rehearsal](../tests/firmware_schedule_systemd.py) · [Desktop notification rehearsal](../tests/firmware_notify_dbus.py) · [Rolling update tests](../tests/test_firmware_updates.py)

The public `f9844ca` firmware package ran on a clean Ubuntu 24.04.5 ARM64 system. Systemd 255.4 ran the scheduled check, and the desktop launcher delivered one D-Bus notification across three launches by an ordinary user. The installed wrapper enforced the root and ordinary-account access rules and held updates when the machine had no verified membership. Its standalone recovery check invoked the public `sparkwerx qualify local` command using the ordinary account and factory Python. On the physical pilot that command verified all 1,048,576 GPU results. Physical firmware activation and post-flash requalification remain pending.

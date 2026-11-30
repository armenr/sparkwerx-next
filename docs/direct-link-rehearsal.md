# Direct-link NetworkManager rehearsal

On November 30, 2026, the disposable two-node test reproduced the recurring IP configuration failure and found a candidate for an opt-in direct-link profile. The candidate kept all four rail endpoints connected for 204 seconds. Its qualification on DGX hardware remains open under [issue #15](https://github.com/armenr/sparkwerx-next/issues/15).

## Test setup

Two isolated ARM64 Ubuntu 24.04.5 network namespaces each ran NetworkManager `1.46.0-1ubuntu2.9`. Two direct virtual Ethernet pairs represented the two PCIe paths of one cabled socket. A third independent pair carried continuous management traffic and the IPv4 default route. The rails had carrier and no DHCP server or IPv6 router advertisements. The test used the stock retry count and timeouts.

Each rail started with an interface-bound wired profile using automatic IPv4 and IPv6. The candidate added one owned profile per rail with IPv4 disabled, IPv6 link-local required (`ipv6.may-fail=no`) and `ipv6.never-default=yes`. The fixture used autoconnect priority 100 over the original priority 0. Record competing profiles and priorities on the actual hosts before choosing a value. [NetworkManager profile settings](https://networkmanager.dev/docs/api/latest/nm-settings-nmcli.html)

## Measurements

| Stage | Result |
| --- | --- |
| Automatic IPv4 and IPv6 | Each of the four rail endpoints went from IP configuration (70) to failed (120) with reason 5 four times. Successive failures were 45 seconds apart. |
| Owned link-local profiles | All four endpoints remained activated (100) for 204 seconds with the same single IPv6 link-local address per endpoint. Each rail delivered three of three scoped echoes in each direction. |
| Repeat apply | Zero file writes and zero activation requests. The same profile files and active UUIDs remained in place. |
| Management | 1,232 of 1,232 echoes arrived in each direction. Route monitoring observed zero default-route changes. |
| Rollback | Removing only the four owned profiles restored the original profile inventory, UUIDs, effective settings, file bytes, inodes, modes, owners, modification times and IPv4/IPv6 default-route tables. Automatic activation resumed and produced reason 5 again on every rail endpoint. |

The live test activated NetworkManager keyfiles. A separate offline render with Noble Netplan `1.1.2-8ubuntu1~24.04.3` exposed a translation issue. With `dhcp4: false`, `dhcp6: false`, `accept-ra: false` and `link-local: [ipv6]`, the generated keyfile selected IPv4 link-local and IPv6 ignore. Explicit NetworkManager passthrough values for `ipv4.method=disabled` and `ipv6.method=link-local` produced the requested methods. Inspect the generated keyfile and effective active profiles before accepting a Netplan-backed implementation. [Netplan backend-specific configuration](https://netplan.readthedocs.io/en/stable/netplan-yaml/#back-end-specific-configuration-parameters)

## First field check with factory networking

The physical pair previously completed the GPU collective on layer-2 RoCE v1 with no assigned rail addresses. Its broader receipt sometimes expired as unused v2 addresses came and went. SparkWerx now prefers common v1 for an unnumbered direct link and checks the exact GID each rank used on each rail. This only affects the qualification workers and their evidence. NetworkManager still owns its activation attempts and can still show the desktop notification. [Physical measurements](qualification.md) · [Operator procedure](cluster-onboarding.md#commission-a-cabled-pair)

With the integrated candidate, run the existing fleet `cluster join --apply` once to obtain new member receipts. Record the selected version and local GID indices, verified numerical output, NET/IB channels and TX/RX counters on both rails. Repeat `cluster join --plan` across at least four factory retry intervals, including observations with and without assigned link-local addresses. Require the member proof to remain current in each preview. The disposable CLI exercises these address transitions and detects replacement of a selected GID. Physical persistence across transitions still requires this field check.

## Criteria for an opt-in network profile trial and promotion

The prototype fits one explicit choice in the two-node wizard after discovery has identified the cabled socket and both paths. Keep the existing-fabric option as the default. Standalone compute requires no rail profile. The current `--managed-ipv4` transaction adds static addresses and preserves the other profile settings, including DHCP policy. A link-local trial would need to preview and own the per-rail NetworkManager settings, reuse the transaction for activation, resume and rollback, and run the same GPU qualifier for proof.

1. Obtain approval for a field trial. Privately identify both endpoints and their candidate profiles on each Spark, determine their configuration owner, and preview changes to exactly those rails. Decline a competing or ambiguous profile.
2. Verify actual NetworkManager profile selection and IP methods on both Sparks. Observe the rails through at least four original retry intervals and record whether the console notification recurs. Confirm the authenticated management connections and default routes stay usable.
3. To qualify stable RoCE v2 as a benefit of the profile, the trial must require v2 in the existing two-rank qualifier and report that selection on both ranks. The default unnumbered run can legitimately select v1. Require NET/IB transport and payload evidence on both rails, verified output on both GPUs, and consistently current receipts across subsequent retry intervals. Repeat the public plan to verify zero configuration changes.
4. Repeat qualification after an approved reboot. Demonstrate that removing the trial-owned profiles restores the original profiles, effective methods and default routes while management remains usable. GDM, Tailscale, ConnectX GIDs, GPU transport and reboot persistence need physical observations.

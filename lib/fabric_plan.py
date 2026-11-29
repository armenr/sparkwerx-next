"""Compute a pair's IPv4 delta from discovery, without changing either host."""

from ipaddress import IPv4Interface, IPv4Network
import re

from lib.fabric_ports import link_state, selected_paths
from lib.inspect_spark import FABRIC_REASONS


POOL = IPv4Network("10.20.0.0/16")
ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
DNS_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
RDMA_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}")


class Insufficient(ValueError):
    """An operator-facing diagnosis. Inventory contents must be validated before display."""


def _peer(value):
    if isinstance(value, str):
        account, _, host = value.partition("@")
        if (ACCOUNT.fullmatch(account) and len(host) <= 253 and
                not re.fullmatch(r"[.0-9]+", host) and
                all(DNS_LABEL.fullmatch(label) for label in host.split("."))):
            return value
    raise Insufficient("A validated USER@PEER destination is required for each Spark.")


def _addresses(value):
    if not isinstance(value, list):
        raise Insufficient("IPv4 address inventory is unavailable.")
    result = []
    for cidr in value:
        if not isinstance(cidr, str) or "/" not in cidr:
            raise Insufficient("An IPv4 interface prefix is unreadable.")
        try:
            result.append(IPv4Interface(cidr))
        except ValueError:
            raise Insufficient("An IPv4 interface prefix is unreadable.") from None
    return result


def _inventory(config):
    if isinstance(config, dict) and isinstance(config.get("reason"), str) and config["reason"] in FABRIC_REASONS:
        raise Insufficient(config["reason"])
    if not isinstance(config, dict) or "reason" not in config or config["reason"] is not None:
        raise Insufficient("Complete IPv4 route, address and effective Netplan observations are required.")
    networks, routes = config.get("networks"), config.get("routes")
    if not isinstance(networks, dict) or not isinstance(routes, list):
        raise Insufficient("The IPv4 route or address inventory is unavailable.")
    if any(not isinstance(dev, str) or not dev for dev in networks):
        raise Insufficient("An IPv4 interface observation is unreadable.")
    addresses = {dev: _addresses(cidrs) for dev, cidrs in networks.items()}
    destinations = []
    for route in routes:
        if not isinstance(route, dict):
            raise Insufficient("An IPv4 route observation is unreadable.")
        dev, dst = route.get("dev"), route.get("dst")
        if not isinstance(dev, str) or not dev or not isinstance(dst, str):
            raise Insufficient("An IPv4 route observation is unreadable.")
        try:
            network = IPv4Network("0.0.0.0/0" if dst == "default" else dst)
        except ValueError:
            raise Insufficient("An IPv4 route prefix is unreadable.") from None
        destinations.append((dev, network))
    return addresses, destinations


def _safe_host(address):
    ip, network = address.ip, address.network
    return (not (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or
                 ip.is_unspecified or ip.packed[0] == 0) and 0 < network.prefixlen < 32 and
            (network.prefixlen == 31 or ip not in (network.network_address, network.broadcast_address)))


def _conflicts(subnet, name, inventory):
    addresses, routes = inventory
    own = addresses[name]
    if any(netdev != name and subnet.overlaps(addr.network)
           for netdev, entries in addresses.items() for addr in entries):
        return True
    # The kernel can install a connected route and local/broadcast host routes
    # for an address already live on this path. Ignore only these exact routes.
    for dev, route in routes:
        if route.prefixlen == 0 and dev not in (name, "*"):
            continue
        if not route.overlaps(subnet):
            continue
        if dev == name and any(route == addr.network or
                               (route.prefixlen == 32 and route.network_address in
                                (addr.ip, addr.network.network_address, addr.network.broadcast_address))
                               for addr in own):
            continue
        return True
    return False


def check_host_conflicts(host_plan, fabric_config):
    """Recheck planned addresses against this host's current route and address tables."""
    inventory = _inventory(fabric_config)
    if not isinstance(host_plan, dict) or not isinstance(host_plan.get("interfaces"), list):
        raise Insufficient("The endpoint plan is incomplete.")
    rows = host_plan["interfaces"]
    if len(rows) != 2 or any(not isinstance(row, dict) for row in rows):
        raise Insufficient("Both endpoint paths are required.")
    seen_names, seen_subnets = set(), []
    for row in rows:
        name = row.get("name")
        if not isinstance(name, str) or name not in inventory[0] or name in seen_names:
            raise Insufficient("The selected path's live address observation is missing or ambiguous.")
        desired = _addresses([row.get("desired_ipv4")])[0]
        if not _safe_host(desired):
            raise Insufficient("The planned address is unsuitable for a direct IPv4 path.")
        if inventory[0][name] not in ([], [desired]):
            raise Insufficient("A selected path has an unexpected live IPv4 address.")
        if (any(desired.network.overlaps(other) for other in seen_subnets) or
                _conflicts(desired.network, name, inventory)):
            raise Insufficient("A fabric subnet overlaps another address or route.")
        seen_names.add(name)
        seen_subnets.append(desired.network)


def _endpoint(row, config, inventory):
    name, mtu, roce = row["name"], row.get("mtu"), row.get("roce")
    if not isinstance(roce, str) or not RDMA_NAME.fullmatch(roce):
        raise Insufficient(f"{name} lacks a verified RoCE device.")
    if (type(row.get("speed_mbps")) is not int or row["speed_mbps"] <= 0 or
            type(mtu) is not int or not 68 <= mtu <= 65535):
        raise Insufficient(f"{name} lacks a usable negotiated speed or MTU.")
    if not isinstance(config.get("persistent"), dict):
        raise Insufficient(f"{name} lacks an effective Netplan observation.")
    entry = config["persistent"].get(name)
    if not isinstance(entry, dict) or "mtu" not in entry:
        raise Insufficient(f"{name} lacks an effective Netplan observation.")
    saved_mtu = entry["mtu"]
    if saved_mtu is not None and (type(saved_mtu) is not int or saved_mtu != mtu):
        raise Insufficient(f"{name} has different live and persistent MTUs.")
    live, saved = _addresses(row.get("ipv4")), _addresses(entry.get("ipv4"))
    if inventory[0].get(name) != live:
        raise Insufficient(f"{name} has inconsistent live IPv4 observations.")
    if len(live) > 1 or len(saved) > 1 or (live and saved and live != saved):
        raise Insufficient(f"{name} has multiple or incompatible live and persistent IPv4 addresses.")
    if (live or saved) and not _safe_host((live or saved)[0]):
        raise Insufficient(f"{name} lacks a usable IPv4 unicast endpoint address.")
    return {"name": name, "pci_bdf": row["pci_bdf"], "roce": roce, "mtu": mtu,
            "persistent_mtu": saved_mtu, "ipv4": [str(addr) for addr in live],
            "persistent_ipv4": [str(addr) for addr in saved]}


def _observed(row):
    entries = row["ipv4"] or row["persistent_ipv4"]
    return IPv4Interface(entries[0]) if entries else None


def _choose_address(subnet, rank, used):
    # Prefer vendor host numbers. A smaller adopted subnet may have only two usable addresses.
    for offset in (11 + rank, 12 - rank, 1, 2, 0):
        if offset >= subnet.num_addresses:
            continue
        candidate = IPv4Interface((int(subnet.network_address) + offset, subnet.prefixlen))
        if _safe_host(candidate) and candidate not in used:
            return candidate
    raise Insufficient("The observed fabric subnet has no compatible peer address.")


def _describe(peer, row):
    desired = row["desired_ipv4"]
    live = "keep" if row["ipv4"] else "add"
    saved = "keep" if row["persistent_ipv4"] else "add"
    mtu_setting = row["persistent_mtu"] if row["persistent_mtu"] is not None else "unset"
    return (f"{peer} {row['name']} ({row['pci_bdf']}, {row['roce']}): "
            f"{live} live IPv4 {desired}, {saved} Netplan IPv4 {desired}, "
            f"keep live MTU {row['mtu']} and Netplan MTU {mtu_setting}.")


def plan_fabric(nodes, port):
    """Return a status, printable per-endpoint delta or diagnosis, and a validated pair plan."""
    try:
        if (not isinstance(nodes, (tuple, list)) or len(nodes) != 2 or
                any(not isinstance(node, dict) for node in nodes)):
            raise Insufficient("Two Spark observations are required.")
        if link_state(nodes, port) != "connected-unverified":
            raise Insufficient("Confirm the selected socket and carrier on both PCI paths at both ends.")
        peers = [_peer(node.get("peer")) for node in nodes]
        digests = [node.get("gpu_digest") for node in nodes]
        if (len(set(peers)) != 2 or any(not isinstance(d, str) or not re.fullmatch("[a-f0-9]{64}", d)
                                       for d in digests) or digests[0] == digests[1]):
            raise Insufficient("Distinct destinations and stable GPU identities are required.")
        plans, inventories = {}, []
        for peer, node in zip(peers, nodes):
            try:
                if node.get("ordinary_ipv4_default") is not True:
                    raise Insufficient("Confirm an ordinary physical IPv4 management default route.")
                config = node.get("fabric_config")
                inventory = _inventory(config)
                paths = [_endpoint(row, config, inventory) for row in selected_paths(node["interfaces"], port)]
                if paths[0]["roce"] == paths[1]["roce"]:
                    raise Insufficient("The two PCI paths have an ambiguous RoCE device mapping.")
                if any(route.prefixlen == 0 and dev == path["name"]
                       for dev, route in inventory[1] for path in paths):
                    raise Insufficient("A selected fabric path carries a default route.")
                plans[peer] = {"gpu_digest": node["gpu_digest"], "interfaces": paths}
                inventories.append(inventory)
            except Insufficient as error:
                raise Insufficient(f"{peer}: {error}") from None

        # Reserve all existing path subnets before assigning to any empty path.
        pairs = list(zip(*(plans[peer]["interfaces"] for peer in peers)))
        reserved = []
        for path_a, path_b in pairs:
            if path_a["mtu"] != path_b["mtu"]:
                raise Insufficient("Peer MTUs differ on a selected fabric path.")
            observed = [addr for addr in (_observed(path_a), _observed(path_b)) if addr is not None]
            if len(observed) == 2 and (observed[0] == observed[1] or observed[0].network != observed[1].network):
                raise Insufficient("Peer addresses must be distinct and belong to the same direct subnet.")
            subnet = observed[0].network if observed else None
            if subnet and any(other and subnet.overlaps(other) for other in reserved):
                raise Insufficient("The two PCI paths have overlapping IPv4 subnets.")
            reserved.append(subnet)

        for index, paths in enumerate(pairs):
            subnet = reserved[index]
            if subnet is None:
                subnet = next((net for net in POOL.subnets(new_prefix=24)
                               if not any(other and net.overlaps(other) for other in reserved) and
                               not any(_conflicts(net, path["name"], inventory)
                                       for path, inventory in zip(paths, inventories))), None)
                if subnet is None:
                    raise Insufficient("No available /24 remains in the direct fabric address pool.")
                reserved[index] = subnet
            used = {_observed(path) for path in paths}
            for rank, endpoint in enumerate(sorted(range(2), key=digests.__getitem__)):
                path = paths[endpoint]
                desired = _observed(path) or _choose_address(subnet, rank, used)
                path["desired_ipv4"] = str(desired)
                used.add(desired)

        for peer, node in zip(peers, nodes):
            try:
                check_host_conflicts(plans[peer], node["fabric_config"])
            except Insufficient as error:
                raise Insufficient(f"{peer}: {error}") from None
        lines = [_describe(peer, row) for peer in peers for row in plans[peer]["interfaces"]]
        changed = any(not row["ipv4"] or not row["persistent_ipv4"] for paths in pairs for row in paths)
        return "changes" if changed else "no-change", lines, plans
    except Insufficient as error:
        return "insufficient", [str(error)], {}

"""Read-only remote probe. The management command sends this file on SSH stdin."""

import argparse
from fnmatch import fnmatchcase
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import uuid


# DGX Spark has two PCIe paths to each physical QSFP port.
FACTORY_UPLINKS = {"enp1s0f0np0": 0, "enP2p1s0f0np0": 0, "enp1s0f1np1": 1, "enP2p1s0f1np1": 1}
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-1][0-9a-f]\.[0-7]")
IFNAME = re.compile(r"[A-Za-z0-9_.-]{1,15}")
LIVE_UNKNOWN = "Live IPv4 addresses or policy routes could not be inspected."
NETPLAN_UNKNOWN = "The merged Netplan configuration could not be inspected."
OWNER_UNKNOWN = "A selected interface has a competing or unsupported persistent definition."
PORT_UNKNOWN = "The selected QSFP port has no identified Ethernet paths."
MANAGER_UNKNOWN = "NetworkManager profiles for the selected interfaces could not be confirmed."
LINK_COMPLEX = "A selected interface has additional link, address or routing settings."
FABRIC_REASONS = {LIVE_UNKNOWN, NETPLAN_UNKNOWN, OWNER_UNKNOWN, MANAGER_UNKNOWN, LINK_COMPLEX, PORT_UNKNOWN}


class ObservationError(Exception):
    """Contains only one of the fixed, public-safe reasons above."""


def output(args):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, text=True, timeout=5,
                                env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return result.stdout


def positive(value):
    return int(value) if value and value.isascii() and value.isdigit() and int(value) > 0 else None


def read(path):
    try:
        return Path(path).read_text().strip(" \t\r\n\0")
    except (OSError, UnicodeError):
        return None


def private_digest(source, value):
    try:
        identifier = uuid.UUID(value or "")
    except ValueError:
        return None
    if identifier.int == 0:
        return None
    return hashlib.sha256(b"sparkwerx:" + source.encode() + b":" + identifier.bytes).hexdigest()


def dgx_release():
    versions = {}
    for line in (read("/etc/dgx-release") or "").splitlines():
        key, _, value = line.partition("=")
        if key in ("DGX_OTA_VERSION", "DGX_SWBUILD_VERSION"):
            versions[key] = value.strip().strip("\"'")
    return versions.get("DGX_OTA_VERSION") or versions.get("DGX_SWBUILD_VERSION") or None


def gpu_identity():
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,uuid", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=8, check=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None, None
    rows = result.stdout.strip().splitlines()
    if len(rows) != 1:
        return None, None
    name, _, raw_uuid = rows[0].partition(",")
    gpu_uuid = raw_uuid.strip()
    digest = private_digest("gpu", gpu_uuid[4:]) if gpu_uuid.startswith("GPU-") else None
    return name.strip(), digest


def network():
    sysnet = Path("/sys/class/net")
    try:
        devices = list(sysnet.iterdir())
    except OSError:
        return None, None
    ports = []
    ordinary = set()
    for device in sorted(devices):
        pci = device / "device"
        if not pci.is_dir() or read(device / "type") != "1":
            continue
        vendor, product = read(pci / "vendor"), read(pci / "device")
        if vendor == "0x15b3" and product == "0x1021" and not (pci / "physfn").exists():
            # Switchdev VF/SF representors can share the uplink's PCI parent.
            # Only a physical port's carrier is evidence about its cable.
            port_name = read(device / "phys_port_name")
            if port_name and port_name not in {"p0", "p1"}:
                continue
            carrier = {"1": True, "0": False}.get(read(device / "carrier"))
            port = int(port_name[1:]) if port_name else FACTORY_UPLINKS.get(device.name)
            bdf = pci.resolve().name.lower()
            speed = positive(read(device / "speed"))
            ports.append({
                "name": device.name, "carrier": carrier,
                "speed_mbps": speed if carrier else None, "qsfp_port": port,
                "pci_bdf": bdf if BDF.fullmatch(bdf) else None, "roce": None,
                "mtu": positive(read(device / "mtu")), "ipv4": None,
            })
        elif vendor and vendor != "0x15b3":
            ordinary.add(device.name)
    routes = read("/proc/net/route")
    default_route = None
    if routes is not None:
        default_route = any(
            len(fields) >= 4 and fields[0] in ordinary and fields[1] == "00000000"
            and int(fields[3], 16) & 1
            for fields in (line.split() for line in routes.splitlines()[1:])
        )
    return ports, default_route


def add_roce(ports):
    # GID entries bind an RDMA port to its Ethernet device, including after udev renames.
    names = {row["name"]: set() for row in ports}
    for path in Path("/sys/class/infiniband").glob("*/ports/*/gid_attrs/ndevs/*"):
        dev = read(path)
        if dev in names:
            names[dev].add(path.parents[4].name)
    if any(not choices for choices in names.values()):
        try:
            links = json.loads(output(["rdma", "-j", "link", "show"]) or "[]")
            for link in links:
                if link.get("netdev") in names and isinstance(link.get("ifname"), str):
                    names[link["netdev"]].add(link["ifname"])
        except (ValueError, TypeError, AttributeError):
            pass
    if any(not choices for choices in names.values()):
        for line in (output(["ibdev2netdev"]) or "").splitlines():
            match = re.fullmatch(r"(\S+)\s+port\s+\d+\s+==>\s+(\S+)\s+\(\w+\)", line.strip())
            if match and match[2] in names:
                names[match[2]].add(match[1])
    for row in ports:
        choices = names[row["name"]]
        if len(choices) == 1:
            row["roce"] = next(iter(choices))


def ip_rows(*args):
    try:
        rows = json.loads(output(["ip", "-j", *args]) or "")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError
    except ValueError:
        raise ObservationError(LIVE_UNKNOWN) from None
    return rows


def live_networks(ports, selected):
    networks = {}
    for row in ip_rows("address", "show"):
        dev = row["ifname"]
        if dev in selected and (row.get("master") or row.get("link")
                                or any((Path("/sys/class/net") / dev).glob("upper_*"))):
            raise ObservationError(LINK_COMPLEX)
        addresses = []
        for entry in row["addr_info"]:
            if entry["family"] == "inet":
                if dev in selected and ("peer" in entry or entry.get("dynamic")):
                    raise ObservationError(LINK_COMPLEX)
                address = ipaddress.IPv4Interface(f"{entry['local']}/{entry['prefixlen']}")
                addresses.append(str(address))
        networks[dev] = sorted(addresses)
    for row in ports:
        row["ipv4"] = networks.get(row["name"])
    if not selected.issubset(networks):
        raise ObservationError(LIVE_UNKNOWN)
    return networks


def live_routes(selected):
    routes = []
    for row in ip_rows("-4", "route", "show", "table", "all"):
        if (row.get("type") in {"local", "broadcast"} and row.get("protocol") == "kernel"
                and row.get("table") in ("local", 255)):
            continue
        raw = row["dst"]
        dst = ipaddress.IPv4Network("0.0.0.0/0" if raw == "default" else raw)
        # A discard route has no egress device, but its prefix still conflicts.
        devs = [hop["dev"] for hop in row["nexthops"]] if "nexthops" in row else [row.get("dev", "*")]
        # Only a kernel-generated connected route can be reused on the same
        # selected device. Preserve an overlapping policy or gateway route as
        # a conflict, even when its prefix and egress device are identical.
        connected = (row.get("protocol") == "kernel" and row.get("scope") == "link"
                     and row.get("type", "unicast") == "unicast"
                     and row.get("table", "main") in ("main", 254)
                     and not (row.keys() & {"gateway", "via", "nexthops", "nhid"}))
        if dst.prefixlen and selected.intersection(devs) and not connected:
            devs.append("*")
        for dev in devs:
            routes.append({"dev": dev, "dst": "default" if dst.prefixlen == 0 else str(dst)})
    return routes


def netplan_reader():
    try:
        import yaml
    except ImportError:
        raise ObservationError(NETPLAN_UNKNOWN) from None

    # A non-searchable hierarchy can look empty to a glob. Netplan itself
    # merges /lib, /etc and /run, including overrides of same-name files.
    elevated = False
    effective_files = {}
    for directory in ("/lib/netplan", "/etc/netplan", "/run/netplan"):
        try:
            for entry in Path(directory).iterdir():
                if entry.suffix == ".yaml":
                    effective_files[entry.name] = entry
        except FileNotFoundError:
            continue
        except OSError:
            elevated = True
            break
    if not elevated:
        if not effective_files and os.access("/usr/sbin/netplan", os.X_OK):
            return lambda key: None
        elevated = any(not os.access(path, os.R_OK) for path in effective_files.values())

    def get(key):
        nonlocal elevated
        args = ["/usr/sbin/netplan", "get", key]
        data = None
        if not elevated or os.geteuid() == 0:
            data = output(args)
        if data is None and os.geteuid() != 0:
            data = output(["sudo", "-n", *args])
            elevated = True
        if data is None:
            raise ObservationError(NETPLAN_UNKNOWN)
        try:
            return yaml.safe_load(data)
        except yaml.YAMLError:
            raise ObservationError(NETPLAN_UNKNOWN) from None

    return get


def would_match(name, ident, definition):
    if ident == name or definition.get("set-name") == name:
        return True
    if "match" not in definition:
        return False
    match = definition["match"]
    if not isinstance(match, dict):
        raise ObservationError(OWNER_UNKNOWN)
    if "name" in match and not fnmatchcase(name, match["name"]):
        return False
    link = Path("/sys/class/net") / name
    if "driver" in match:
        drivers = match["driver"]
        if isinstance(drivers, str):
            drivers = [drivers]
        driver_path = link / "device/driver"
        if driver_path.exists() and not any(fnmatchcase(driver_path.resolve().name, d) for d in drivers):
            return False
    if "macaddress" in match:
        # A renderer can match the permanent address of a spoofed device.
        mac = read(link / "address")
        if mac and mac.lower() != match["macaddress"].lower():
            if read(link / "addr_assign_type") == "0":
                return False
    return True


def selected_settings(name, definition):
    supported = {"renderer", "match", "addresses", "mtu", "optional", "dhcp4", "dhcp6", "link-local",
                 "accept-ra", "wakeonlan", "networkmanager"}
    if (definition.keys() - supported or definition.get("dhcp4") or definition.get("dhcp6")
            or definition.get("match", {"name": name}) != {"name": name}
            or "ipv4" in definition.get("link-local", [])
            or definition.get("networkmanager", {}).keys() - {"uuid", "name"}):
        raise ObservationError(LINK_COMPLEX)
    addresses = []
    for value in definition.get("addresses", []):
        if not isinstance(value, str):
            raise ObservationError(LINK_COMPLEX)
        address = ipaddress.ip_interface(value)
        if address.version == 4:
            addresses.append(str(address))
    mtu = definition.get("mtu")
    if mtu is not None and (type(mtu) is not int or mtu <= 0):
        raise ObservationError(LINK_COMPLEX)
    return {"ipv4": sorted(addresses), "mtu": mtu}


def netplan_settings(selected):
    get = netplan_reader()
    # Restrict privileged queries to wired definitions and link membership.
    # All parsing and filtering happens on the node. No source YAML, profile
    # identifiers, MACs, connection names or command diagnostics leave it.
    ethernet = get("ethernets") or {}
    renderer = get("renderer")
    settings = {}
    nm_rendered = set()
    for dev in selected:
        for ident, definition in ethernet.items():
            if ident != "renderer" and ident != dev and would_match(dev, ident, definition):
                raise ObservationError(OWNER_UNKNOWN)
        definition = ethernet.get(dev, {})
        settings[dev] = selected_settings(dev, definition)
        if definition.get("renderer", ethernet.get("renderer", renderer)) == "NetworkManager":
            nm_rendered.add(dev)
    for group in ("bonds", "bridges", "vrfs", "vlans"):
        for ident, definition in (get(group) or {}).items():
            if ident == "renderer":
                continue
            if (ident in selected or definition.get("link") in selected
                    or selected.intersection(definition.get("interfaces", []))):
                raise ObservationError(OWNER_UNKNOWN)
    return settings, nm_rendered


def check_networkd(selected):
    # On stock Ubuntu networkd records which .network file owns the link.
    # A separate active rule would compete with our Netplan definition.
    for dev in selected:
        index = positive(read(Path("/sys/class/net") / dev / "ifindex"))
        if index is None:
            raise ObservationError(OWNER_UNKNOWN)
        state = Path("/run/systemd/netif/links") / str(index)
        try:
            lines = state.read_text().splitlines()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError):
            raise ObservationError(OWNER_UNKNOWN) from None
        for line in lines:
            key, _, value = line.partition("=")
            if key == "NETWORK_FILE" and value and value != f"/run/systemd/network/10-netplan-{dev}.network":
                raise ObservationError(OWNER_UNKNOWN)


def check_nm_profiles(selected, nm_rendered):
    # Query only D-Bus connection object paths, ownership flags and filenames
    # for these two devices. NM includes unsaved factory defaults among them.
    nm = "org.freedesktop.NetworkManager"
    root = "/org/freedesktop/NetworkManager"
    if not (nm_rendered or shutil.which("NetworkManager") or shutil.which("nmcli")):
        return

    def bus(*args):
        value = output(["busctl", "--system", *args])
        if value is None:
            raise ObservationError(MANAGER_UNKNOWN)
        return shlex.split(value)

    def prop(path, interface, field):
        values = bus("get-property", nm, path, nm + "." + interface, field)
        if len(values) < 2:
            raise ObservationError(MANAGER_UNKNOWN)
        return values

    running = bus("call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                  "NameHasOwner", "s", nm)
    if running == ["b", "false"] and not nm_rendered:
        return
    if running != ["b", "true"]:
        raise ObservationError(MANAGER_UNKNOWN)
    for dev in selected:
        device = bus("call", nm, root, nm, "GetDeviceByIpIface", "s", dev)
        if len(device) != 2 or device[0] != "o":
            raise ObservationError(MANAGER_UNKNOWN)
        paths = prop(device[1], "Device", "AvailableConnections")
        if paths[0] != "ao" or int(paths[1]) != len(paths) - 2:
            raise ObservationError(MANAGER_UNKNOWN)
        profiles = set(paths[2:])
        active = prop(device[1], "Device", "ActiveConnection")[1]
        if active != "/":
            profiles.add(prop(active, "Connection.Active", "Connection")[1])
        for profile in profiles:
            filename = prop(profile, "Settings.Connection", "Filename")[1]
            flags = int(prop(profile, "Settings.Connection", "Flags")[1])
            # NM_GENERATED identifies an unmodified, in-memory NM default.
            # User-modified/saved defaults lose that flag. Other native
            # profiles and unsaved edits could compete with the overlay.
            if flags & 2:
                continue
            expected = f"/run/NetworkManager/system-connections/netplan-{dev}.nmconnection"
            if filename != expected or dev not in nm_rendered or flags & 1:
                raise ObservationError(OWNER_UNKNOWN)


def collect_fabric(port, runtime_only=False):
    if type(port) is not int or port not in (0, 1):
        raise ValueError("expected QSFP port 0 or 1")
    ports, default_route = network()
    config = {"routes": [], "networks": {}, "persistent": {}, "reason": None}
    result = {"interfaces": ports, "ordinary_ipv4_default": default_route, "fabric_config": config}
    selected = {row["name"] for row in ports or [] if row["qsfp_port"] == port}
    if not selected:
        config["reason"] = PORT_UNKNOWN
        return result
    try:
        if not all(IFNAME.fullmatch(dev) and not dev.startswith("-") for dev in selected):
            raise ObservationError(LINK_COMPLEX)
        add_roce(ports)
        config["networks"] = live_networks(ports, selected)
        config["routes"] = live_routes(selected)
        if runtime_only:
            config["reason"] = NETPLAN_UNKNOWN
            return result
        persistent, nm_rendered = netplan_settings(selected)
        check_networkd(selected)
        check_nm_profiles(selected, nm_rendered)
        config["persistent"] = persistent
    except ObservationError as exc:
        config["reason"] = str(exc)
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        config["reason"] = LIVE_UNKNOWN if not config["networks"] else OWNER_UNKNOWN
    return result


def main(port=None, runtime_only=False):
    if port is None:
        interfaces, ordinary_route = network()
        observation = {"interfaces": interfaces, "ordinary_ipv4_default": ordinary_route}
    else:
        observation = collect_fabric(port, runtime_only)
    gpu, gpu_digest = gpu_identity()
    nix = shutil.which("nix") or os.access("/nix/var/nix/profiles/default/bin/nix", os.X_OK)
    print(json.dumps({
        "boot_digest": private_digest("boot", read("/proc/sys/kernel/random/boot_id")),
        "gpu_digest": gpu_digest,
        "account": pwd.getpwuid(os.getuid()).pw_name,
        "hostname": socket.gethostname(),
        "architecture": platform.machine(),
        "model": read("/sys/class/dmi/id/product_name") or read("/proc/device-tree/model"),
        "dgx_release": dgx_release(),
        "kernel": platform.release(),
        "gpu": gpu,
        "nix": bool(nix),
        **observation,
    }))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fabric-port", type=int, choices=(0, 1))
    parser.add_argument("--runtime-only", action="store_true")
    args = parser.parse_args()
    if args.runtime_only and args.fabric_port is None:
        parser.error("--runtime-only requires --fabric-port")
    main(args.fabric_port, args.runtime_only)

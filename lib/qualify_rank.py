"""One short-lived CUDA rank. The workstation supplies a JSON request on stdin."""

import array
import base64
import ctypes as c
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid

if __package__:
    from .tailscale_cli import require_tailscale


ELEMENTS = 1 << 20
ITERATIONS = 8
PTR = c.c_void_p
INT = c.c_int
SIZE = c.c_size_t


class QualificationError(Exception):
    """A diagnostic that is safe to print on the workstation."""


class NativeError(QualificationError):
    def __init__(self, name, status):
        super().__init__(f"{name} returned status {status}")
        self.name = name


def native_diagnostic(error, debug):
    # Read only the tail of the unlinked per-process NCCL log. Return fixed text
    # for exact WARN signatures in the pinned release. Never forward a log line.
    if not error.name.startswith("nccl"):
        return error
    size = os.fstat(debug.fileno()).st_size
    warnings = os.pread(debug.fileno(), 262144, max(0, size - 262144)).decode(errors="replace")
    patterns = [
        (r"Call to ibv_modify_qp failed with 101 Network is unreachable\b",
         "RoCE queue pair could not reach the peer. Check the cable and selected GID pairing"),
        (r"Call to ibv_reg_(?:mr|mr_iova2|dmabuf_mr) failed with error Cannot allocate memory\b",
         "RDMA memory registration failed with ENOMEM. Check the rank memlock limit and DGX kernel"),
        (r"Call to ibv_reg_dmabuf_mr failed with error (?:Operation not supported|Invalid argument)\b",
         "RDMA DMA-BUF registration failed. Check the GPU driver and RDMA provider"),
        (r"NET/IB: Got completion from peer .*?status=(?:RETRY_EXC_ERR|transport retry counter exceeded)",
         "RoCE transfer retries were exhausted. Check the direct-link path on both nodes"),
    ]
    for line in reversed(warnings.splitlines()):
        body = line.partition(" NCCL WARN ")[2]
        for pattern, remedy in patterns:
            if re.match(pattern, body, re.IGNORECASE):
                return QualificationError(f"{error}. {remedy}")
    return error


class UniqueID(c.Structure):
    # ncclUniqueId from the public NCCL 2 C ABI (passed by value to InitRank).
    _fields_ = [("internal", c.c_char * 128)]


def library(label, names):
    for name in names:
        try:
            return c.CDLL(str(name))
        except OSError:
            continue
    raise QualificationError(f"{label} runtime unavailable")


def checked(lib, name, *signature):
    try:
        fn = getattr(lib, name)
    except AttributeError:
        raise QualificationError(f"{name} unavailable") from None
    fn.argtypes = list(signature)
    fn.restype = INT

    def check(result, _fn, _args):
        if result:
            raise NativeError(name, result)

    fn.errcheck = check
    return fn


def cuda_library(name):
    candidates = [f"lib{name}.so.13", f"lib{name}.so.12", f"lib{name}.so"]
    locations = ("/usr/local/cuda/lib64", "/usr/local/cuda/targets/sbsa-linux/lib",
                 "/usr/local/cuda/targets/aarch64-linux/lib")
    return library(name, candidates + [Path(d) / entry for d in locations for entry in candidates])


def gpu_identity():
    query = ["nvidia-smi", "--query-gpu=name,uuid", "--format=csv,noheader"]
    try:
        result = subprocess.run(query, capture_output=True, text=True, check=True, timeout=8)
        rows = result.stdout.strip().splitlines()
        if len(rows) != 1:
            raise ValueError
        name, value = (part.strip() for part in rows[0].split(","))
        if "GB10" not in name.split() or not value.startswith("GPU-"):
            raise ValueError
        gpu_uuid = uuid.UUID(value[4:])
    except (OSError, ValueError, subprocess.SubprocessError):
        raise QualificationError("could not identify one GB10 GPU") from None
    return hashlib.sha256(b"sparkwerx:gpu:" + gpu_uuid.bytes).hexdigest()


def current_addresses(dev):
    # ip -j -4 may return [] for an existing device that only has link-local IPv6.
    command = ["ip", "-j", "addr", "show", "dev", dev]
    info = subprocess.run(command, capture_output=True, check=True, timeout=5)
    records = json.loads(info.stdout)
    if len(records) != 1 or records[0]["ifname"] != dev or not isinstance(records[0]["addr_info"], list):
        raise QualificationError("could not identify the fabric netdev address state")
    return records[0]["addr_info"]


def current_ipv4(dev):
    return {f"{a['local']}/{a['prefixlen']}" for a in current_addresses(dev) if a["family"] == "inet"}


def checked_paths(paths):
    if len(paths) != 2:
        raise QualificationError("expected two direct-link interfaces")
    mappings = []
    for path in paths:
        dev, roce, bdf = path["name"], path["roce"], path["pci_bdf"]
        if not all(isinstance(name, str) and re.fullmatch(r"[\w.-]{1,63}", name, re.ASCII)
                   for name in (dev, roce)):
            raise QualificationError("invalid interface name")
        net = Path("/sys/class/net") / dev
        ib = Path("/sys/class/infiniband") / roce
        try:
            pci = (net / "device").resolve(strict=True)
            adapter = (ib / "device").resolve(strict=True)
            if (pci.name != bdf or (adapter != pci and pci not in adapter.parents) or (net / "carrier").read_text().strip() != "1"
                    or (ib / "ports/1/link_layer").read_text().strip() != "Ethernet"
                    or (ib / "ports/1/state").read_text().strip().split(":")[-1].strip() != "ACTIVE"):
                raise QualificationError("active Ethernet/RoCE mapping changed since inspection")
            if current_ipv4(dev) != set(path["ipv4"]):
                raise QualificationError("fabric IPv4 addresses changed since inspection")
        except (OSError, IndexError, KeyError, ValueError, subprocess.SubprocessError):
            raise QualificationError("could not recheck selected RoCE interfaces") from None
        mappings.append((dev, roce))
    if len({p[0] for p in mappings}) != 2 or len({p[1] for p in mappings}) != 2:
        raise QualificationError("direct-link mappings are not distinct")
    return mappings


def gid_snapshot(mappings, linklocal, selection=None):
    """Map each usable (RoCE version, NCCL index) to its two-rail evidence."""
    common = None
    records = {}
    for dev, roce in mappings:
        port = Path("/sys/class/infiniband") / roce / "ports/1"
        try:
            # A factory HCA can publish a v2 GID without a matching local
            # address. v2 uses IP, while v1 link-local GIDs operate at L2.
            assigned = set()
            if selection is None or selection[0] == 2:
                assigned = {ipaddress.ip_address(a["local"]) for a in current_addresses(dev)
                            if a["family"] in ("inet", "inet6") and not a.get("tentative") and not a.get("dadfailed")}
            choices = set()
            for entry in (port / "gids").iterdir():
                if selection is not None and selection[1] is not None and entry.name != str(selection[1]):
                    continue
                gid = ipaddress.IPv6Address(entry.read_text().strip())
                if linklocal:
                    if not gid.is_link_local or gid == ipaddress.IPv6Address("fe80::"):
                        continue
                elif gid.ipv4_mapped not in assigned:
                    continue
                typ = (port / "gid_attrs/types" / entry.name).read_text().strip()
                ndev = (port / "gid_attrs/ndevs" / entry.name).read_text().strip()
                index = int(entry.name)
                if ndev != dev or not 0 <= index <= 255:
                    continue
                if linklocal and typ == "IB/RoCE v1":
                    version = 1
                elif typ == "RoCE v2" and (not linklocal or gid in assigned):
                    version = 2
                else:
                    continue
                # NCCL selects a per-HCA index automatically on numbered v2.
                choice = (version, index if linklocal else None)
                records.setdefault(choice, []).append((dev, roce, version, index, gid.compressed))
                choices.add(choice)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            raise QualificationError("could not inspect the selected RoCE GID table") from None
        common = choices if common is None else common & choices
    if not common and selection is None:
        raise QualificationError("no common usable RoCE GID profile on the selected HCAs")
    fingerprints = {}
    for choice in common:
        canonical = json.dumps(sorted(records[choice]), separators=(",", ":")).encode("ascii")
        fingerprints[choice] = hashlib.sha256(b"sparkwerx:gid:v2:" + canonical).hexdigest()
    return fingerprints


def counters(mappings):
    values = {}
    for _, roce in mappings:
        path = Path("/sys/class/infiniband") / roce / "ports/1/counters"
        try:
            # The InfiniBand PMA data counters count four-byte units, also on RoCE.
            values[roce] = [4 * int((path / name).read_text()) for name in ("port_xmit_data", "port_rcv_data")]
        except (ValueError, OSError):
            raise QualificationError("RoCE transmit/receive counters unavailable") from None
    return values


def counter_deltas(before, after):
    delta = {name: [x - y for x, y in zip(after[name], values)] for name, values in before.items()}
    if any(n < 0 for values in delta.values() for n in values):
        raise QualificationError("RoCE counter reset during qualification")
    return delta


def counter_totals(deltas):
    """Sum per-HCA PMA samples. These counters can share a physical port."""
    return tuple(sum(values[i] for values in deltas.values()) for i in (0, 1))


def peer_channels(logs, rank):
    # Pinned NCCL net.cc sendSetup/recvSetup diagnostics identify both ranks,
    # direction and the enabled data channel. Device enumeration alone is insufficient.
    pattern = (r"\bChannel \d+/\d+\s*:\s*(\d+)\[\d+\] -> (\d+)\[\d+\] "
               r"\[(send|receive)\] via NET/IB/\d+\b")
    channels = {"send": 0, "receive": 0}
    for source, destination, direction in re.findall(pattern, logs):
        expected = (rank, 1 - rank) if direction == "send" else (1 - rank, rank)
        if (int(source), int(destination)) == expected:
            channels[direction] += 1
    return channels


def vector(rank):
    return array.array("f", (i % 251 + rank + 1 for i in range(ELEMENTS)))


def cuda_version(lib, symbol):
    value = INT()
    checked(lib, symbol, c.POINTER(INT))(c.byref(value))
    return value.value


def management_addresses(addresses):
    """Only directly routable same-family management endpoints can bootstrap a pair."""
    try:
        if (not isinstance(addresses, list) or len(addresses) != 2
                or any(not isinstance(address, str) for address in addresses)):
            raise ValueError
        pair = [ipaddress.ip_address(value) for value in addresses]
        if (pair[0] == pair[1] or pair[0].version != pair[1].version
                or any(a.is_unspecified or a.is_multicast or a.is_loopback
                       or a.is_link_local or getattr(a, "scope_id", None) for a in pair)):
            raise ValueError
    except (TypeError, ValueError):
        raise QualificationError("OpenSSH management endpoints need distinct routable addresses in one IP family") from None
    return [str(a) for a in pair]


def ssh_addresses():
    parts = os.environ.get("SSH_CONNECTION", "").split()
    if len(parts) != 4:
        raise QualificationError("OpenSSH did not provide its management endpoints")
    return management_addresses([parts[0], parts[2]])


def bootstrap_interface(addresses):
    if addresses is None:
        # The Tailscale workflow uses its kernel TUN address for NCCL sockets.
        # A custom TUN name is discoverable by the address of the active client.
        if Path("/sys/class/net/tailscale0").exists():
            return "tailscale0", "AF_INET"
        try:
            ip = subprocess.run([require_tailscale(), "ip", "-4"], capture_output=True, text=True, timeout=5, check=True)
            address = ipaddress.IPv4Address(ip.stdout.strip())
            info = subprocess.run(["ip", "-j", "addr", "show"], capture_output=True, timeout=5, check=True)
            devices = [row["ifname"] for row in json.loads(info.stdout)
                       if any(a["family"] == "inet" and ipaddress.IPv4Address(a["local"]) == address
                              for a in row["addr_info"])]
            if len(devices) == 1 and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", devices[0]):
                return devices[0], "AF_INET"
        except (OSError, TypeError, KeyError, ValueError, subprocess.SubprocessError):
            pass
        raise QualificationError("Could not identify a Tailscale network interface for management rendezvous")
    local, peer = management_addresses(addresses)
    family = ipaddress.ip_address(local).version
    try:
        route = subprocess.run(["ip", "-j", f"-{family}", "route", "get", peer],
                               capture_output=True, timeout=5, check=True)
        rows = json.loads(route.stdout)
        dev = rows[0]["dev"] if len(rows) == 1 else None
        if not isinstance(dev, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", dev) or dev == "lo":
            raise ValueError
        if not any(ipaddress.ip_address(a["local"]) == ipaddress.ip_address(local)
                   for a in current_addresses(dev) if a["family"] in ("inet", "inet6")):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        raise QualificationError("OpenSSH endpoints lack a direct management route. Check routing and SSH jump hosts") from None
    return dev, "AF_INET" if family == 4 else "AF_INET6"


def configure_transport(request, mappings, debug):
    os.environ.update(NCCL_NET="IB", NCCL_NET_PLUGIN="none", NCCL_IB_DISABLE="0", NCCL_IB_HCA="=" + ",".join(p[1] + ":1" for p in mappings),
                      NCCL_SOCKET_IFNAME="=" + mappings[0][0], NCCL_SOCKET_FAMILY="AF_INET",
                      NCCL_IB_ADDR_FAMILY="AF_INET", NCCL_DEBUG="INFO", NCCL_DEBUG_SUBSYS="INIT,NET",
                      NCCL_DEBUG_FILE=f"/proc/self/fd/{debug.fileno()}")
    linklocal = request.get("linklocal", False)
    profiles = gid_snapshot(mappings, linklocal)
    version_roce, gid_index = 2, None
    if linklocal:
        # Agree on the encapsulation with the other rank, retaining a local
        # GID index (numerical indices can differ between nodes).
        compatible = [choice for choice in profiles if choice[0] in request["roce_versions"]]
        if not compatible:
            raise QualificationError("no common usable RoCE version across the two nodes")
        # Layer-2 v1 does not need an IP address between NetworkManager retries.
        # Prefer it on a direct unnumbered pair, then the lowest common local index.
        version_roce, gid_index = min(compatible)
        interface, family = bootstrap_interface(request.get("management"))
        os.environ.update(NCCL_SOCKET_IFNAME="=" + interface, NCCL_SOCKET_FAMILY=family,
                          NCCL_IB_GID_INDEX=str(gid_index),
                          NCCL_IB_ADDR_FAMILY="AF_INET6", NCCL_OOB_NET_ENABLE="0")
    else:
        os.environ.pop("NCCL_IB_GID_INDEX", None)
    # This workload runs in factory SSH sessions with an 8 MiB memlock
    # limit. Keep NCCL transport buffers bounded for the life of this rank.
    os.environ.update(NCCL_MAX_NCHANNELS="2", NCCL_MIN_NCHANNELS="2",
                      NCCL_MAX_CTAS="2", NCCL_MIN_CTAS="2", NCCL_PROTO="Simple",
                      NCCL_BUFFSIZE="262144", NCCL_P2P_NET_CHUNKSIZE="32768",
                      NCCL_LL_BUFFSIZE="131072", NCCL_LL128_BUFFSIZE="524288")
    os.environ["NCCL_IB_ROCE_VERSION_NUM"] = str(version_roce)
    # A user-provided fixed rendezvous address would override our private unique ID.
    os.environ.pop("NCCL_COMM_ID", None)
    return version_roce, gid_index, profiles[version_roce, gid_index]


def all_reduce(cuda, source, output, request, mappings, debug):
    version_roce, gid_index, fingerprint = configure_transport(request, mappings, debug)
    installed = Path.home() / ".local/share/sparkwerx/current/lib/libnccl.so.2"
    if not installed.is_file():
        raise QualificationError("managed NCCL missing. Apply the pinned user environment first")
    nccl = library("managed NCCL", [installed])
    version = cuda_version(nccl, "ncclGetVersion")
    if version != request["nccl_version"]:
        raise QualificationError("managed NCCL version differs from the selected release")
    rank = request["rank"]
    if rank == 0:
        unique = UniqueID()
        checked(nccl, "ncclGetUniqueId", c.POINTER(UniqueID))(c.byref(unique))
        print(json.dumps({"id": base64.b64encode(bytes(unique)).decode("ascii"),
                          "roce_version": version_roce}), flush=True)
    else:
        unique = UniqueID.from_buffer_copy(base64.b64decode(request["id"], validate=True))
    comm = PTR()
    checked(nccl, "ncclCommInitRank", c.POINTER(PTR), INT, UniqueID, INT)(c.byref(comm), 2, unique, rank)
    reduce = checked(nccl, "ncclAllReduce", PTR, PTR, SIZE, INT, INT, PTR, PTR)
    synchronize = checked(cuda, "cudaDeviceSynchronize")
    # ncclFloat32 is 7, ncclSum is 0 in the NCCL 2 ABI.
    reduce(source, output, ELEMENTS, 7, 0, comm, None)
    synchronize()
    before = counters(mappings)
    # Both ranks must take their snapshots before either sends timed payload.
    reduce(source, output, 1, 7, 0, comm, None)
    synchronize()
    start = time.monotonic()
    for _ in range(ITERATIONS):
        reduce(source, output, ELEMENTS, 7, 0, comm, None)
    synchronize()
    seconds = time.monotonic() - start
    checked(nccl, "ncclCommDestroy", PTR)(comm)
    # A dense, two-rank all-reduce exchanges at least one vector in each direction
    # per rank per iteration. The PMA sum is corroborating traffic, not bandwidth.
    payload = ITERATIONS * ELEMENTS * c.sizeof(c.c_float)
    for _ in range(12):
        deltas = counter_deltas(before, counters(mappings))
        tx, rx = counter_totals(deltas)
        if min(tx, rx) >= payload:
            break
        time.sleep(0.3)
    else:
        raise QualificationError(f"RoCE counter sum below payload: TX {tx} RX {rx} expected {payload} bytes each. "
                                 "Inspect PMA counters on the selected HCAs")
    debug.seek(0)
    logs = debug.read().decode(errors="replace")
    channels = peer_channels(logs, rank)
    if not all(channels.values()):
        raise QualificationError("NCCL did not report both send and receive peer channels via NET/IB")
    selection = (version_roce, gid_index)
    if gid_snapshot(mappings, request["linklocal"], selection).get(selection) != fingerprint:
        raise QualificationError("the selected RoCE GIDs changed during qualification")
    return {"nccl_version": version, "transport": "NET/IB", "roce_version": version_roce, "gid_index": gid_index,
            "gid_fingerprint": fingerprint, "roce_tx_rx_bytes": deltas,
            "channels": channels, "iterations": ITERATIONS, "seconds": seconds}


def run(request):
    rank = request.get("rank", 0)
    paths = request.get("paths")
    if request.get("probe_ssh"):
        return {"management": ssh_addresses()}
    if request.get("probe_roce"):
        profiles = gid_snapshot(checked_paths(paths), request["linklocal"], request.get("selection"))
        if "selection" in request:
            return {"gid_fingerprint": profiles.get(tuple(request["selection"]))}
        return {"roce_versions": sorted({version for version, _ in profiles})}
    gpu = gpu_identity()
    mappings = checked_paths(paths) if paths is not None else []
    cuda = cuda_library("cudart")
    checked(cuda, "cudaSetDevice", INT)(0)
    allocate = checked(cuda, "cudaMalloc", c.POINTER(PTR), SIZE)
    copy = checked(cuda, "cudaMemcpy", PTR, PTR, SIZE, INT)
    source, out = PTR(), PTR()
    values = vector(rank)
    nbytes = len(values) * values.itemsize
    host = (c.c_float * ELEMENTS).from_buffer(values)
    allocate(c.byref(source), nbytes)
    copy(source, host, nbytes, 1)  # host-to-device
    result = {"rank": rank, "gpu": gpu, "bytes": nbytes, "cuda_runtime": cuda_version(cuda, "cudaRuntimeGetVersion"),
              "cuda_driver": cuda_version(cuda, "cudaDriverGetVersion")}
    if paths is None:
        blas = cuda_library("cublas")
        handle = PTR()
        checked(blas, "cublasCreate_v2", c.POINTER(PTR))(c.byref(handle))
        alpha = c.c_float(2)
        checked(blas, "cublasSscal_v2", PTR, INT, c.POINTER(c.c_float), PTR, INT)(
            handle, ELEMENTS, c.byref(alpha), source, 1)
        checked(cuda, "cudaDeviceSynchronize")()
        checked(blas, "cublasDestroy_v2", PTR)(handle)
        output = source
        offset = 2
    else:
        allocate(c.byref(out), nbytes)
        checked(cuda, "cudaMemset", PTR, INT, SIZE)(out, 255, nbytes)
        with tempfile.TemporaryFile() as debug:
            try:
                result.update(all_reduce(cuda, source, out, request, mappings, debug))
            except NativeError as exc:
                raise native_diagnostic(exc, debug) from None
        output = out
        offset = 3
    copy(host, output, nbytes, 2)  # device-to-host
    if any(v != 2 * (i % 251) + offset for i, v in enumerate(values)):
        raise QualificationError("GPU result did not match the expected vector")
    free = checked(cuda, "cudaFree", PTR)
    free(source)
    if out.value:
        free(out)
    result["verified_elements"] = ELEMENTS
    return result


def serve(request):
    # Native initialization may block inside a driver. End even if the workstation disconnects.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(150)
    try:
        print(json.dumps({"result": run(request)}), flush=True)
    except QualificationError as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
        sys.exit(1)
    except (OSError, KeyError, TypeError, ValueError):
        print(json.dumps({"error": "worker received invalid input or unavailable local state"}), flush=True)
        sys.exit(1)

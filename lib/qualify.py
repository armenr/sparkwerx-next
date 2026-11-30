"""Orchestrate one local GPU check or two independent ranks on the selected endpoints."""

import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import math
from pathlib import Path
import re
import select
import subprocess
import sys
import time

from .qualify_rank import ELEMENTS, ITERATIONS, QualificationError, counter_totals, management_addresses
from .standalone_node import NCCL_VERSION_CODE
from .transport import LOCAL, OpenSSHPeer, python_command


class CheckFailed(Exception):
    pass


def rank_source():
    # The remote uses a standalone stdin program, independent of a checkout.
    directory = Path(__file__).parent
    return (directory / "tailscale_cli.py").read_text() + "\n" + (directory / "qualify_rank.py").read_text()


def worker_input(source, request):
    # Send the program before EOF so rendezvous data stays off the command line.
    return (source + "\nserve(json.loads(" + repr(json.dumps(request)) + "))\n").encode()


def start_rank(peer, source, request, processes):
    proc = subprocess.Popen(python_command(peer, "-u", "-"), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    processes.append(proc)
    try:
        proc.stdin.write(worker_input(source, request))
    finally:
        proc.stdin.close()
    return proc


def receive(stream, rank):
    line = stream.readline(8193)
    if not line or len(line) > 8192:
        raise CheckFailed(f"GPU rank {rank} exited without a qualification report")
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError
    if "error" in message:
        # Native WARN messages are reduced by the worker to fixed diagnostics.
        error = message["error"]
        if not isinstance(error, str) or not re.fullmatch(r"[a-zA-Z0-9 /:.-]{1,150}", error):
            error = "remote qualification error"
        raise CheckFailed(f"GPU rank {rank}: {error}")
    return message


def result_fields(message, rank, paths):
    result = message.get("result")
    if (not isinstance(result, dict) or result.get("rank") != rank
            or result.get("verified_elements") != ELEMENTS or result.get("bytes") != ELEMENTS * 4
            or not re.fullmatch(r"[0-9a-f]{64}", str(result.get("gpu", "")))
            or not all(type(result.get(k)) is int and result[k] > 0 for k in ("cuda_runtime", "cuda_driver"))):
        raise CheckFailed("rank did not return a complete local GPU result")
    if paths is None:
        return result
    if (result.get("iterations") != ITERATIONS or result.get("transport") != "NET/IB"
            or result.get("nccl_version") != NCCL_VERSION_CODE
            or type(result.get("seconds")) not in (float, int)
            or not math.isfinite(result["seconds"]) or result["seconds"] <= 0):
        raise CheckFailed("rank did not verify the distributed operation and transport")
    if not valid_fingerprint(result.get("gid_fingerprint")):
        raise CheckFailed("rank did not report the GID fingerprint of its eligible transport paths")
    version = result.get("roce_version")
    index = result.get("gid_index")
    if type(version) is not int or version not in (1, 2) or "gid_index" not in result:
        raise CheckFailed("rank did not report a valid RoCE version and index selection")
    if all(not row["ipv4"] for row in paths):
        if type(index) is not int or not 0 <= index <= 255:
            raise CheckFailed("rank did not report the explicit local GID index")
    elif version != 2 or index is not None:
        raise CheckFailed("rank did not use the numbered RoCE v2 profile")
    channels = result.get("channels")
    if not isinstance(channels, dict) or any(type(channels.get(k)) is not int or channels[k] < 1
                                             for k in ("send", "receive")):
        raise CheckFailed("rank did not report both inter-rank data channel directions")
    traffic = result.get("roce_tx_rx_bytes")
    if not isinstance(traffic, dict) or set(traffic) != {p["roce"] for p in paths}:
        raise CheckFailed("rank did not report the selected RoCE interfaces")
    for delta in traffic.values():
        if not isinstance(delta, list) or len(delta) != 2 or any(type(v) is not int or v < 0 for v in delta):
            raise CheckFailed("invalid RoCE counter observation")
    if min(counter_totals(traffic)) < ITERATIONS * ELEMENTS * 4:
        raise CheckFailed("rank RoCE counter sums are too small for the all-reduce payload")
    return result


def unnumbered_pair(endpoints):
    if len(endpoints or []) != 2 or any(len(rows) != 2 for rows in endpoints):
        raise CheckFailed("two inspected interfaces per rank are required")
    addresses = [row.get("ipv4") for rows in endpoints for row in rows]
    if not all(isinstance(group, list) for group in addresses) or len({bool(group) for group in addresses}) != 1:
        raise CheckFailed("inconsistent IPv4 evidence across the two fabric paths")
    return not addresses[0]


def inspect_rank(peer, source, rank, request):
    proc = subprocess.run(python_command(peer, "-u", "-"), input=worker_input(source, request),
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=35)
    report = receive(BytesIO(proc.stdout), rank).get("result")
    if proc.returncode or not isinstance(report, dict):
        raise CheckFailed("rank did not return the requested network observation")
    return report


def management_pair(peers, source):
    # Tailscale uses a known overlay on each rank. For a direct OpenSSH login
    # the SSH server observes both ends of that actual connection, including
    # aliases in the SSH config. An inherited operator login on LOCAL is unrelated.
    explicit = [rank for rank, peer in enumerate(peers) if isinstance(peer, OpenSSHPeer)]
    if not explicit:
        return [None, None]
    if len(explicit) != 1 or peers[1 - explicit[0]] != LOCAL:
        raise CheckFailed("OpenSSH qualification requires one local Spark and one direct SSH peer")
    remote = explicit[0]
    report = inspect_rank(peers[remote], source, remote, {"rank": remote, "probe_ssh": True})
    try:
        addresses = management_addresses(report.get("management"))
    except QualificationError as exc:
        raise CheckFailed(str(exc)) from None
    management = [None, None]
    management[1 - remote] = addresses
    management[remote] = addresses[::-1]
    return management


def survey_peer(peer, source, rank, paths, linklocal, selection=None):
    request = {"rank": rank, "probe_roce": True, "paths": paths, "linklocal": linklocal,
               "nccl_version": NCCL_VERSION_CODE}
    if selection is not None:
        request["selection"] = selection
    survey = inspect_rank(peer, source, rank, request)
    if selection is not None:
        # A readable table may no longer contain the recorded selection.
        digest = survey["gid_fingerprint"]
        if digest is not None and not valid_fingerprint(digest):
            raise CheckFailed("rank did not report a usable RoCE GID fingerprint")
        return survey
    versions = survey.get("roce_versions")
    if (not isinstance(versions, list) or not versions or len(versions) > 2
            or any(type(v) is not int or v not in (1, 2) for v in versions)):
        raise CheckFailed("rank did not report a usable RoCE GID survey")
    return survey


def valid_fingerprint(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def survey_gid_fingerprints(peers, endpoints, selections):
    """Recheck each rank's actual NCCL selection without initializing CUDA or NCCL."""
    try:
        if len(peers) != 2 or len(selections) != 2:
            return None
        source = rank_source()
        linklocal = unnumbered_pair(endpoints)
        with ThreadPoolExecutor(max_workers=2) as executor:
            probes = [executor.submit(survey_peer, peer, source, rank, endpoints[rank], linklocal, selections[rank])
                      for rank, peer in enumerate(peers)]
            return [probe.result()["gid_fingerprint"] for probe in probes]
    except (CheckFailed, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def run(peers, endpoints):
    source = rank_source()
    pair = len(peers) == 2
    paths = endpoints if pair else [None]
    linklocal = pair and unnumbered_pair(endpoints)
    processes = []
    results = [None] * len(peers)
    deadline = time.monotonic() + 180
    versions = [2]
    management = management_pair(peers, source) if linklocal else [None, None]
    waiting_for_token = pair
    try:
        if linklocal:
            # Survey the sibling before rank 0 enters collective initialization.
            # The sibling checks its selected GID again when it starts its rank.
            versions = survey_peer(peers[1], source, 1, paths[1], linklocal)["roce_versions"]
        zero = start_rank(peers[0], source, {"rank": 0, "paths": paths[0], "linklocal": linklocal,
                                            "nccl_version": NCCL_VERSION_CODE, "roce_versions": versions,
                                            "management": management[0]}, processes)
        pending = {zero.stdout: 0}
        while pending:
            ready, _, _ = select.select(list(pending), [], [], max(0, deadline - time.monotonic()))
            if not ready:
                raise CheckFailed("timed out waiting for GPU qualification")
            for stream in ready:
                rank = pending[stream]
                msg = receive(stream, rank)
                if rank == 0 and waiting_for_token:
                    token = msg.get("id")
                    selected = msg.get("roce_version")
                    if type(selected) is not int or selected not in versions:
                        raise CheckFailed("first rank did not select a compatible RoCE version")
                    if not isinstance(token, str) or len(base64.b64decode(token, validate=True)) != 128:
                        raise CheckFailed("first rank did not return a valid NCCL rendezvous")
                    proc = start_rank(peers[1], source, {"rank": 1, "paths": paths[1], "id": token,
                                                         "linklocal": linklocal, "nccl_version": NCCL_VERSION_CODE,
                                                         "roce_versions": [selected], "management": management[1]}, processes)
                    waiting_for_token = False
                    pending[proc.stdout] = 1
                else:
                    results[rank] = result_fields(msg, rank, paths[rank])
                    del pending[stream]
        for proc in processes:
            if proc.wait(timeout=max(0, deadline - time.monotonic())):
                raise CheckFailed("remote worker exited unsuccessfully")
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
    if pair and (results[0]["gpu"] == results[1]["gpu"] or
                 results[0]["nccl_version"] != results[1]["nccl_version"]):
        raise CheckFailed("two distinct GPUs using the same NCCL release are required")
    if pair and any(result["roce_version"] != selected for result in results):
        raise CheckFailed("ranks did not confirm the negotiated RoCE version")
    return results


def qualify(peers, endpoints=None, on_success=None):
    try:
        results = run(peers, endpoints)
    except (CheckFailed, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        reason = str(exc) if isinstance(exc, CheckFailed) else "unable to run or read the remote qualification worker"
        print("Qualification incomplete:", reason, file=sys.stderr)
        return 1
    if on_success is not None:
        try:
            on_success(results)
        except (OSError, ValueError):
            print("Qualification incomplete: could not reconcile the verified evidence", file=sys.stderr)
            return 1
    for peer, result in zip(peers, results):
        print(f"{peer}: {result['verified_elements']} verified floats, CUDA runtime {result['cuda_runtime']}, "
              f"driver API {result['cuda_driver']}")
        if endpoints is not None:
            index = result["gid_index"]
            selection = f"local GID index {index}" if index is not None else "automatic GID selection"
            print(f"  RoCE v{result['roce_version']}, {selection}")
            for device, (tx, rx) in result["roce_tx_rx_bytes"].items():
                print(f"  {device}: TX +{tx} bytes, RX +{rx} bytes")
            tx, rx = counter_totals(result["roce_tx_rx_bytes"])
            payload = ITERATIONS * result["bytes"]
            print(f"  PMA counter sum: TX +{tx}, RX +{rx} bytes for {payload} timed payload bytes per rank")
            print(f"  Peer NET/IB channel records: {result['channels']['send']} send, "
                  f"{result['channels']['receive']} receive")
            print(f"  NCCL {result['nccl_version']}, {result['transport']}, {ITERATIONS} timed all-reduces "
                  f"of {result['bytes']} bytes in {result['seconds']:.6f} s")
    print("Qualification: two-GPU all-reduce verified" if endpoints is not None else
          "Qualification: standalone cuBLAS vector scaling verified")
    return 0

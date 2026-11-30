"""Remember verified existing-fabric adoption on the operator's workstation."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from .transport import LOCAL


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _pair_receipt_path(nodes, port, namespace):
    directory = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    pair = sorted(node["gpu_digest"] for node in nodes)
    return directory / "sparkwerx" / namespace / (_digest([pair, port]) + ".json")


def member_evidence_path(nodes, port):
    # Existing roles pin the digest of the receipt at this original location.
    return _pair_receipt_path(nodes, port, "fabric")


def evidence_path(nodes, port):
    """The controller's most recent qualification of this pair and socket."""
    return _pair_receipt_path(nodes, port, "operator-fabric")


def fingerprint(nodes, endpoints, port):
    directory = Path(__file__).resolve().parent
    # Include the client locator shipped as part of the standalone GPU worker.
    sources = [*directory.glob("qualify*.py"), directory / "tailscale_cli.py"]
    implementation = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}
    observations = []
    for node, paths in zip(nodes, endpoints):
        observations.append({
            "gpu": node["gpu_digest"], "boot": node["boot_digest"],
            "kernel": node["kernel"], "dgx": node["dgx_release"],
            "environment": node.get("release_fingerprint"),
            "paths": [[row.get(k) for k in ("pci_bdf", "name", "roce", "mtu", "ipv4", "speed_mbps")]
                      for row in paths],
        })
    observations.sort(key=lambda observation: observation["gpu"])
    return _digest([implementation, port, observations])


def read_operator_evidence(nodes, port):
    """Read historical shared receipts only until this operator records its own run."""
    path = evidence_path(nodes, port)
    try:
        path.lstat()
    except FileNotFoundError:
        path = member_evidence_path(nodes, port)
    return json.loads(path.read_bytes())


def plan_evidence_issue(nodes, endpoints, port, member_receipt=None):
    """Return the reason a plan cannot use the relevant operator or member receipt."""
    if member_receipt is not None:
        if not member_receipt:
            return "The members have no matching, readable qualification receipt."
        return evidence_issue(member_receipt, nodes, endpoints, port)
    try:
        record = read_operator_evidence(nodes, port)
    except FileNotFoundError:
        return "No readable operator qualification receipt is available for this pair and port."
    except (OSError, ValueError):
        return "The operator qualification receipt could not be read."
    return evidence_issue(record, nodes, endpoints, port)


def prior_evidence(nodes, endpoints, port):
    return plan_evidence_issue(nodes, endpoints, port) is None


def current_evidence(record, nodes, endpoints, port):
    return evidence_issue(record, nodes, endpoints, port) is None


def evidence_issue(record, nodes, endpoints, port):
    """Compare a specific GPU run to the two live nodes without modifying its receipt."""
    if not isinstance(record, dict) or not isinstance(record.get("fingerprint"), str):
        return "The saved qualification receipt lacks a setup fingerprint."
    if record["fingerprint"] != fingerprint(nodes, endpoints, port):
        return "The saved setup fingerprint differs from the inspected system, runtime, fabric or qualification code."
    ranks = record.get("ranks")
    if not valid_gid_evidence(ranks, endpoints):
        return "The saved receipt lacks compatible RoCE transport evidence."
    recorded = {rank["gpu"]: rank for rank in ranks}
    if set(recorded) != {node["gpu_digest"] for node in nodes}:
        return "The saved RoCE evidence is for a different pair of GPUs."

    # GID assignments can change without a reboot or a change of IPv4 configuration.
    # Match by physical GPU so the operator can reverse the two SSH destinations.
    from .qualify import survey_gid_fingerprints
    peers = [node["peer"] for node in nodes]
    ordered_ranks = [recorded[node["gpu_digest"]] for node in nodes]
    selections = [(rank["roce_version"], rank["gid_index"]) for rank in ordered_ranks]
    observed = survey_gid_fingerprints(peers, endpoints, selections)
    if observed is None or len(observed) != len(nodes):
        return "The live RoCE GID tables could not be verified. Repeat the read-only plan to check again."
    changed = [i for i, (rank, digest) in enumerate(zip(ordered_ranks, observed), 1)
               if rank["gid_fingerprint"] != digest]
    if changed:
        if len(changed) == 2:
            where = "both destinations"
        elif LOCAL in peers:
            where = "the local Spark" if peers[changed[0] - 1] == LOCAL else "the remote Spark"
        else:
            where = f"destination {changed[0]}"
        return f"The eligible RoCE GIDs differ from the saved receipt on {where}. Repeat the plan to check again."
    return None


def valid_gid_evidence(ranks, endpoints):
    if not isinstance(ranks, list) or len(ranks) != 2 or not all(isinstance(r, dict) for r in ranks):
        return False
    for rank in ranks:
        if not all(isinstance(rank.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", rank[key])
                   for key in ("gpu", "gid_fingerprint")):
            return False
    if ranks[0]["gpu"] == ranks[1]["gpu"]:
        return False
    unnumbered = all(path.get("ipv4") == [] for paths in endpoints for path in paths)
    versions = [r.get("roce_version") for r in ranks]
    if any(type(v) is not int or v not in (1, 2) for v in versions) or versions[0] != versions[1]:
        return False
    if unnumbered:
        return all(type(r.get("gid_index")) is int and 0 <= r["gid_index"] <= 255 for r in ranks)
    # Numbered IPv4 uses RoCEv2 with NCCL's automatic GID index selection.
    return (versions[0] == 2 and all("gid_index" in r and r["gid_index"] is None for r in ranks)
            and all(path.get("ipv4") for paths in endpoints for path in paths))


def record_qualification(nodes, endpoints, port, results):
    if len(results) != len(nodes) or any(r["gpu"] != n["gpu_digest"] for r, n in zip(results, nodes)):
        raise ValueError("GPU identity changed between fabric inspection and qualification")
    if not valid_gid_evidence(results, endpoints):
        raise ValueError("incomplete or inconsistent RoCE protocol evidence")
    record = {
        "profile": "existing-fabric", "qualified_at": datetime.now(timezone.utc).isoformat(),
        "fingerprint": fingerprint(nodes, endpoints, port),
        "ranks": [{k: r[k] for k in ("rank", "gpu", "gid_fingerprint", "verified_elements", "bytes",
                                     "iterations", "transport", "roce_tx_rx_bytes", "nccl_version",
                                     "seconds", "roce_version", "gid_index")} for r in results],
    }
    dest = evidence_path(nodes, port)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    filename = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=dest.parent, delete=False) as writer:
            filename = writer.name
            json.dump(record, writer)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(filename, dest)
        filename = None
    finally:
        if filename:
            os.unlink(filename)
    return record

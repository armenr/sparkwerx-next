"""Persist this account's Spark role and the exact receipt accepted by its pair."""

from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import uuid

from lib.fabric_profile import member_evidence_path
from lib.inspect_spark import gpu_identity


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _digest_ok(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def receipt_digest(receipt):
    data = json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def _cluster_id(value):
    try:
        identifier = uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise ValueError("A cluster UUID is required.") from None
    _require(identifier.int != 0, "A nonzero cluster UUID is required.")
    return str(identifier)


def _login_ok(peer):
    if not isinstance(peer, str):
        return False
    account, sep, host = peer.partition("@")
    if not sep or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", account) or not 1 <= len(host) <= 253:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                   for part in host.split("."))


def _validate(state):
    keys = {"gpu", "role", "cluster", "name", "peer", "port", "ready", "partner", "proof", "expected_first"}
    keys.update(("boot", "environment", "ready_scope"))
    _require(isinstance(state, dict) and state.keys() == keys, "Unrecognized setup state.")
    gpu, role = state["gpu"], state["role"]
    _require(_digest_ok(gpu) and type(state["ready"]) is bool, "Invalid local GPU identity or readiness.")
    _require(state["ready_scope"] in (("cluster-only", "full") if state["ready"] else (None,)),
             "Invalid local setup verification scope.")
    _require(role in ("first", "join", "standalone"), "Unknown setup role.")
    _require(all(value is None or (state["ready"] and _digest_ok(value))
                 for value in (state["boot"], state["environment"])), "Invalid local verification fingerprint.")
    if role == "standalone":
        _require(all(state[key] is None for key in keys - {"gpu", "role", "ready", "boot", "environment", "ready_scope"}),
                 "Standalone state cannot contain a cluster binding.")
        return
    _require(_cluster_id(state["cluster"]) == state["cluster"], "Invalid cluster UUID.")
    _require(type(state["port"]) is int and state["port"] in (0, 1), "Select port 0 or 1.")
    label = state["name"]
    _require(label is None or (isinstance(label, str) and 1 <= len(label) <= 64
                               and label == label.strip() and label.isprintable()), "Invalid cluster name.")
    if role == "first":
        _require(state["peer"] is None and state["expected_first"] is None, "Invalid first-node identity.")
    else:
        _require(_login_ok(state["peer"]), "The join role requires the first node's account and DNS name.")
    partner, first, proof = state["partner"], state["expected_first"], state["proof"]
    _require(first is None or (_digest_ok(first) and first != gpu), "Invalid expected first-node identity.")
    _require(partner is None or (_digest_ok(partner) and partner != gpu and first in (None, partner)), "Invalid partner identity.")
    _require(proof is None or (_digest_ok(proof) and partner), "Invalid pair proof.")


def _directory():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "sparkwerx"


def _fsync_dir(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir(directory):
    if not directory.exists():
        _mkdir(directory.parent)
        directory.mkdir(mode=0o700, exist_ok=True)
        _fsync_dir(directory.parent)


@contextmanager
def _locked(create=False, shared=False):
    directory = _directory()
    if create:
        _mkdir(directory)
    else:
        _require(directory.is_dir(), "Local role is missing or unready.")
    # Atomic replace changes the state file inode. Lock the stable directory.
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _store(path, value):
    _mkdir(path.parent)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".sparkwerx-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        _fsync_dir(path.parent)
    finally:
        Path(temp).unlink(missing_ok=True)


def _load(path):
    try:
        value = json.loads(path.read_bytes())
        _require(isinstance(value, dict), "Unreadable SparkWerx state or qualification receipt.")
        return value
    except FileNotFoundError:
        return None
    except (ValueError, UnicodeError):
        raise ValueError("Unreadable SparkWerx state or qualification receipt.") from None


def _read_record():
    record = _load(_directory() / "setup.json")
    if record is None:
        return None, None
    _require(isinstance(record, dict), "Unrecognized setup state.")
    pending = record.pop("_accepting", None)
    record.setdefault("boot", None)
    record.setdefault("environment", None)
    # Before scope was recorded, only the full factory wizard could mark ready.
    record.setdefault("ready_scope", "full" if record.get("ready") else None)
    _validate(record)
    if pending is not None:
        _require(isinstance(pending, dict) and (pending.keys() - {"first_login"}) in
                 ({"proof", "receipt"}, {"proof", "receipt", "boot", "environment"}),
                 "Invalid pending pair binding.")
        _check_baseline(pending.get("boot"), pending.get("environment"))
        _require(record["partner"] and record["proof"] is None, "Invalid pending pair binding.")
        _check_receipt(record["gpu"], record["partner"], pending["proof"], pending["receipt"])
        _check_first_login(record, record["partner"], pending.get("first_login"))
    return record, pending


def read():
    """A single atomic snapshot, including any reserved partner. Never creates state."""
    return _read_record()[0]


def sudo_preference():
    """Local account choice. Earlier releases and remote members still read the same setup.json."""
    record = _load(_directory() / "sudo-preference.json")
    if record is None:
        return None
    _require(record.keys() == {"passwordless_sudo"} and type(record["passwordless_sudo"]) is bool,
             "Unreadable passwordless sudo preference. Check sudo-preference.json before rerunning setup.")
    return record["passwordless_sudo"]


def save_sudo_preference(enabled):
    _require(type(enabled) is bool, "Expected a boolean passwordless sudo choice.")
    _store(_directory() / "sudo-preference.json", {"passwordless_sudo": enabled})


def _check_receipt(gpu, partner, proof, receipt):
    _require(_digest_ok(gpu) and _digest_ok(partner) and gpu != partner, "Two distinct GPU identities are required.")
    _require(isinstance(receipt, dict) and _digest_ok(proof) and receipt_digest(receipt) == proof,
             "The supplied receipt does not match the pair proof.")
    ranks = receipt.get("ranks")
    _require(isinstance(ranks, list) and len(ranks) == 2 and all(isinstance(r, dict) and _digest_ok(r.get("gpu"))
                                                                  for r in ranks)
             and {r["gpu"] for r in ranks} == {gpu, partner}, "The receipt names different GPU identities.")


def _check_baseline(boot, environment):
    _require((boot is None and environment is None) or (_digest_ok(boot) and _digest_ok(environment)),
             "Pair acceptance needs both the verified boot and runtime fingerprints.")


def _check_first_login(state, partner, first_login):
    if first_login is None:
        return
    _require(state["role"] == "join" and _login_ok(first_login), "Invalid first-node login for this role.")
    if first_login != state["peer"]:
        _require(partner in (state["partner"], state["expected_first"]),
                 "A changed first-node login requires a previously pinned physical partner.")


def _project(state, proof, receipt, boot=None, environment=None, first_login=None):
    path = member_evidence_path([{"gpu_digest": gpu} for gpu in (state["gpu"], state["partner"])], state["port"])
    try:
        previous = _load(path)
        matches_proof = previous is not None and receipt_digest(previous) == proof
    except ValueError:
        # A fresh, validated pair acceptance can replace unreadable historical bytes.
        matches_proof = False
    if not matches_proof:
        _store(path, receipt)
    updated = dict(state, proof=proof)
    if first_login is not None:
        updated["peer"] = first_login
    if boot is not None:
        if (boot, environment) != (state["boot"], state["environment"]):
            # Pair verification on a new boot/runtime establishes cluster evidence.
            updated["ready_scope"] = "cluster-only"
        updated.update(boot=boot, environment=environment)
    if state != updated:
        _store(_directory() / "setup.json", updated)
        state.update(updated)


def accept_pair(gpu, cluster, partner, port, proof, receipt, *, role=None, boot=None, environment=None,
                first_login=None, **options):
    """Reserve a specific partner before publishing its receipt. Retry safely after either write."""
    _check_receipt(gpu, partner, proof, receipt)
    _check_baseline(boot, environment)
    _require(type(port) is int and port in (0, 1), "Select port 0 or 1.")
    _require(not (options.keys() - {"expected_proof"}), "Unknown pair acceptance option.")
    cluster = _cluster_id(cluster)
    with _locked():
        state, pending = _read_record()
        _require(state is not None and state["ready"] and state["gpu"] == gpu, "Local role is missing or unready.")
        _require(state["role"] in ("first", "join") and role in (None, state["role"])
                 and state["cluster"] == cluster and state["port"] == port, "Cluster role, UUID or socket changed.")
        _require(state["partner"] in (None, partner) and state["expected_first"] in (None, partner),
                 "A different physical partner is bound to this role.")
        _check_first_login(state, partner, first_login)
        if pending:
            _project(state, **pending)
        if state["proof"] != proof or (first_login is not None and first_login != state["peer"]):
            if "expected_proof" in options:
                _require(options["expected_proof"] == state["proof"] or
                         (pending and options["expected_proof"] is None), "The pair proof changed. Reinspect both nodes.")
            state.update(partner=partner, proof=None)
            reservation = {"proof": proof, "receipt": receipt}
            if boot is not None:
                reservation.update(boot=boot, environment=environment)
            if first_login is not None:
                reservation["first_login"] = first_login
            _store(_directory() / "setup.json", dict(state, _accepting=reservation))
        _project(state, proof, receipt, boot, environment, first_login)
        return state


def _accepted_receipt(gpu, cluster, partner, port):
    _require(_digest_ok(partner) and type(port) is int and port in (0, 1), "Invalid pair receipt request.")
    cluster = _cluster_id(cluster)
    if not _directory().is_dir():
        return None
    with _locked(shared=True):
        state = read()
        if (not state or not state["proof"] or state["gpu"] != gpu or state["partner"] != partner
                or state["cluster"] != cluster or state["port"] != port):
            return None
        path = member_evidence_path([{"gpu_digest": gpu}, {"gpu_digest": partner}], port)
        try:
            receipt = _load(path)
            _check_receipt(gpu, partner, state["proof"], receipt)
        except (OSError, ValueError):
            return None
        return receipt


def _dispatch(operation, fields):
    actual = gpu_identity()[1]
    _require(_digest_ok(actual) and fields.get("gpu", actual) == actual, "Endpoint GPU identity changed or is unavailable.")
    if operation == "read":
        _require(not (fields.keys() - {"gpu"}), "Unknown setup read option.")
        state = read()
        _require(state is None or state["gpu"] == actual, "Stored role belongs to a different GPU.")
        return state
    if operation == "receipt":
        _require(fields.keys() == {"gpu", "cluster", "partner", "port"}, "Invalid pair receipt request.")
        return _accepted_receipt(**fields)
    _require(operation == "accept" and fields.get("role") in ("first", "join"), "Unsupported setup state operation.")
    return accept_pair(**fields)


def _worker(operation, fields):
    # Stream only the read/accept operations. Role enrollment and ready transitions
    # are local wizard actions. Reuse the exact GPU digest and receipt path algorithms.
    import inspect
    from lib import fabric_profile, inspect_spark
    functions = (inspect_spark.private_digest, inspect_spark.gpu_identity, fabric_profile._digest,
                 fabric_profile._pair_receipt_path, fabric_profile.member_evidence_path,
                 _require, _digest_ok, receipt_digest, _cluster_id,
                 _login_ok, _validate, _directory, _fsync_dir, _mkdir, _locked, _store, _load,
                 _read_record, read, _check_receipt, _check_baseline, _check_first_login, _project, accept_pair,
                 _accepted_receipt, _dispatch)
    return ("# SparkWerx setup state " + operation + "\n"
            "from contextlib import contextmanager\nfrom pathlib import Path\n"
            "import fcntl, hashlib, ipaddress, json, os, re, subprocess, tempfile, uuid\n" +
            "\n".join(inspect.getsource(func) for func in functions) +
            "\ntry:\n" +
            f"    state = _dispatch({operation!r}, json.loads({json.dumps(fields, allow_nan=False)!r}))\n"
            f"    print(json.dumps({{{'receipt' if operation == 'receipt' else 'state'!r}: state}}))\n"
            "except ValueError as error:\n"
            "    print(json.dumps({'error': str(error)}))\n"
            "except (OSError, TypeError, KeyError):\n"
            "    print(json.dumps({'error': 'Unable to process the endpoint role or receipt.'}))\n").encode()


def request(endpoint, operation, **fields):
    from lib.transport import python_command
    _require(operation in ("read", "receipt", "accept"), "Unsupported setup state operation.")
    try:
        response = subprocess.run(python_command(endpoint, "-"), input=_worker(operation, fields),
                                  capture_output=True, timeout=30, check=True)
        reply = json.loads(response.stdout)
    except (OSError, subprocess.SubprocessError, UnicodeError, json.JSONDecodeError):
        raise RuntimeError("Unable to read the setup state response from the endpoint.") from None
    if not isinstance(reply, dict):
        raise RuntimeError("Invalid endpoint setup response.")
    if isinstance(reply.get("error"), str):
        raise ValueError(reply["error"])
    if operation == "receipt":
        _require("receipt" in reply, "Incomplete endpoint setup response.")
        return reply["receipt"]
    _require("state" in reply, "Incomplete endpoint setup response.")
    state = reply["state"]
    if state is not None:
        _validate(state)
    return state


@contextmanager
def local_apply_lock():
    """Serialize the whole local provider/qualification workflow across processes."""
    directory = _directory()
    _mkdir(directory)
    parent = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        info = os.fstat(parent)
        _require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "Unsafe setup lock directory.")
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open("setup-apply.lock", flags, 0o600, dir_fd=parent)
        try:
            info = os.fstat(fd)
            _require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                     and info.st_uid == os.geteuid() and info.st_nlink == 1, "Unsafe setup lock file.")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("A local setup apply is running. Retry after it finishes.") from None
            os.fsync(parent)
            yield
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def propose_intent(previous, gpu, role, cluster=None, name=None, peer=None, port=None, expected_first=None):
    """Compute the same role transition used by enrollment, without writing state."""
    _require(_digest_ok(gpu) and role in ("standalone", "first", "join"), "Invalid physical GPU identity or role.")
    if cluster is not None:
        cluster = _cluster_id(cluster)
    if previous is not None:
        _validate(previous)
        _require(previous["gpu"] == gpu and previous["role"] in ("standalone", role),
                 "Stored GPU or role conflicts with setup.")
    state = dict(previous or {"gpu": gpu, "ready": False, "ready_scope": None, "boot": None, "environment": None,
                              "partner": None, "proof": None})
    if previous is not None and previous["role"] != role:
        state.update(ready=False, ready_scope=None, boot=None, environment=None)
    state["role"] = role
    fields = {"cluster": cluster, "name": name, "peer": peer, "port": port, "expected_first": expected_first}
    for key, value in fields.items():
        prior = state.get(key)
        _require(prior is None or value is None or (type(prior) is type(value) and prior == value),
                 f"Stored {key} conflicts with setup.")
        state[key] = prior if value is None else value
    if role in ("first", "join") and state["port"] is None:
        state["port"] = 0
    if role == "first" and state["cluster"] is None:
        state["cluster"] = str(uuid.uuid4())
    _validate(state)
    return state


def save_intent(gpu, role, cluster=None, name=None, peer=None, port=None, expected_first=None):
    """Enroll locally or promote an existing standalone installation into the pair."""
    with _locked(create=True):
        old, pending = _read_record()
        if not old or old["role"] != role:
            from .firmware_topology import ensure_role_transition
            ensure_role_transition()
        state = propose_intent(old, gpu, role, cluster, name, peer, port, expected_first)
        if old != state:
            record = dict(state, _accepting=pending) if pending else state
            _store(_directory() / "setup.json", record)
        return state


def _readiness(gpu, cluster, ready, boot=None, environment=None, scope=None, *, retain_current=False):
    with _locked():
        state, pending = _read_record()
        _require(state is not None and state["gpu"] == gpu and state["cluster"] ==
                 (_cluster_id(cluster) if cluster is not None else None), "Local GPU identity or cluster changed.")
        if retain_current:
            # Compare under the state lock. A concurrent fleet acceptance can change
            # the evidence after the wizard inspected the active runtime.
            if (state["ready"] and _digest_ok(boot) and _digest_ok(environment)
                    and (boot, environment) == (state["boot"], state["environment"])):
                ready, scope = True, "cluster-only"
            else:
                boot, environment = None, None
        update = dict(state, ready=ready, ready_scope=scope)
        if not ready or boot is not None or environment is not None:
            update.update(boot=boot, environment=environment)
        _validate(update)
        if update != state:
            record = dict(update, _accepting=pending) if pending else update
            _store(_directory() / "setup.json", record)
        return update


def begin_apply(gpu, cluster, *, verified_boot=None, verified_environment=None):
    """Keep at most the cluster scope when its previously verified evidence is still current."""
    return _readiness(gpu, cluster, False, verified_boot, verified_environment, retain_current=True)


def mark_ready(gpu, cluster, boot=None, environment=None, scope="full"):
    return _readiness(gpu, cluster, True, boot, environment, scope)

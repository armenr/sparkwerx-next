"""Launch the same Spark worker locally, over Tailscale SSH, or over explicit OpenSSH."""

from dataclasses import dataclass
import ipaddress
import json
import re
import shlex
import subprocess


LOCAL = "local"
FACTORY_PYTHON = "/usr/bin/python3"
ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


@dataclass(frozen=True)
class OpenSSHPeer:
    login: str

    def __str__(self):
        return self.login


def ssh_peer(login):
    """Select OpenSSH explicitly, using the operator's established host trust."""
    account, sep, host = login.partition("@")
    if not sep or not ACCOUNT.fullmatch(account) or not 1 <= len(host) <= 253:
        raise ValueError("Expected an OpenSSH destination in USER@HOST form")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not all(LABEL.fullmatch(part) for part in host.split(".")):
            raise ValueError("Invalid OpenSSH hostname") from None
    return OpenSSHPeer(login)


def python_command(endpoint, *args):
    if endpoint == LOCAL:
        return [FACTORY_PYTHON, *args]
    command = shlex.join(["python3", *args])
    if isinstance(endpoint, OpenSSHPeer):
        return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "--", endpoint.login, command]
    return ["tailscale", "ssh", endpoint, command]


def inspect(peer, program, port, existing=False):
    args = ["-"]
    if port is not None:
        args.extend(["--fabric-port", str(port)])
    if existing:
        args.append("--runtime-only")
    try:
        result = subprocess.run(python_command(peer, *args), input=program, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=40)
    except FileNotFoundError:
        if peer == LOCAL:
            return None, "DGX factory Python 3 is unavailable"
        return None, "the selected SSH client is unavailable"
    except subprocess.TimeoutExpired:
        return None, "Spark inspection timed out"
    except OSError:
        return None, "could not launch the Spark inspection"
    if result.returncode:
        if peer == LOCAL:
            return None, "local inspection failed. Check the DGX OS Python 3 runtime"
        return None, "SSH inspection failed. Check peer access and remote Python 3"
    try:
        facts = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        return None, "Spark inspection returned unreadable data"
    if not isinstance(facts, dict):
        return None, "Spark inspection returned an unexpected format"
    return facts, None

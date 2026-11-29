"""Install and verify one owned nftables transaction before Sunshine can bind."""

import json
import subprocess
from pathlib import Path

TABLE = "sparkwerx_sunshine"
TCP = (47984, 47989, 47990, 48010)
UDP = (47998, 47999, 48000, 48002)


def command(*args, data=None, timeout=15):
    # Never print captured command output here: address and auth details stay
    # in root-private evidence, not exceptions or the operator's terminal.
    result = subprocess.run(
        [str(arg) for arg in args],
        input=data,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError(f"{Path(str(args[0])).name} failed (exit {result.returncode})")
    return result.stdout.strip()


def nft_shape(token):
    table = {"family": "inet", "name": TABLE, "comment": "sparkwerx-trial-" + token}
    chain = {
        "family": "inet",
        "table": TABLE,
        "name": "input",
        "type": "filter",
        "hook": "input",
        "prio": -20,
        "policy": "accept",
    }
    objects = [{"table": table}, {"chain": chain}]
    for protocol, ports, interfaces in (
        ("tcp", 47990, "lo"),
        ("tcp", {"set": [47984, 47989, 48010]}, {"set": ["lo", "tailscale0"]}),
        ("udp", {"set": list(UDP)}, {"set": ["lo", "tailscale0"]}),
    ):
        objects.append(
            {
                "rule": {
                    "family": "inet",
                    "table": TABLE,
                    "chain": "input",
                    "expr": [
                        {
                            "match": {
                                "op": "!=",
                                "left": {"meta": {"key": "iifname"}},
                                "right": interfaces,
                            }
                        },
                        {
                            "match": {
                                "op": "==",
                                "left": {"payload": {"protocol": protocol, "field": "dport"}},
                                "right": ports,
                            }
                        },
                        # nftables 1.1.6 treats an empty object as an invalid
                        # named-counter reference. Initialize anonymous counters
                        # explicitly; kernel readback uses this same shape.
                        {"counter": {"packets": 0, "bytes": 0}},
                        {"drop": None},
                    ],
                }
            }
        )
    return objects


def nft_batch(token):
    shape = nft_shape(token)
    return {"nftables": [{"create": shape[0]}, *({"add": item} for item in shape[1:])]}


def canonical(value):
    if isinstance(value, list):
        return [canonical(item) for item in value if not isinstance(item, dict) or "metainfo" not in item]
    if isinstance(value, dict):
        counter = value.get("counter")
        if (
            set(value) == {"counter"}
            and isinstance(counter, dict)
            and set(counter) == {"packets", "bytes"}
            and all(type(number) is int and number >= 0 for number in counter.values())
        ):
            return {"counter": {"packets": 0, "bytes": 0}}
        return {key: canonical(item) for key, item in value.items() if key != "handle"}
    return value


class Network:
    def __init__(self, nft):
        self.nft = nft

    def current(self):
        # Listing tables must succeed; a permission/tool error is not absence.
        tables = json.loads(command(self.nft, "--json", "list", "tables"))["nftables"]
        if not any(
            item.get("table", {}).get("family") == "inet" and item["table"].get("name") == TABLE
            for item in tables
        ):
            return None
        data = json.loads(command(self.nft, "--json", "list", "table", "inet", TABLE))
        return canonical(data["nftables"])

    def verify(self, context):
        if self.current() != nft_shape(context["token"]):
            raise RuntimeError("the trial network guard is absent or changed")

    def install(self, context):
        if self.current() is not None:
            raise RuntimeError("the trial firewall table already exists")
        # One atomic batch, with exclusive creation. A racing table creation
        # aborts the batch rather than appending rules to somebody else's table.
        command(
            self.nft,
            "--json",
            "--file",
            "-",
            data=json.dumps(nft_batch(context["token"])),
        )
        self.verify(context)

    def remove(self, context):
        if self.current() is None:
            return
        self.verify(context)
        command(self.nft, "delete", "table", "inet", TABLE)
        if self.current() is not None:
            raise RuntimeError("trial firewall table remains after cleanup")


def assert_ports_free():
    for table in ("tcp", "tcp6", "udp", "udp6"):
        ports = TCP if table.startswith("tcp") else UDP
        for line in Path("/proc/net/" + table).read_text().splitlines()[1:]:
            # TIME_WAIT is not a listener and survives a correctly stopped
            # server. UDP has no listen operation: every bound socket counts.
            if table.startswith("tcp") and line.split()[3] != "0A":
                continue
            if int(line.split()[1].rsplit(":", 1)[1], 16) in ports:
                raise RuntimeError("a trial port is already occupied")

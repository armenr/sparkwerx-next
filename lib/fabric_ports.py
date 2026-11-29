"""Resolve the two PCI functions behind one external DGX Spark QSFP socket."""

import re


IFNAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}")


def selected_paths(interfaces, port):
    """Return both Ethernet observations in PCI domain order, or an empty list."""
    if not isinstance(interfaces, list) or type(port) is not int or port not in (0, 1):
        return []
    paths = {}
    names = set()
    seen_bdfs = set()
    expected = [f"{domain}:01:00.{port}" for domain in ("0000", "0002")]
    for row in interfaces:
        if not isinstance(row, dict):
            return []
        name, bdf, socket = (row.get(key) for key in ("name", "pci_bdf", "qsfp_port"))
        if not isinstance(name, str) or not IFNAME.fullmatch(name) or name in names:
            return []
        names.add(name)
        if bdf is not None:
            if not isinstance(bdf, str) or bdf in seen_bdfs:
                return []
            seen_bdfs.add(bdf)
        if type(socket) is not int or socket not in (0, 1):
            return []
        if socket == port:
            if bdf not in expected:
                return []
            paths[bdf] = row
        elif bdf in expected:
            return []
    return [paths[bdf] for bdf in expected] if len(paths) == 2 else []


def link_state(nodes, port):
    """Only carrier on the matching physical endpoints contributes to the verdict."""
    endpoints = [selected_paths(node.get("interfaces"), port) for node in nodes]
    if len(endpoints) != 2 or not all(endpoints):
        return "unknown"
    carriers = [path.get("carrier") for rows in endpoints for path in rows]
    if all(value is False for value in carriers):
        return "disconnected"
    if all(value is True for value in carriers):
        # The direct-pair layout has exactly one cabled socket on each node.
        if any(row.get("carrier") is not False for node in nodes for row in node["interfaces"]
               if row.get("qsfp_port") != port):
            return "unknown"
        return "connected-unverified"
    return "unknown"

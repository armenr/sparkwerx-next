"""Manage graphics on the Spark where this command runs."""
import argparse
import json
import subprocess
import sys


def inventory(host=None, boot=None):
    """Return only local state that is useful when selecting optional desktop work."""
    from . import kms_host, mode

    host = host or mode.Host()
    boot = boot or kms_host.Host()
    result = {"schemaVersion": 1, "dgxSpark": False, "mode": "unverified", "loadedModeset": None}
    try:
        host.platform()
    except (ValueError, OSError):
        return result
    result["dgxSpark"] = True
    result["loadedModeset"] = {"Y": True, "N": False}.get(boot.loaded())
    try:
        record = host.record()
        if mode.pending(record):
            result["mode"] = "transition"
        else:
            result["mode"], _, _ = host.mode(record)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        pass  # An inaccessible or inconsistent state cannot qualify a mode.
    return result


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["mode"]:
        from . import mode

        return mode.main(argv[1:])
    if argv[:1] == ["kms"]:
        from . import kms

        return kms.main(argv[1:])
    parser = argparse.ArgumentParser(prog="sparkwerx desktop", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mode", help="switch between factory and headless operation")
    commands.add_parser("kms", help="inspect or stage NVIDIA DRM kernel modesetting")
    commands.add_parser("inventory", help="print local read-only graphics inventory as JSON")
    args = parser.parse_args(argv)
    if args.command == "inventory":
        print(json.dumps(inventory(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read the System Manager 26.05 profile, registrations and live ownership."""

import json
import os
from pathlib import Path
import re
import stat
import subprocess


CANARY = "sparkwerx-system-canary.service"
MANAGER = "system-manager.target"
UNITS = (CANARY, MANAGER, "sysinit-reactivation.target")
UNIT_DIR = "/etc/systemd/system"
MARKER = "/etc/sparkwerx/system-canary"
WANT = f"{UNIT_DIR}/{MANAGER}.wants/{CANARY}"
BOOT = f"{UNIT_DIR}/default.target.wants/{MANAGER}"
REQUIRED = {MARKER, WANT, *(f"{UNIT_DIR}/{u}" for u in UNITS)}
LEAVES = REQUIRED | {BOOT}
PROFILE = "/nix/var/nix/profiles/system-manager-profiles/system-manager"
CURRENT = "/nix/var/nix/gcroots/system-manager-current"
STATE = "/var/lib/system-manager/state/system-manager-state.json"
PROFILE_NAME = re.compile(r"system-manager-[1-9][0-9]*-link")


def require(test, message):
    if not test:
        raise ValueError(message)


def read_json(path):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), f"duplicate JSON field in {path}")
        return result

    with path.open(encoding="utf-8") as stream:
        value = json.load(stream, object_pairs_hook=unique)
    require(isinstance(value, dict), f"expected JSON object in {path}")
    return value


def store_item(store, raw, directory=False):
    require(isinstance(raw, (str, Path)), "expected a store path")
    path = Path(raw)
    require(path.is_relative_to(store) and ".." not in path.parts, f"outside Nix store: {raw}")
    try:
        resolved = path.resolve(strict=True)
    except RuntimeError as error:
        raise ValueError(f"cyclic Nix store link: {path}") from error
    require(resolved.is_relative_to(store.resolve()) and resolved != store.resolve(),
            f"out-of-store link: {path}")
    require(resolved.is_dir() if directory else resolved.is_file(), f"wrong store object type: {path}")
    return resolved


def static_files(store, static):
    # Like the engine, traverse directory symlinks. Only ancestors of our six
    # allowed leaves can be visited, bounding recursion even with a cyclic tree.
    children = {}
    for leaf in LEAVES:
        relative = Path(leaf).relative_to("/etc")
        for prefix in relative.parents:
            child = relative.relative_to(prefix).parts[0]
            children.setdefault(prefix, set()).add(child)
    files = {}
    pending = [(Path("."), static)]
    while pending:
        relative, directory = pending.pop()
        for entry in directory.iterdir():
            require(entry.name in children[relative], f"unexpected static /etc entry: {relative / entry.name}")
            name = relative / entry.name
            if name in children:
                pending.append((name, store_item(store, entry, directory=True)))
            else:
                files[f"/etc/{name}"] = str(store_item(store, entry))
    require(REQUIRED <= files.keys(), "missing static /etc entries")
    return files


def candidate(host, target):
    """Check one explicitly trusted output and return the engine's expected effects."""
    store = host.path("/nix/store")
    path = Path(target)
    require(str(path) == str(target) and path.parent == store and
            re.fullmatch(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-system-manager", path.name) and
            not path.is_symlink() and path.is_dir(), f"expected a direct system-manager output: {target}")
    host.run("nix-store", "--check-validity", str(path))
    for name in ("activate", "deactivate", "register-profile", "system-manager-engine", "preActivationAssertions"):
        executable = store_item(store, path / "bin" / name)
        require(os.access(executable, os.X_OK), f"non-executable candidate tool: {name}")

    config = read_json(store_item(store, path / "etcFiles/etcFiles.json"))
    require(set(config) == {"entries", "staticEnv"}, "invalid etcFiles manifest")
    entries = config["entries"]
    require(isinstance(entries, dict) and set(entries) == {"sparkwerx/system-canary", "systemd/system"},
            "unexpected etcFiles entries")
    for name, entry in entries.items():
        require(isinstance(entry, dict) and entry.get("target") == name and entry.get("mode") == "symlink"
                and entry.get("enable") is True and entry.get("replaceExisting") is False
                and all(type(entry.get(key)) is int and entry[key] == 0 for key in ("uid", "gid"))
                and all(entry.get(key) == "+0" for key in ("user", "group")),
                f"unsafe etcFiles entry: {name}")
        store_item(store, entry.get("source"), directory=True)

    files = static_files(store, store_item(store, config["staticEnv"], directory=True))
    for name, source in files.items():
        entry = "sparkwerx/system-canary" if name == MARKER else "systemd/system"
        declared = Path(entries[entry]["source"]) / Path(name).relative_to("/etc")
        require(str(store_item(store, declared)) == source, f"declared and static /etc sources disagree: {name}")
    marker = re.fullmatch(r"owner=SparkWerx\nmarker=([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})\n",
                          Path(files[MARKER]).read_text(encoding="utf-8"))
    require(marker, "unrecognized SparkWerx canary marker")
    units = read_json(store_item(store, path / "services/services.json"))
    require(set(units) == set(UNITS), "unexpected services manifest")
    services = {}
    for name, entry in units.items():
        require(isinstance(entry, dict) and set(entry) == {"masked", "storePath"} and entry["masked"] is False,
                f"invalid service definition: {name}")
        source = store_item(store, entry["storePath"])
        require(str(source) == files[f"{UNIT_DIR}/{name}"], f"unit source disagrees with etcFiles: {name}")
        services[name] = entry["storePath"]
    require(files[WANT] == files[f"{UNIT_DIR}/{CANARY}"], "incorrect canary enablement target")
    require(BOOT not in files or files[BOOT] == files[f"{UNIT_DIR}/{MANAGER}"], "incorrect boot target")
    return {"target": str(path), "marker": marker[1], "boot": BOOT in files, "files": files, "services": services}


def checked_parent(host, path):
    """Upstream creates missing parents. Any existing prefix must be a safe directory."""
    here = host.root
    for component in path.parent.relative_to(here).parts:
        here = here / component
        if not os.path.lexists(here):
            break
        info = here.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == host.owner and not info.st_mode & 0o022,
                f"unsafe parent directory: {here}")


def owned_link(path, allowed):
    if not os.path.lexists(path):
        return None
    require(path.is_symlink(), f"foreign path in managed location: {path}")
    dest = os.readlink(path)
    require(dest in allowed, f"unrecognized link {path} -> {dest}")
    return dest


def registrations(host, targets):
    profile = host.path(PROFILE)
    current = host.path(CURRENT)
    checked_parent(host, profile)
    checked_parent(host, current)
    registered = {}
    if profile.parent.exists():
        for path in profile.parent.iterdir():
            if path.name == profile.name:
                continue
            if path.name == profile.name + ".lock":
                # nix-env may leave its empty regular lock file next to the selector.
                info = path.lstat()
                require(stat.S_ISREG(info.st_mode) and info.st_uid == host.owner and info.st_nlink == 1
                        and not info.st_mode & 0o022 and info.st_size == 0, f"foreign profile lock: {path}")
                continue
            require(PROFILE_NAME.fullmatch(path.name), f"foreign profile entry: {path}")
            registered[path.name] = owned_link(path, targets)
    selector = owned_link(profile, registered)
    return {"selected": registered.get(selector), "selector": selector, "registered": registered,
            "current_root": owned_link(current, targets)}


def manager_state(host, profiles):
    path = host.path(STATE)
    checked_parent(host, path)
    if not os.path.lexists(path):
        return None, [], {}
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == host.owner and info.st_nlink == 1
            and not info.st_mode & 0o022, f"unsafe manager state: {path}")
    value = read_json(path)
    require(set(value) == {"fileTree", "services", "version"} and type(value["version"]) is int
            and value["version"] in (0, 1), "unrecognized manager state format")
    tree = value["fileTree"]
    require(isinstance(tree, dict) and set(tree) == {"files", "backedUpFiles"} and tree["backedUpFiles"] == [],
            "unrecognized manager file tree or existing backups")
    files = tree["files"]
    allowed = {leaf for profile in profiles.values() for leaf in profile["files"]}
    require(isinstance(files, list) and all(isinstance(f, str) and f in allowed for f in files)
            and len(files) == len(set(files)), "foreign files in manager state")
    entries = value["services"]
    require(isinstance(entries, dict), "invalid services in manager state")
    services = {}
    for name, entry in entries.items():
        allowed = [p["services"].get(name) for p in profiles.values() if name in p["services"]]
        require(isinstance(entry, dict) and set(entry) == {"masked", "storePath"}
                and entry["masked"] is False and entry["storePath"] in allowed,
                f"foreign manager state service: {name}")
        services[name] = entry["storePath"]
    # Deactivation emits version 0 with v1 fields. Its returned service map may
    # be partial after a failed stop; validate ownership above for both versions.
    return value["version"], sorted(files), services


def check_unit_files(host, units, allowed_edges):
    """Refuse shadowing fragments, drop-ins and foreign dependency links on disk."""
    roots = (UNIT_DIR, "/run/systemd/system", "/etc/systemd/system.attached", "/run/systemd/system.attached",
             "/etc/systemd/system.control", "/run/systemd/system.control",
             "/run/systemd/transient", "/run/systemd/generator.early", "/run/systemd/generator",
             "/run/systemd/generator.late", "/usr/local/lib/systemd/system", "/usr/lib/systemd/system",
             "/lib/systemd/system")
    for base in roots:
        directory = host.path(base)
        if not directory.is_dir():
            continue
        for unit in units:
            if base != UNIT_DIR:
                require(not os.path.lexists(directory / unit), f"foreign systemd fragment: {directory / unit}")
            require(not os.path.lexists(directory / (unit + ".d")), f"foreign systemd drop-in: {directory / unit}.d")
            # systemd also loads type-wide and dash-prefix drop-ins, including
            # when a newly installed unit had no previous loaded definition.
            stem, kind = unit.split(".")
            prefixes = [""]
            prefixes.extend(stem[:i + 1] for i, char in enumerate(stem) if char == "-")
            for prefix in prefixes:
                drop_dir = directory / ((prefix + "." if prefix else "") + kind + ".d")
                require(not any(drop_dir.glob("*.conf")), f"inherited systemd drop-ins: {drop_dir}")
        for dep in directory.iterdir():
            if dep.suffix not in {".wants", ".requires", ".upholds"}:
                continue
            if dep.stem in units:
                require(dep.is_dir() and not dep.is_symlink(), f"foreign dependency directory: {dep}")
                for edge in dep.iterdir():
                    require(f"{base}/{dep.name}/{edge.name}" in allowed_edges,
                            f"foreign dependency of managed unit: {edge}")
            for unit in units:
                edge = dep / unit
                if os.path.lexists(edge):
                    require(f"{base}/{dep.name}/{unit}" in allowed_edges,
                            f"foreign enablement of managed unit: {edge}")


def unit_properties(host, unit, extra=()):
    keys = ("LoadState", "FragmentPath", "DropInPaths", *extra)
    try:
        output = host.systemctl("show", "--all", "--property=" + ",".join(keys), unit)
    except subprocess.CalledProcessError as error:
        if error.returncode != 4 or not error.stdout:
            raise
        output = error.stdout
        require("LoadState=not-found" in output.splitlines(), f"unresolved systemd unit: {unit}")
    fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    require(fields.keys() >= set(keys), f"incomplete systemd properties for {unit}")
    return fields


def check_guard_dependencies(host, service, timer):
    """Inspect relationships contributed by other loaded units, including reverse stop propagation."""
    keys = ("RequiredBy", "RequisiteOf", "BoundBy", "UpheldBy", "ConsistsOf", "PropagatesStopTo",
            "StopPropagatedFrom", "PartOf", "BindsTo",
            "OnFailure", "OnSuccess", "OnFailureOf", "OnSuccessOf", "WantedBy", "Triggers", "TriggeredBy",
            "Conflicts", "ConflictedBy")
    result = {}
    for unit in (service, timer):
        props = unit_properties(host, unit, extra=keys)
        allowed = {"Conflicts": {"shutdown.target"}, "ConflictedBy": {"shutdown.target"}}
        if unit == timer:
            allowed.update(WantedBy={"timers.target"}, Triggers={service})
        else:
            allowed["TriggeredBy"] = {timer}
        for key in keys:
            others = set(props[key].split()) - allowed.get(key, set())
            require(not others, f"{unit} has foreign {key} dependencies: {', '.join(sorted(others))}")
        result[unit] = props
    return result


def unit_surface(host, profiles, files, state_files):
    # Even non-ephemeral deactivation repairs a missing /run/systemd/system.
    runtime = host.path("/run/systemd/system")
    checked_parent(host, runtime)
    require(not os.path.lexists(runtime) or (not runtime.is_symlink() and runtime.is_dir()),
            f"unsafe runtime systemd directory: {runtime}")
    check_unit_files(host, UNITS, {WANT, BOOT})
    for unit in UNITS:
        props = unit_properties(host, unit)
        require(not props["DropInPaths"], f"effective drop-ins for {unit}")
        fragment = props["FragmentPath"]
        if props["LoadState"] == "not-found" and not fragment:
            continue
        logical = f"{UNIT_DIR}/{unit}"
        owned = {p["files"][logical] for p in profiles.values()}
        if logical in files or logical in state_files:
            owned.update((logical, str(host.path(logical))))
        require(props["LoadState"] == "loaded" and fragment in owned, f"foreign systemd unit {unit}: {fragment}")


def observe(host, known_targets):
    """Describe exact or partial activation, raising on evidence of another owner."""
    profiles = {str(target): candidate(host, target) for target in known_targets}
    result = registrations(host, profiles)
    version, state_files, services = manager_state(host, profiles)
    files = {}
    for name in sorted(LEAVES):
        path = host.path(name)
        checked_parent(host, path)
        require(not os.path.lexists(str(path) + ".system-manager-backup"), f"existing manager backup: {path}")
        allowed = {p["files"][name] for p in profiles.values() if name in p["files"]}
        source = owned_link(path, allowed)
        if source is not None:
            files[name] = source
    unit_surface(host, profiles, files, state_files)
    matches = [target for target, p in profiles.items()
               if version == 1 and p["files"] == files and set(state_files) == set(files) and p["services"] == services]
    return result | {"active": matches[0] if len(matches) == 1 else None, "empty": not (files or state_files or services),
                     "files": files, "state_files": state_files, "services": services}

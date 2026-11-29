"""Use the factory fwupd client and daemon on this node."""

from contextlib import ExitStack
import ctypes as c
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys


VENDOR_COMPONENTS = {
    "com.nvidia.dgx.spark.ec.firmware": "3d13c989-e6a8-4ead-95ee-921f09868f65",
    "com.nvidia.dgx.spark.socfw.firmware": "b488217b-3895-4fc0-b1bf-ab7005a2d45a",
    "com.nvidia.dgx.spark.usbpd2.firmware": "dd1a238a-5f8e-46bd-9401-a88da99c5a96",
}

FWUPDMGR = "/usr/bin/fwupdmgr"
SYSTEM_PYTHON = "/usr/bin/python3"
DASHBOARD_POLICY = Path("/opt/nvidia/dgx-dashboard/settings.json")
STABLE_REMOTE = "lvfs"
CHECKSUM = re.compile(r"(?:[a-f0-9]{64}|[a-f0-9]{128})")
QUERY_FLAGS = ("--json", "--no-remote-check", "--no-metadata-check", "--no-unreported-check")
PROCESS_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "HOME": "/"}
METADATA_URI = re.compile(r"https://cdn\.fwupd\.org/downloads/firmware\.xml\.(?:gz|xz|zst)")
PAYLOAD_URI = re.compile(r"https://(?:cdn\.)?fwupd\.org/downloads/[A-Za-z0-9._%+~()-]+\.cab")
REQUIRED_DEVICE_FLAGS = frozenset(("internal", "updatable", "supported", "signed-payload"))
DEVICE_BLOCKED = frozenset((
    "locked", "needs-bootloader", "is-bootloader", "wait-for-replug", "needs-activation",
    "another-write-required", "install-all-releases", "unsigned-payload", "emulated",
    "updatable-hidden", "unreachable", "wildcard-install", "affects-fde", "end-of-life",
))
RELEASE_BLOCKED = frozenset((
    "is-downgrade", "blocked-version", "blocked-approval", "is-alternate-branch", "is-community",
))


class ProviderError(RuntimeError):
    def __init__(self, message, *, attempted=False):
        super().__init__(message)
        self.attempted = attempted


def stable_remote(remote):
    uri = remote.get("MetadataUri")
    return (
        remote.get("Id") == STABLE_REMOTE
        and (remote.get("Enabled") is True or remote.get("Enabled") == "true")
        and remote.get("Kind") == "download"
        and isinstance(uri, str)
        and METADATA_URI.fullmatch(uri) is not None
        and remote.get("MetadataUriSig") == uri + ".jcat"
        and remote.get("KeyringKind") in (None, "jcat")
        and remote.get("FirmwareBaseUri") in (None, "", "https://fwupd.org/downloads")
    )


def _dashboard_policy():
    try:
        info = DASHBOARD_POLICY.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ProviderError("Unable to read DGX Dashboard update policy.") from exc
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("unsafe ownership or mode")
        if info.st_size > 65536:
            raise ValueError("oversized settings file")
        with DASHBOARD_POLICY.open(encoding="utf-8") as policy_file:
            policy = json.load(policy_file)
        enabled = policy.get("update", {}).get("enabled", True)
        if type(enabled) is not bool:
            raise ValueError("invalid update policy")
    except (OSError, AttributeError, ValueError, RecursionError) as exc:
        raise ProviderError("DGX Dashboard update policy could not be verified.") from exc
    if not enabled:
        raise ProviderError("The administrator disabled updates in DGX Dashboard policy.")


def _diagnostic(value):
    printable = "".join(char for char in value[:2048] if char.isprintable() or char.isspace())
    return " ".join(printable.split())[:500]


def _query(argv, payload=None, *, timeout=25):
    try:
        return subprocess.run(
            argv, input=payload, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=PROCESS_ENV, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProviderError(f"Factory firmware provider is unavailable ({type(exc).__name__}).") from exc


def _wait_for_install(argv, payload):
    # No subprocess.run or operation timeout here. Both can kill the worker while fwupd is writing.
    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=PROCESS_ENV, start_new_session=True,
        )
    except OSError as exc:
        raise ProviderError("Could not start the factory firmware installer.") from exc
    while True:
        try:
            stdout, stderr = process.communicate(payload)
            return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        except KeyboardInterrupt:
            # Popen.communicate can be resumed and the daemon must finish the submitted operation.
            payload = None


class FactoryFwupd:
    def _call(self, action, **request):
        argv = [SYSTEM_PYTHON, "-I", "-B", str(Path(__file__).resolve())]
        payload = json.dumps({"action": action, **request})
        is_install = action == "apply"
        if is_install:
            result = _wait_for_install(argv, payload)
        else:
            result = _query(argv, payload, timeout=120 if action == "refresh" else 25)
        try:
            reply = json.loads(result.stdout)
        except ValueError:
            reply = None
        if isinstance(reply, dict):
            if result.returncode == 0 and reply.get("ok") is True:
                return {key: value for key, value in reply.items() if key != "ok"}
            if result.returncode == 1 and isinstance(reply.get("error"), str) and type(reply.get("attempted")) is bool:
                raise ProviderError(reply["error"], attempted=reply["attempted"])
        detail = _diagnostic(result.stderr)
        raise ProviderError(
            "Factory fwupd worker ended without a result." + (f" {detail}" if detail else ""),
            attempted=is_install,
        )

    def probe(self):
        try:
            return self._call("probe")
        except ProviderError as exc:
            return {"apply_supported": False, "problem": str(exc)}

    def refresh(self):
        return self._call("refresh")

    def apply(self, device_id, version, *, remote_id, checksums, component_id, installed, automatic=False):
        request = {
            "device_id": device_id, "version": version, "remote_id": remote_id,
            "checksums": checksums, "component_id": component_id, "installed": installed,
            "automatic": automatic,
        }
        _validate_selection(request)
        return self._call("apply", **request)


def _validate_selection(selection):
    device_id = selection.get("device_id")
    component_id = selection.get("component_id")
    checksums = selection.get("checksums")
    installed = selection.get("installed")
    version = selection.get("version")
    if not isinstance(device_id, str) or not re.fullmatch(r"[a-f0-9]{40}", device_id):
        raise ProviderError("A full fwupd device ID is required.")
    if not isinstance(component_id, str) or component_id not in VENDOR_COMPONENTS or selection.get("remote_id") != STABLE_REMOTE:
        raise ProviderError("The selected update must come from the stable DGX Spark LVFS catalog.")
    if not isinstance(checksums, (list, tuple)) or not checksums or not all(
        isinstance(digest, str) and CHECKSUM.fullmatch(digest) for digest in checksums
    ):
        raise ProviderError("The selected release requires a SHA-256 or SHA-512 checksum.")
    if not all(isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable() for value in (installed, version)) or installed == version:
        raise ProviderError("The selected release requires distinct installed and target versions.")
    if type(selection.get("automatic")) is not bool:
        raise ProviderError("The firmware update mode is invalid.")


class _GError(c.Structure):
    _fields_ = [("domain", c.c_uint), ("code", c.c_int), ("message", c.c_char_p)]


class _GPtrArray(c.Structure):
    _fields_ = [("pdata", c.POINTER(c.c_void_p)), ("len", c.c_uint)]


class _NativeFwupd:
    """The two supported libfwupd ABIs expose the same direct release operation."""

    def __init__(self, stack):
        architecture = {"aarch64": "aarch64", "x86_64": "x86_64"}.get(platform.machine())
        if platform.system() != "Linux" or architecture is None:
            raise ProviderError("Factory fwupd is only available on supported Linux systems.")
        lib_dir = Path("/usr/lib") / f"{architecture}-linux-gnu"
        try:
            for soname, suffix in ((3, ""), (2, "2")):
                library = lib_dir / f"libfwupd.so.{soname}"
                if library.is_file():
                    self.library = c.CDLL(str(library))
                    break
            else:
                raise ProviderError("The supported factory libfwupd is missing.")
            self._bind(suffix)
        except (OSError, AttributeError) as exc:
            raise ProviderError("The factory libfwupd ABI is unavailable.") from exc

        self.stack = stack
        self.client = self.new()
        if not self.client:
            raise ProviderError("Could not allocate a factory fwupd client.")
        stack.callback(self.unref, self.client)
        self._call(self.connect, self.client)
        self.version = self._string(self.get_daemon_version(self.client))
        family = r"2\.[01]\.\d+" if soname == 3 else r"1\.9\.\d+"
        if not re.fullmatch(family, self.version):
            raise ProviderError("The factory fwupd daemon version is unsupported for managed updates.")
        self.set_user_agent(self.client, b"SparkWerx", b"1")

    def _bind(self, suffix):
        pointer, string, integer, flags = c.c_void_p, c.c_char_p, c.c_int, c.c_uint64
        error = c.POINTER(c.POINTER(_GError))
        array = c.POINTER(_GPtrArray)
        signatures = {
            "new": ("fwupd_client_new", pointer, []),
            "connect": ("fwupd_client_connect", integer, [pointer, pointer, error]),
            "get_daemon_version": ("fwupd_client_get_daemon_version", string, [pointer]),
            "set_user_agent": ("fwupd_client_set_user_agent_for_package", None, [pointer, string, string]),
            "only_trusted": ("fwupd_client_get_only_trusted", integer, [pointer]),
            "tainted": ("fwupd_client_get_tainted", integer, [pointer]),
            "status": ("fwupd_client_get_status", integer, [pointer]),
            "status_name": ("fwupd_status_to_string", string, [integer]),
            "get_remote": ("fwupd_client_get_remote_by_id", pointer, [pointer, string, pointer, error]),
            "remote_flags": ("fwupd_remote_get_flags", flags, [pointer]),
            "remote_flag": ("fwupd_remote_flag_from_string", flags, [string]),
            "remote_kind": ("fwupd_remote_get_kind", integer, [pointer]),
            "remote_kind_name": ("fwupd_remote_kind_to_string", string, [integer]),
            "metadata_uri": ("fwupd_remote_get_metadata_uri", string, [pointer]),
            "metadata_sig": ("fwupd_remote_get_metadata_uri_sig", string, [pointer]),
            "firmware_base": ("fwupd_remote_get_firmware_base_uri", string, [pointer]),
            "remote_age": ("fwupd_remote_get_age", flags, [pointer]),
            "refresh_interval": ("fwupd_remote_get_refresh_interval", flags, [pointer]),
            "get_device": ("fwupd_client_get_device_by_id", pointer, [pointer, string, pointer, error]),
            "device_id": ("fwupd_device_get_id", string, [pointer]),
            "device_version": ("fwupd_device_get_version", string, [pointer]),
            "device_guid": ("fwupd_device_has_guid", integer, [pointer, string]),
            "device_flags": ("fwupd_device_get_flags", flags, [pointer]),
            "device_flag": ("fwupd_device_flag_from_string", flags, [string]),
            "device_problems": ("fwupd_device_get_problems", flags, [pointer]),
            "update_state": ("fwupd_device_get_update_state", integer, [pointer]),
            "update_state_name": ("fwupd_update_state_to_string", string, [integer]),
            "upgrades": ("fwupd_client_get_upgrades", array, [pointer, string, pointer, error]),
            "release_component": ("fwupd_release_get_appstream_id", string, [pointer]),
            "release_remote": ("fwupd_release_get_remote_id", string, [pointer]),
            "release_version": ("fwupd_release_get_version", string, [pointer]),
            "release_vendor": ("fwupd_release_get_vendor", string, [pointer]),
            "release_branch": ("fwupd_release_get_branch", string, [pointer]),
            "release_message": ("fwupd_release_get_update_message", string, [pointer]),
            "release_detach": ("fwupd_release_get_detach_caption", string, [pointer]),
            "release_flags": ("fwupd_release_get_flags", flags, [pointer]),
            "release_flag": ("fwupd_release_flag_from_string", flags, [string]),
            "release_checksums": ("fwupd_release_get_checksums", array, [pointer]),
            "release_locations": ("fwupd_release_get_locations", array, [pointer]),
            "install": (f"fwupd_client_install_release{suffix}", integer, [pointer, pointer, pointer, flags, integer, pointer, error]),
            "refresh": (f"fwupd_client_refresh_remote{suffix}", integer, [pointer, pointer, integer, pointer, error]),
            "unref": ("g_object_unref", None, [pointer]),
            "unref_array": ("g_ptr_array_unref", None, [array]),
            "free_error": ("g_error_free", None, [c.POINTER(_GError)]),
        }
        for method, (name, result_type, arguments) in signatures.items():
            function = getattr(self.library, name)
            function.argtypes = arguments
            function.restype = result_type
            setattr(self, method, function)

    @staticmethod
    def _string(value):
        return value.decode("utf-8", errors="replace") if value else ""

    def _call(self, method, *args, attempted=False):
        error = c.POINTER(_GError)()
        result = method(*args, None, c.byref(error))
        if error:
            message = _diagnostic(self._string(error.contents.message))
            self.free_error(error)
            raise ProviderError(message or "Factory fwupd reported an error.", attempted=attempted)
        if not result:
            raise ProviderError("Factory fwupd did not return a result.", attempted=attempted)
        return result

    def _remote(self):
        remote = self._call(self.get_remote, self.client, STABLE_REMOTE.encode())
        self.stack.callback(self.unref, remote)
        remote_flags = self.remote_flags(remote)
        details = {
            "Id": STABLE_REMOTE, "Enabled": self._has_flags(remote_flags, self.remote_flag, ("enabled",)),
            "Kind": self._string(self.remote_kind_name(self.remote_kind(remote))),
            "MetadataUri": self._string(self.metadata_uri(remote)),
            "MetadataUriSig": self._string(self.metadata_sig(remote)),
            "FirmwareBaseUri": self._string(self.firmware_base(remote)),
        }
        if not stable_remote(details) or self._has_flags(remote_flags, self.remote_flag, ("allow-p2p-firmware",)):
            raise ProviderError("The stable factory LVFS provider is unavailable or modified.")
        return remote

    def _check_trust(self):
        if self.tainted(self.client) or not self.only_trusted(self.client):
            raise ProviderError("The factory fwupd daemon did not confirm trusted-only installation.")

    def _idle(self):
        return self._string(self.status_name(self.status(self.client))) == "idle"

    def probe(self):
        self._remote()
        self._check_trust()
        return {"client": "factory libfwupd", "daemon": self.version, "only_trusted": True, "apply_supported": True,
                "idle": self._idle()}

    def refresh_metadata(self):
        self._check_trust()
        remote = self._remote()
        if self.remote_age(remote) < self.refresh_interval(remote):
            return {"status": "fresh", "remote_id": STABLE_REMOTE}
        if not self._idle():
            raise ProviderError("The factory fwupd daemon is busy.")
        self._call(self.refresh, self.client, remote, 0)
        return {"status": "refreshed", "remote_id": STABLE_REMOTE}

    @staticmethod
    def _has_flags(all_flags, convert, names):
        values = (convert(name.encode()) for name in names)
        return all(value not in (0, (1 << 64) - 1) and all_flags & value for value in values)

    def _array_strings(self, array):
        if not array:
            return []
        return [self._string(c.cast(item, c.c_char_p).value) for item in array.contents.pdata[:array.contents.len]]

    def _device(self, selection):
        device = self._call(self.get_device, self.client, selection["device_id"].encode())
        self.stack.callback(self.unref, device)
        if (
            self._string(self.device_id(device)) != selection["device_id"]
            or self._string(self.device_version(device)) != selection["installed"]
            or not self.device_guid(device, VENDOR_COMPONENTS[selection["component_id"]].encode())
        ):
            raise ProviderError("The selected firmware device or its installed version changed.")
        flags = self.device_flags(device)
        blocked = DEVICE_BLOCKED
        if selection["automatic"]:
            blocked |= {"only-explicit-updates"}
        if (
            self.device_problems(device)
            or self._string(self.update_state_name(self.update_state(device))) in (
                "pending", "needs-reboot", "failed", "failed-transient",
            )
            or not self._has_flags(flags, self.device_flag, REQUIRED_DEVICE_FLAGS)
            or any(self._has_flags(flags, self.device_flag, (name,)) for name in blocked)
        ):
            raise ProviderError("The selected device is not eligible for a single managed update.")
        return device

    def _matches(self, release, selection):
        flags = self.release_flags(release)
        release_checksums = {
            digest.lower() for digest in self._array_strings(self.release_checksums(release))
            if CHECKSUM.fullmatch(digest.lower())
        }
        locations = self._array_strings(self.release_locations(release))
        return (
            self._string(self.release_component(release)) == selection["component_id"]
            and self._string(self.release_remote(release)) == STABLE_REMOTE
            and self._string(self.release_version(release)) == selection["version"]
            and self._string(self.release_vendor(release)) == "NVIDIA"
            and self._string(self.release_branch(release)) in ("", "default", "stable")
            and not self.release_message(release)
            and not self.release_detach(release)
            and release_checksums == set(selection["checksums"])
            and self._has_flags(flags, self.release_flag, ("trusted-metadata", "is-upgrade"))
            and not any(self._has_flags(flags, self.release_flag, (name,)) for name in RELEASE_BLOCKED)
            and bool(locations)
            and all(PAYLOAD_URI.fullmatch(location) for location in locations)
        )

    def apply(self, selection):
        _validate_selection(selection)
        if os.geteuid() != 0:
            raise ProviderError("Install requires the local operator's existing administrator authorization.")
        self._check_trust()
        self._remote()
        if not self._idle():
            raise ProviderError("The factory fwupd daemon is busy.")
        device = self._device(selection)
        releases = self._call(self.upgrades, self.client, selection["device_id"].encode())
        self.stack.callback(self.unref_array, releases)
        matches = [release for release in releases.contents.pdata[:releases.contents.len] if self._matches(release, selection)]
        if len(matches) != 1:
            raise ProviderError("The selected exact signed LVFS upgrade is unavailable or ambiguous.")

        # Keep the daemon's version, signature, and requirements checks enabled.
        # No completion handler issues a reboot, shutdown, or activation.
        self._call(self.install, self.client, device, matches[0], 0, 0, attempted=True)
        return {"status": "submitted", "device_id": selection["device_id"], "version": selection["version"]}


def _worker():
    try:
        request = json.loads(sys.stdin.read(16384))
        action = request.get("action")
        _dashboard_policy()
        with ExitStack() as stack:
            client = _NativeFwupd(stack)
            if action == "probe":
                result = client.probe()
            elif action == "refresh":
                result = client.refresh_metadata()
            elif action == "apply":
                result = client.apply(request)
            else:
                raise ProviderError("Unknown factory fwupd request.")
    except (AttributeError, ValueError, RecursionError):
        print(json.dumps({"ok": False, "error": "Invalid factory fwupd request.", "attempted": False}))
        return 1
    except ProviderError as exc:
        print(json.dumps({"ok": False, "error": str(exc), "attempted": exc.attempted}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(_worker())

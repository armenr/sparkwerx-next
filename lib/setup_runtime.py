"""Select the GPU runtime for one on-box setup, including a direct join."""

import subprocess

from nix.userland import provider as userland
from . import setup_artifacts, standalone
from .standalone_bundle import read_bundle


PACKAGE = "nccl-portable"


class SetupRuntime:
    def __init__(self, stack, explicit, cluster_only):
        self.stack = stack
        self.explicit = explicit
        self.cluster_only = cluster_only
        self.preview = None
        self.rooted = None
        self.portable_peers = set()

    def portable(self, apply):
        if self.rooted:
            return self.rooted
        if not apply and self.preview is not None:
            return self.preview
        if self.cluster_only:
            try:
                if apply:
                    if userland.ensure_nix():
                        raise ValueError("The pinned Nix runtime could not be prepared")
                else:
                    _, detail = userland.inspect_runtime()
                    print(detail)
            except userland.ERRORS as error:
                raise ValueError(f"{error}. To stage the GPU runtime with existing management, "
                                 "supply --runtime-bundle DIR from a trusted release build.") from error
        if not apply:
            print("GPU runtime: select this release's #nccl-portable with Nix.")
            try:
                output = setup_artifacts.selected(PACKAGE)
            except setup_artifacts.OfflineSelectionUnavailable:
                output = None
            self.preview = read_bundle(output) if output else standalone.PENDING_PORTABLE
            return self.preview

        print("GPU runtime: realize and verify this release's #nccl-portable with Nix.", flush=True)
        try:
            directory = self.stack.enter_context(setup_artifacts.realize(PACKAGE))
            self.rooted = read_bundle(directory)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"Could not realize and validate #nccl-portable. {error}") from error
        if self.preview not in (None, standalone.PENDING_PORTABLE) and self.rooted != self.preview:
            raise ValueError("The selected #nccl-portable output changed since preview. Rerun setup.")
        return self.rooted

    def for_peer(self, peer, *, apply):
        if self.explicit:
            return self.explicit
        if self.cluster_only and peer not in self.portable_peers:
            status, _ = standalone.inspect_environment(peer, standalone.ADOPT_VERIFIED)
            if status == "no-change":
                return standalone.ADOPT_VERIFIED
            if status != "changes":
                raise ValueError(f"Could not inspect the active GPU runtime on {peer}. Check access and the managed venv.")
        bundle = self.portable(apply)
        if apply:
            self.portable_peers.add(peer)
        return bundle

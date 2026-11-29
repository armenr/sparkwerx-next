"""Execute an exact factory firmware offer under a single fleet coordinator."""

import secrets
import subprocess

from . import schedule
from .discovery import discover
from .provider import FactoryFwupd, ProviderError


DAY = 86400
FRESH_PEER = 900
TERMINAL = {"verified", "declined"}
RELEASE = ("id", "installed", "target", "component_id", "remote_id", "checksums", "activation")


def public_scope(scope):
    if not scope:
        return None
    return {key: scope[key] for key in ("mode", "generation", "member_id", "peer_id", "coordinator_id")
            if key in scope}


def cohort(scope):
    return sorted(scope[k] for k in ("member_id", "peer_id") if k in scope)


def exact(device):
    return {field: device[field] for field in RELEASE}


def eligible(observation, automatic):
    flag = "automatic" if automatic else "eligible"
    if (observation.get("platform") != "founders-edition" or observation.get("power") != "ac"
            or observation.get("provider") != "ready" or observation.get("dashboard") != "enabled"):
        return []
    return [item for item in observation["devices"] if item["state"] == "available" and item.get(flag) is True]


def open_receipt(report):
    receipt = report.get("receipt")
    return receipt if receipt and receipt["phase"] not in TERMINAL else None


class Updates:
    def __init__(self, host, provider=None, inspect=discover):
        self.h = host
        self.provider = FactoryFwupd() if provider is None else provider
        self.inspect = inspect

    def check(self):
        observation = self.inspect(self.h, now=self.h.now())
        if observation["platform"] == "founders-edition" and observation["provider"] == "ready":
            backend = self.provider.probe()
            observation["managed_apply_supported"] = backend.get("apply_supported") is True
            observation["provider_idle"] = backend.get("idle") is True
            if not observation["managed_apply_supported"]:
                observation["reasons"].append("managed-provider-unavailable-use-dgx-dashboard")
            elif not observation["provider_idle"]:
                observation["reasons"].append("factory-firmware-operation-in-progress-or-unknown")
            if not observation["managed_apply_supported"] or not observation["provider_idle"]:
                for device in observation["devices"]:
                    device["eligible"] = device["automatic"] = False
        return observation

    def observe(self, state, refresh=False, retry=False):
        now = self.h.now()
        observation = self.check()
        if (refresh and observation["platform"] == "founders-edition"
                and observation["dashboard"] == "enabled" and observation["provider"] in ("ready", "stale")
                and (retry or not state.get("refresh") or not 0 <= now - state["refresh"]["at"] < DAY)):
            try:
                outcome = self.provider.refresh()["status"]
            except ProviderError as error:
                outcome = "failed"
                state["refresh"] = {"result": outcome, "at": now, "detail": str(error)}
            else:
                state["refresh"] = {"result": outcome, "at": now}
                observation = self.check()
        state.update(observed_at=now, observation=observation)
        return observation

    def recent(self, report):
        return -30 <= self.h.now() - report.get("observed_at", 0) <= FRESH_PEER

    def peer(self, scope):
        peer = self.h.remote(scope["peer_destination"], scope["local_account"])
        expected = public_scope(scope) | {"member_id": scope["peer_id"], "peer_id": scope["member_id"]}
        permission = peer.get("permission") or {}
        held_peer = (peer.get("scope") is None and permission.get("member_id") == scope["peer_id"]
                     and permission.get("held") is True)
        if peer.get("scope") != expected and not held_peer:
            raise ValueError("verified membership disagrees with the peer firmware report")
        return peer

    def acknowledge(self, state, grant, phase, detail):
        state["receipt"] = {"token": grant["token"], "generation": grant["generation"], "phase": phase,
                            "member_id": grant["member_id"], "members": grant["members"],
                            "activation": grant["release"]["activation"],
                            "release": grant["release"], "boot": self.h.boot(), "detail": detail,
                            "at": self.h.now()}
        self.h.save(state)

    def reconcile(self, state, scope, power_cycled=False):
        receipt = open_receipt(state)
        if not receipt:
            return
        release = receipt["release"]
        observed = state["observation"]
        device = next((d for d in observed["devices"] if d["id"] == release["id"]), {})
        if device.get("state") == "staged":
            if device.get("activation") == "power-cycle" or (receipt["activation"] != "power-cycle"
                                                             and device.get("activation") == "reboot"):
                receipt["activation"] = device["activation"]
        if not scope or receipt["member_id"] != scope["member_id"] or receipt["members"] != cohort(scope):
            detail = "restore verified membership of the original physical members before reconciling"
        elif device.get("state") == "staged":
            receipt["phase"] = "staged"
            detail = "follow the provider's manual activation instructions and recheck"
        elif (observed.get("platform") != "founders-edition" or observed.get("provider") != "ready"
              or observed.get("provider_idle") is not True
              or device.get("component_id") != release["component_id"] or device.get("installed") != release["target"]
              or device.get("state") not in {"available", "current"}):
            receipt["phase"] = "unknown"
            detail = "target active version is unconfirmed; inspect DGX Dashboard before retrying"
        elif receipt["activation"] in ("reboot", "power-cycle") and self.h.boot() == receipt["boot"]:
            receipt["phase"] = "staged"
            detail = "awaiting operator-initiated " + receipt["activation"]
        elif receipt["activation"] == "power-cycle" and not (power_cycled or receipt.get("power_cycled")):
            receipt["phase"] = "staged"
            detail = "after the required physical power cycle, run reconcile --power-cycled"
        else:
            if power_cycled:
                receipt["power_cycled"] = True
            receipt["phase"] = "verification-pending"
            detail = "active firmware matches; fresh GPU and management qualification is pending"
            if scope["mode"] == "pair":
                detail += " including the pair fabric"
            # A full collective is useful only after the workload has drained.
            if self.h.idle(False) and self.h.qualify(scope):
                receipt["phase"] = "verified"
                detail = "active target and fresh hardware qualification passed"
        receipt.update(detail=detail, at=self.h.now())
        self.h.save(state)

    def run_grant(self, state, scope, grant, automatic, peer):
        """The write-ahead receipt survives connection or power loss during a flash."""
        if grant["member_id"] != scope["member_id"] or grant["generation"] != scope["generation"]:
            raise ValueError("grant belongs to a different member or membership generation")
        prior = state.get("receipt", {})
        if prior.get("token") == grant["token"]:
            return
        if open_receipt(state):
            raise ValueError("an unresolved firmware attempt already owns this node")
        release = grant["release"]
        if self.h.now() > grant["expires"]:
            self.acknowledge(state, grant, "declined", "grant expired before dispatch")
            return
        if automatic and not grant["automatic"]:
            return
        observation = self.observe(state)
        candidates = eligible(observation, automatic)
        if (not any(exact(d) == release for d in candidates) or not scope["recovery_ready"]
                or self.h.scope() != scope or not self.h.idle(automatic)
                or (peer is not None and not self.safe_sibling(peer, automatic))
                or state.get("refresh", {}).get("result") == "failed"):
            self.acknowledge(state, grant, "declined", "prerequisites, release, power or running work changed")
            return
        if automatic and not schedule.in_window(schedule.policy()):
            self.acknowledge(state, grant, "declined", "maintenance window closed before dispatch")
            return
        if not 0 < grant["expires"] - self.h.now() <= FRESH_PEER + 30 or self.h.scope() != scope:
            self.acknowledge(state, grant, "declined", "grant expired or verified membership changed during preflight")
            return
        self.acknowledge(state, grant, "applying", "factory firmware operation started; do not interrupt power")
        try:
            self.provider.apply(release["id"], release["target"], installed=release["installed"],
                                component_id=release["component_id"], remote_id=release["remote_id"],
                                checksums=release["checksums"], automatic=automatic)
        except ProviderError as error:
            receipt = state["receipt"]
            receipt.update(phase="unknown" if error.attempted else "declined", provider_error=str(error),
                           detail=str(error), at=self.h.now())
            self.h.save(state)
        self.observe(state)
        self.reconcile(state, scope)

    def issue(self, state, scope, target, device, automatic):
        grant = {"token": secrets.token_hex(16), "generation": scope["generation"], "member_id": target,
                 "members": cohort(scope),
                 "release": exact(device), "automatic": automatic, "expires": self.h.now() + FRESH_PEER}
        state["grant"] = grant
        self.h.save(state)
        return grant

    def retire(self, state, grant, report):
        ack = (report or {}).get("receipt", {})
        if (ack.get("phase") not in TERMINAL or
                any(ack.get(k) != grant[k] for k in ("token", "generation", "member_id", "members", "release"))):
            return False
        state["last_member"] = grant["member_id"]
        state["grant"] = None
        self.h.save(state)
        return True

    def safe_sibling(self, report, automatic):
        idle = "work_idle" if automatic else "gpu_idle"
        return (self.permitted(report) and self.recent(report) and report.get(idle) is True and report.get("recovery_ready") is True
                and not open_receipt(report)
                and report.get("observation", {}).get("provider_idle") is True
                and report.get("observation", {}).get("state") in {"available", "current"})

    @staticmethod
    def permitted(report):
        scope, permit = report.get("scope") or {}, report.get("permission") or {}
        return (bool(scope) and permit.get("held") is False and permit.get("member_id") == scope["member_id"]
                and permit.get("binding") == scope["generation"])

    def settle(self, state, scope):
        """Expire only never-dispatched work. A live or unknown attempt retains its grant."""
        if not scope:
            return
        local = scope["member_id"]
        own_grant = state.get("grant")
        grant = own_grant
        if not grant and scope["mode"] == "pair" and scope["coordinator_id"] != local:
            grant = self.peer(scope).get("grant")
        if not grant or grant["members"] != cohort(scope):
            return
        if (grant["member_id"] == local and self.h.now() > grant["expires"] and not open_receipt(state)
                and state.get("receipt", {}).get("token") != grant["token"]):
            self.acknowledge(state, grant, "declined", "grant expired before dispatch")
        if own_grant:
            report = state if grant["member_id"] == local else self.peer(scope)
            self.retire(state, grant, report)

    def coordinate(self, state, scope, automatic, selection=None):
        """Only the verified coordinator publishes or retires a grant."""
        paired = scope["mode"] == "pair"
        peer = self.peer(scope) if paired else None
        local = scope["member_id"]
        if paired and local != scope["coordinator_id"]:
            grant = peer.get("grant")
            if not grant or grant["member_id"] != local:
                if selection:
                    raise ValueError("ask the pair coordinator to authorize this exact device and version")
                return
            if selection and (local, grant["release"]["id"], grant["release"]["target"]) != selection:
                raise ValueError("the coordinator authorized a different release")
            self.run_grant(state, scope, grant, automatic, peer)
            return

        if peer and peer.get("grant"):
            raise ValueError("the other member still holds a coordinator grant; reconcile before changing roles")
        grant = state.get("grant")
        if grant:
            target_state = state if grant["member_id"] == local else peer
            if not self.retire(state, grant, target_state):
                if grant["generation"] != scope["generation"]:
                    raise ValueError("resolve the prior grant on its original physical members before advancing")
                if selection and (grant["member_id"], grant["release"]["id"], grant["release"]["target"]) != selection:
                    raise ValueError("another release still holds the firmware grant")
                if grant["member_id"] == local:
                    self.run_grant(state, scope, grant, automatic, peer)
                return
        members = [(local, state)]
        if paired:
            if not self.recent(peer) or not self.permitted(peer):
                raise ValueError("peer firmware report is stale or permission is on hold; review the sibling")
            members.append((scope["peer_id"], peer))
        # Hold the sibling on any staged or uncertain managed transaction. An
        # upstream activation outside SparkWerx also blocks the rolling update.
        if any(open_receipt(report) or report.get("observation", {}).get("state") in {"staged", "unknown"}
               or report.get("scope") is None for _, report in members):
            raise ValueError("one or more members still require firmware inspection or activation")
        if automatic:
            members.sort(key=lambda entry: entry[0] == state.get("last_member"))
        for member, report in members:
            if automatic and (not report.get("auto_ready") or report.get("refresh", {}).get("result") == "failed"):
                continue
            for device in eligible(report["observation"], automatic):
                if selection and (member, device["id"], device["target"]) != selection:
                    continue
                sibling = peer if member == local else state
                if sibling is not None and not self.safe_sibling(sibling, automatic):
                    continue
                grant = self.issue(state, scope, member, device, automatic)
                if member == local:
                    self.run_grant(state, scope, grant, automatic, peer)
                return
        if selection:
            raise ValueError("the selected device and version are not currently eligible")

    def process(self, action, device=None, version=None, peer=False, power_cycled=False):
        automatic = action == "tick"
        with self.h.lock():
            state = self.h.load()
            scope = self.h.scope()
            policy = schedule.policy() if automatic else {}
            auto_poll = policy.get("mode") == "auto"
            in_window = auto_poll and schedule.in_window(policy)
            # The five-minute timer can reuse a recent observation outside its
            # window. Every firing of the daily check-only timer gets a report.
            if (auto_poll and not in_window and not open_receipt(state) and not state.get("grant")
                    and state.get("scope") == public_scope(scope)
                    and 0 <= self.h.now() - state.get("observed_at", 0) < DAY):
                # Close a previously advertised window as soon as the timer sees it.
                if state.get("auto_ready"):
                    state["auto_ready"] = False
                    self.h.save(state)
                return state
            observation = self.observe(state, refresh=automatic or action == "refresh", retry=action == "refresh")
            state.update(scope=public_scope(scope), recovery_ready=bool(scope and scope["recovery_ready"]),
                         auto_ready=bool(
                in_window and scope and scope["recovery_ready"] and eligible(observation, True)))
            if scope and scope["mode"] == "pair":
                try:
                    state["work_idle"] = self.h.idle(True)
                    state["gpu_idle"] = state["work_idle"] or self.h.idle(False)
                except (OSError, subprocess.SubprocessError):
                    state["work_idle"] = state["gpu_idle"] = False
            state.pop("deferred", None)
            self.h.save(state)
            if action == "refresh":
                return state
            try:
                self.reconcile(state, scope, power_cycled)
                settle_only = action == "reconcile" or (automatic and not in_window)
                if settle_only:
                    self.settle(state, scope)
                    return state
                if not scope or not scope["recovery_ready"]:
                    raise ValueError("discovery only until fleet membership and the recovery route are verified")
                if peer and (scope["mode"] != "pair" or scope["member_id"] != scope["coordinator_id"]):
                    raise ValueError("only the pair coordinator can authorize a peer")
                member = scope["peer_id"] if peer else scope["member_id"]
                selection = None if automatic else (member, device, version)
                self.coordinate(state, scope, automatic, selection)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                state["deferred"] = str(error)
                self.h.save(state)
                if not automatic:
                    raise
            return state

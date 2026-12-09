"""Layer 4 - Safety and Action Layer.

Test-only mode: reports what would be removed and removes nothing (FR4).
Delete mode:    reads every marked resource again just before removing it and
                keeps it if the rule no longer holds (FR5); removes pods first,
                waits until each pod is really gone, then removes PVCs (FR6).
Deletes are sent with a UID precondition, so a resource that was replaced by a
new one with the same name is never deleted by mistake.
"""
import subprocess
import time

from .decision import USING_PHASES, decide_pod, is_protected, workload_claim


def _status(exc):
    return getattr(exc, "status", None)


def _delete_options(uid):
    from kubernetes import client
    return client.V1DeleteOptions(preconditions=client.V1Preconditions(uid=uid))


class Actor:
    def __init__(self, core_api, collector, settings, sleep=time.sleep, clock=time.monotonic,
                 delete_options=_delete_options):
        self.core = core_api
        self.collector = collector
        self.s = settings
        self.sleep = sleep
        self.clock = clock
        self.delete_options = delete_options

    # ---- entry point -------------------------------------------------------
    def apply(self, pod_decisions, pvc_decisions):
        for d in pod_decisions + pvc_decisions:
            if not d.marked:
                d.outcome = "kept"
            elif self.s.mode == "test-only":
                d.outcome = "would-remove"
        if self.s.mode == "delete":
            if self.s.pre_delete_hook:                 # experiment only: change the cluster just before removal
                subprocess.run(self.s.pre_delete_hook, shell=True, timeout=300, check=False)
            if self.s.rules == "pattern":              # base-paper baseline: delete straight away
                for d in pod_decisions + pvc_decisions:
                    if d.marked:
                        self._timed(self._remove_direct, d)
                return pod_decisions, pvc_decisions
            for d in pod_decisions:                    # pods first ...
                if d.marked:
                    self._timed(self._remove_pod, d)
            for d in pvc_decisions:                    # ... then PVCs
                if d.marked:
                    self._timed(self._remove_pvc, d)
        return pod_decisions, pvc_decisions

    def _timed(self, fn, d):
        start = self.clock()
        try:
            fn(d)
        except Exception as e:                         # never stop the whole run for one resource
            d.outcome, d.error = "error", f"{type(e).__name__}: {e}"
        d.duration_ms = int((self.clock() - start) * 1000)

    def _remove_direct(self, d):
        """Baseline: no re-check and no waiting between pods and PVCs."""
        if d.kind == "pod":
            self.core.delete_namespaced_pod(d.name, d.namespace, body=self.delete_options(d.uid))
        else:
            self.core.delete_namespaced_persistent_volume_claim(d.name, d.namespace,
                                                                body=self.delete_options(d.uid))
        d.outcome = "removed"

    def _keep(self, d, why):
        d.outcome = "kept"
        d.reason = f"changed on re-check: {why}"

    # ---- pods --------------------------------------------------------------
    def _remove_pod(self, d):
        try:
            live = self.core.read_namespaced_pod(d.name, d.namespace)
        except Exception as e:
            if _status(e) == 404:
                return self._keep(d, "pod no longer exists")
            raise
        if live.metadata.uid != d.uid:
            return self._keep(d, "pod was replaced by a new one with the same name")
        info = self.collector.pod_from_api(live)
        fresh = self.collector.read_cpu_once().get(info.key)
        info.cpu_readings = d.cpu_readings + [fresh]
        again = decide_pod(info, self.s)
        if not again.marked:
            return self._keep(d, again.reason)
        self.core.delete_namespaced_pod(d.name, d.namespace, body=self.delete_options(d.uid))
        if not self._wait_until_gone(d):
            d.outcome, d.error = "error", f"pod still present after {self.s.delete_wait_seconds}s"
            return
        d.outcome = "removed"

    def _wait_until_gone(self, d):
        deadline = self.clock() + self.s.delete_wait_seconds
        while self.clock() < deadline:
            try:
                live = self.core.read_namespaced_pod(d.name, d.namespace)
                if live.metadata.uid != d.uid:
                    return True                        # old pod gone, a new one took the name
            except Exception as e:
                if _status(e) == 404:
                    return True
                raise
            self.sleep(2)
        return False

    # ---- PVCs --------------------------------------------------------------
    def _remove_pvc(self, d):
        try:
            live = self.core.read_namespaced_persistent_volume_claim(d.name, d.namespace)
        except Exception as e:
            if _status(e) == 404:
                return self._keep(d, "PVC no longer exists")
            raise
        if live.metadata.uid != d.uid:
            return self._keep(d, "PVC was replaced by a new one with the same name")
        protected, why = is_protected(d.namespace, live.metadata.labels or {}, self.s)
        if protected:
            return self._keep(d, why)
        users = [p.metadata.name for p in self.core.list_namespaced_pod(d.namespace).items
                 if (p.status.phase if p.status else "Unknown") in USING_PHASES
                 and any(v.persistent_volume_claim and v.persistent_volume_claim.claim_name == d.name
                         for v in (p.spec.volumes or []))]
        if users:
            return self._keep(d, "now used by pod(s): " + ", ".join(users))
        if self.s.rules == "extended":
            planned = workload_claim(self.collector.pvc_from_api(live), self.collector.list_workloads())
            if planned:
                return self._keep(d, planned)
        self.core.delete_namespaced_persistent_volume_claim(d.name, d.namespace,
                                                            body=self.delete_options(d.uid))
        d.outcome = "removed"

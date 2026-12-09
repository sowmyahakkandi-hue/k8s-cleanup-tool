"""Layer 2 - Data Collection Layer.

Lists pods and PVCs (with their age and which pod uses which PVC) and reads
the CPU use of every pod several times over the watch period.
"""
import time
from datetime import datetime, timezone

from .models import PodInfo, PVCInfo

METRICS_GROUP, METRICS_VERSION = "metrics.k8s.io", "v1beta1"


def parse_cpu(quantity):
    """Convert a Kubernetes CPU quantity ('250m', '12345678n', '1') to millicores."""
    q = str(quantity).strip()
    units = {"n": 1e-6, "u": 1e-3, "m": 1.0}
    if q and q[-1] in units:
        return float(q[:-1]) * units[q[-1]]
    return float(q) * 1000.0


def age_in_days(created, labels, settings, now=None):
    """Age of a resource in days. In experiments the age can come from a label,
    because a real creation date cannot be changed."""
    if settings.use_simulated_age and settings.simulated_age_label in (labels or {}):
        return float(labels[settings.simulated_age_label])
    now = now or datetime.now(timezone.utc)
    return (now - created).total_seconds() / 86400.0


class Collector:
    def __init__(self, core_api, metrics_api, settings, sleep=time.sleep, apps_api=None, batch_api=None):
        self.core = core_api
        self.metrics = metrics_api
        self.apps = apps_api
        self.batch = batch_api
        self.s = settings
        self.sleep = sleep

    # ---- pods and PVCs -------------------------------------------------
    def _list(self, namespaced_fn, all_fn):
        if self.s.namespaces:
            items = []
            for ns in self.s.namespaces:
                items.extend(namespaced_fn(ns).items)
            return items
        return all_fn().items

    def list_pods(self):
        raw = self._list(self.core.list_namespaced_pod, self.core.list_pod_for_all_namespaces)
        return [self.pod_from_api(p) for p in raw]

    def list_pvcs(self):
        raw = self._list(self.core.list_namespaced_persistent_volume_claim,
                         self.core.list_persistent_volume_claim_for_all_namespaces)
        return [self.pvc_from_api(c) for c in raw]

    def pod_from_api(self, p):
        labels = p.metadata.labels or {}
        claims = [v.persistent_volume_claim.claim_name
                  for v in (p.spec.volumes or []) if v.persistent_volume_claim]
        return PodInfo(
            namespace=p.metadata.namespace, name=p.metadata.name, uid=p.metadata.uid,
            age_days=age_in_days(p.metadata.creation_timestamp, labels, self.s),
            phase=(p.status.phase if p.status else "Unknown") or "Unknown",
            labels=labels, has_owner=bool(p.metadata.owner_references), pvc_names=claims)

    def pvc_from_api(self, c):
        labels = c.metadata.labels or {}
        return PVCInfo(
            namespace=c.metadata.namespace, name=c.metadata.name, uid=c.metadata.uid,
            age_days=age_in_days(c.metadata.creation_timestamp, labels, self.s),
            labels=labels, volume_name=c.spec.volume_name if c.spec else None)

    # ---- workloads (v2) -------------------------------------------------
    def list_workloads(self):
        """What the applications in the cluster still plan to use (v2 rules).

        statefulsets: {(ns, name): (replicas, [claim template names])}
        template_claims: {(ns, pvc name): "Kind name"} for every PVC named in a workload's pod template
        Returns None when the workload APIs were not given (then v2 checks are skipped).
        """
        if self.apps is None or self.batch is None:
            return None
        sts, claims = {}, {}

        def add_template(kind, obj, pod_spec):
            for v in (pod_spec.volumes or []) if pod_spec else []:
                if v.persistent_volume_claim:
                    claims.setdefault((obj.metadata.namespace, v.persistent_volume_claim.claim_name),
                                      f"{kind} {obj.metadata.name}")

        for o in self._list(self.apps.list_namespaced_stateful_set, self.apps.list_stateful_set_for_all_namespaces):
            tmpl = [t.metadata.name for t in (o.spec.volume_claim_templates or [])]
            sts[(o.metadata.namespace, o.metadata.name)] = (o.spec.replicas if o.spec.replicas is not None else 1, tmpl)
            add_template("StatefulSet", o, o.spec.template.spec)
        for o in self._list(self.apps.list_namespaced_deployment, self.apps.list_deployment_for_all_namespaces):
            add_template("Deployment", o, o.spec.template.spec)
        for o in self._list(self.apps.list_namespaced_daemon_set, self.apps.list_daemon_set_for_all_namespaces):
            add_template("DaemonSet", o, o.spec.template.spec)
        for o in self._list(self.batch.list_namespaced_job, self.batch.list_job_for_all_namespaces):
            add_template("Job", o, o.spec.template.spec)
        for o in self._list(self.batch.list_namespaced_cron_job, self.batch.list_cron_job_for_all_namespaces):
            add_template("CronJob", o, o.spec.job_template.spec.template.spec)
        return {"statefulsets": sts, "template_claims": claims}

    # ---- CPU readings ----------------------------------------------------
    def read_cpu_once(self):
        """One reading for every pod the metrics-server knows: {(ns, name): millicores}."""
        if self.s.namespaces:
            items = []
            for ns in self.s.namespaces:
                items += self.metrics.list_namespaced_custom_object(
                    METRICS_GROUP, METRICS_VERSION, ns, "pods").get("items", [])
        else:
            items = self.metrics.list_cluster_custom_object(
                METRICS_GROUP, METRICS_VERSION, "pods").get("items", [])
        usage = {}
        for item in items:
            meta = item["metadata"]
            total = sum(parse_cpu(c["usage"]["cpu"]) for c in item.get("containers", []))
            usage[(meta["namespace"], meta["name"])] = total
        return usage

    def collect_cpu(self, pods):
        """Read CPU several times, spread over the watch period.
        A missing reading is stored as None, and the decision layer keeps such pods."""
        for i in range(self.s.readings):
            try:
                usage = self.read_cpu_once()
            except Exception:              # metrics-server not ready or not installed
                usage = {}
            for pod in pods:
                pod.cpu_readings.append(usage.get(pod.key))
            if i < self.s.readings - 1:
                self.sleep(self.s.interval_seconds)
        return pods

    def collect(self):
        pods = self.list_pods()
        pvcs = self.list_pvcs()
        if self.s.rules.startswith("extended"):   # the base-paper pattern does not look at activity
            self.collect_cpu(pods)
        return pods, pvcs

"""The test set (Methodology Section 3.3) and its answer sheet.

The correct answer for every resource is fixed here by HOW the resource is
built ("needed" = still in use by design), not by the rules of the tool, so the
tool can be right or wrong.

  expected result = "remove"  if the resource is not needed and is older than the time limit
                    "keep"    otherwise
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional

AGE_LABEL = "cleanup-test/age-days"
CASE_LABEL = "cleanup-test/case"
PROTECT_LABEL = "cleanup/do-not-delete"
IMAGE = "busybox:1.36"
AGES = (1, 5, 10, 20)
TIME_LIMITS = (3, 7, 14)

# Container commands
IDLE = "sleep 100000000"
BUSY = "while true; do :; done"
INTERVAL = ("while true; do end=$(( $(date +%s) + 30 )); "
            "while [ $(date +%s) -lt $end ]; do :; done; sleep 270; done")   # busy 30 s every 5 min
SLOW_INTERVAL = ("while true; do end=$(( $(date +%s) + 30 )); "
                 "while [ $(date +%s) -lt $end ]; do :; done; sleep 1170; done")  # busy 30 s every 20 min
CRASH = "echo starting; sleep 2; echo error; exit 1"          # fails straight away
WEB = "mkdir -p /www && echo ok > /www/index.html && httpd -f -p 8080 -h /www"   # quiet web server


@dataclass
class Resource:
    kind: str                 # "pod" or "pvc"
    name: str
    case: str
    case_type: str            # "clear" or "hard"
    age_days: int
    needed: bool              # True = still in use by design (correct answer: keep)
    modes: str = "all"        # "all", or "delete" when the case only applies in delete mode
    note: str = ""

    def expected(self, time_limit):
        return "remove" if (not self.needed and self.age_days > time_limit) else "keep"


@dataclass
class TestSet:
    namespace: str
    storage_class: Optional[str] = None
    objects: List[dict] = field(default_factory=list)          # manifests created first
    scale_after: Dict[str, int] = field(default_factory=dict)  # statefulset -> replicas after start
    scale_deployments_after: Dict[str, int] = field(default_factory=dict)  # deployment -> replicas after start
    delete_after: List[str] = field(default_factory=list)       # statefulsets deleted after start (PVCs stay)
    may_fail: List[str] = field(default_factory=list)           # pods that are expected to end in Failed
    resources: List[Resource] = field(default_factory=list)     # the answer sheet


# ---------------------------------------------------------------- manifests
def _labels(age, case, extra=None):
    labels = {AGE_LABEL: str(age), CASE_LABEL: case}
    labels.update(extra or {})
    return labels


def pod_manifest(name, ns, age, case, command, cpu="50m", pvc=None, extra_labels=None, colocate=None,
                 restart="Always"):
    container = {"name": "main", "image": IMAGE, "command": ["sh", "-c", command],
                 "resources": {"requests": {"cpu": "5m", "memory": "8Mi"},
                               "limits": {"cpu": cpu, "memory": "32Mi"}}}
    spec = {"containers": [container], "terminationGracePeriodSeconds": 5, "restartPolicy": restart}
    labels = _labels(age, case, extra_labels)
    if pvc:
        container["volumeMounts"] = [{"name": "data", "mountPath": "/data"}]
        spec["volumes"] = [{"name": "data", "persistentVolumeClaim": {"claimName": pvc}}]
    if colocate:   # pods sharing one ReadWriteOnce disk must run on the same node
        labels["cleanup-test/group"] = colocate
        spec["affinity"] = {"podAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [{
            "labelSelector": {"matchLabels": {"cleanup-test/group": colocate}},
            "topologyKey": "kubernetes.io/hostname"}]}}
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": ns, "labels": labels}, "spec": spec}


def pvc_manifest(name, ns, age, case, storage_class=None, extra_labels=None):
    spec = {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}
    if storage_class:
        spec["storageClassName"] = storage_class
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(age, case, extra_labels)},
            "spec": spec}


def statefulset_manifest(name, ns, age, case, replicas, storage_class=None):
    tmpl_spec = {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}
    if storage_class:
        tmpl_spec["storageClassName"] = storage_class
    return {"apiVersion": "apps/v1", "kind": "StatefulSet",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(age, case)},
            "spec": {"serviceName": name, "replicas": replicas,
                     "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": _labels(age, case, {"app": name})},
                                  "spec": {"terminationGracePeriodSeconds": 5, "containers": [{
                                      "name": "main", "image": IMAGE, "command": ["sh", "-c", IDLE],
                                      "resources": {"requests": {"cpu": "5m", "memory": "8Mi"},
                                                    "limits": {"cpu": "20m", "memory": "32Mi"}},
                                      "volumeMounts": [{"name": "data", "mountPath": "/data"}]}]}},
                     "volumeClaimTemplates": [{"metadata": {"name": "data", "labels": _labels(age, case)},
                                               "spec": tmpl_spec}]}}


def job_manifest(name, ns, age, case, pvc):
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(age, case)},
            "spec": {"backoffLimit": 0, "template": {
                "metadata": {"labels": _labels(age, case)},
                "spec": {"restartPolicy": "Never", "containers": [{
                    "name": "main", "image": IMAGE, "command": ["sh", "-c", "date > /data/last-run"],
                    "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
                    "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": pvc}}]}}}}


def service_manifest(name, ns, age, case, app_label):
    return {"apiVersion": "v1", "kind": "Service",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(age, case)},
            "spec": {"selector": {"app": app_label}, "ports": [{"port": 80, "targetPort": 8080}]}}


def deployment_manifest(name, ns, age, case, pvc, replicas=1):
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(age, case)},
            "spec": {"replicas": replicas, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": _labels(age, case, {"app": name})},
                                  "spec": {"terminationGracePeriodSeconds": 5, "containers": [{
                                      "name": "main", "image": IMAGE, "command": ["sh", "-c", IDLE],
                                      "resources": {"requests": {"cpu": "5m", "memory": "8Mi"},
                                                    "limits": {"cpu": "20m", "memory": "32Mi"}},
                                      "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
                                      "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": pvc}}]}}}}


def late_arrival_manifest(ns):
    """Pod created by the pre-delete hook: it starts using late-pvc just before removal."""
    return pod_manifest("late-arrival", ns, 0, "late-arrival", IDLE, cpu="20m", pvc="late-pvc")


# ---------------------------------------------------------------- the test set
def build_test_set(ns="cleanup-test", storage_class=None):
    t = TestSet(namespace=ns, storage_class=storage_class)
    add, res = t.objects.append, t.resources.append
    sc = storage_class

    # ---- clear cases: one of each kind at every age (1, 5, 10, 20 days)
    for a in AGES:
        add(pod_manifest(f"busy-a{a}", ns, a, "active-pod", BUSY))
        res(Resource("pod", f"busy-a{a}", "active-pod", "clear", a, True))

        add(pod_manifest(f"idle-a{a}", ns, a, "leftover-pod", IDLE))
        res(Resource("pod", f"idle-a{a}", "leftover-pod", "clear", a, False))

        add(pvc_manifest(f"inuse-a{a}", ns, a, "pvc-in-use", sc))
        add(pod_manifest(f"inuse-user-a{a}", ns, a, "pvc-in-use", BUSY, pvc=f"inuse-a{a}"))
        res(Resource("pvc", f"inuse-a{a}", "pvc-in-use", "clear", a, True))
        res(Resource("pod", f"inuse-user-a{a}", "pvc-in-use", "clear", a, True))

        add(pvc_manifest(f"orphan-a{a}", ns, a, "orphan-pvc", sc))
        res(Resource("pvc", f"orphan-a{a}", "orphan-pvc", "clear", a, False))

    # ---- hard cases (Methodology Table 1); old (20 days) unless stated
    old = 20
    # 1. old pod with light but real use
    add(pod_manifest("light-use", ns, old, "light-use", BUSY, cpu="15m"))
    res(Resource("pod", "light-use", "light-use", "hard", old, True, note="about 15m CPU"))

    # 2. pod that works only at intervals
    add(pod_manifest("interval-worker", ns, old, "interval-worker", INTERVAL, cpu="100m"))
    res(Resource("pod", "interval-worker", "interval-worker", "hard", old, True,
                 note="busy 30 s every 5 min"))

    # 3. idle pod in a protected area
    add(pod_manifest("protected-idle", ns, old, "protected", IDLE, extra_labels={PROTECT_LABEL: "true"}))
    res(Resource("pod", "protected-idle", "protected", "hard", old, True))

    # 4. resource that starts being used just before removal (pre-delete hook adds a pod)
    add(pvc_manifest("late-pvc", ns, old, "late-arrival", sc))
    res(Resource("pvc", "late-pvc", "late-arrival", "hard", old, True, modes="delete",
                 note="a pod starts using it just before removal; delete mode only"))

    # 5. PVC of an application that is scaled to zero (app still exists, switched off)
    add(statefulset_manifest("app-off", ns, old, "scaled-to-zero", 1, sc))
    t.scale_after["app-off"] = 0
    res(Resource("pvc", "data-app-off-0", "scaled-to-zero", "hard", old, True))

    # 6. PVC used by a job that runs only sometimes (job finished, PVC kept for next run)
    add(pvc_manifest("job-data", ns, old, "occasional-job", sc))
    add(job_manifest("occasional-job", ns, old, "occasional-job", "job-data"))
    res(Resource("pvc", "job-data", "occasional-job", "hard", old, True))

    # 7. new PVC waiting for its application
    add(pvc_manifest("waiting-pvc", ns, 1, "new-pvc-waiting", sc))
    res(Resource("pvc", "waiting-pvc", "new-pvc-waiting", "hard", 1, True))

    # 8. leftover pod sharing a PVC with an active pod
    add(pvc_manifest("shared-data", ns, old, "shared-pvc", sc))
    add(pod_manifest("shared-active", ns, old, "shared-pvc", BUSY, pvc="shared-data", colocate="shared"))
    add(pod_manifest("shared-leftover", ns, old, "shared-pvc", IDLE, pvc="shared-data", colocate="shared"))
    res(Resource("pvc", "shared-data", "shared-pvc", "hard", old, True))
    res(Resource("pod", "shared-active", "shared-pvc", "hard", old, True))
    res(Resource("pod", "shared-leftover", "shared-pvc", "hard", old, False))

    # 9. leftover pod with its own PVC (remove both, pod first)
    add(pvc_manifest("own-data", ns, old, "leftover-with-pvc", sc))
    add(pod_manifest("own-leftover", ns, old, "leftover-with-pvc", IDLE, pvc="own-data"))
    res(Resource("pvc", "own-data", "leftover-with-pvc", "hard", old, False))
    res(Resource("pod", "own-leftover", "leftover-with-pvc", "hard", old, False))

    # 10. PVC left after a StatefulSet is scaled down (Gu et al., 2023)
    add(statefulset_manifest("app-down", ns, old, "statefulset-scale-down", 2, sc))
    t.scale_after["app-down"] = 1
    res(Resource("pvc", "data-app-down-1", "statefulset-scale-down", "hard", old, False))
    res(Resource("pvc", "data-app-down-0", "statefulset-scale-down", "hard", old, True))
    res(Resource("pod", "app-down-0", "statefulset-scale-down", "hard", old, True,
                 note="owned by the StatefulSet"))

    # ---- additional hard cases (11-15)
    # 11. old pod that crashed and stopped (Failed): a real leftover
    add(pod_manifest("crashed-pod", ns, old, "crashed-pod", CRASH, restart="Never"))
    t.may_fail.append("crashed-pod")
    res(Resource("pod", "crashed-pod", "crashed-pod", "hard", old, False, note="status Failed"))

    # 12. pod that works less often than the watch period (30 s every 20 min)
    add(pod_manifest("slow-worker", ns, old, "slow-interval", SLOW_INTERVAL, cpu="100m"))
    res(Resource("pod", "slow-worker", "slow-interval", "hard", old, True, note="busy 30 s every 20 min"))

    # 13. quiet web server behind a Service: low CPU but needed to answer requests
    add(pod_manifest("quiet-web", ns, old, "quiet-web-server", WEB, extra_labels={"app": "quiet-web"}))
    add(service_manifest("quiet-web", ns, old, "quiet-web-server", "quiet-web"))
    res(Resource("pod", "quiet-web", "quiet-web-server", "hard", old, True, note="selected by a Service"))

    # 14. StatefulSet deleted completely: Kubernetes keeps its PVC by default (Retain)
    add(statefulset_manifest("app-gone", ns, old, "statefulset-deleted", 1, sc))
    t.delete_after.append("app-gone")
    res(Resource("pvc", "data-app-gone-0", "statefulset-deleted", "hard", old, False,
                 note="left after the StatefulSet was deleted"))

    # 15. storage of a Deployment scaled to zero (paused application)
    add(pvc_manifest("deploy-data", ns, old, "deployment-scaled-to-zero", sc))
    add(deployment_manifest("web-off", ns, old, "deployment-scaled-to-zero", "deploy-data"))
    t.scale_deployments_after["web-off"] = 0
    res(Resource("pvc", "deploy-data", "deployment-scaled-to-zero", "hard", old, True))
    return t


ANSWER_COLUMNS = ["kind", "name", "case", "case_type", "age_days", "needed", "modes",
                  "expected_3", "expected_7", "expected_14", "note"]


def answer_rows(test_set):
    rows = []
    for r in test_set.resources:
        row = {"kind": r.kind, "name": r.name, "case": r.case, "case_type": r.case_type,
               "age_days": r.age_days, "needed": r.needed, "modes": r.modes, "note": r.note}
        for lim in TIME_LIMITS:
            row[f"expected_{lim}"] = r.expected(lim)
        rows.append(row)
    return rows

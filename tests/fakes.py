"""In-memory fake cluster, built from the real Kubernetes client model classes."""
import uuid
from datetime import datetime, timedelta, timezone

from kubernetes import client


class NotFound(Exception):
    status = 404


def make_pod(name, ns="cleanup-test", age_days=10, phase="Running", pvcs=(), labels=None, owner=False):
    labels = dict(labels or {})
    labels.setdefault("cleanup-test/age-days", str(age_days))
    owners = [client.V1OwnerReference(api_version="apps/v1", kind="ReplicaSet", name="rs", uid="x")] if owner else None
    vols = [client.V1Volume(name=f"v{i}", persistent_volume_claim=client.V1PersistentVolumeClaimVolumeSource(claim_name=c))
            for i, c in enumerate(pvcs)]
    return client.V1Pod(
        metadata=client.V1ObjectMeta(name=name, namespace=ns, uid=str(uuid.uuid4()), labels=labels,
                                     owner_references=owners,
                                     creation_timestamp=datetime.now(timezone.utc) - timedelta(minutes=5)),
        spec=client.V1PodSpec(containers=[client.V1Container(name="c", image="busybox")], volumes=vols),
        status=client.V1PodStatus(phase=phase))


def make_pvc(name, ns="cleanup-test", age_days=10, labels=None):
    labels = dict(labels or {})
    labels.setdefault("cleanup-test/age-days", str(age_days))
    return client.V1PersistentVolumeClaim(
        metadata=client.V1ObjectMeta(name=name, namespace=ns, uid=str(uuid.uuid4()), labels=labels,
                                     creation_timestamp=datetime.now(timezone.utc) - timedelta(minutes=5)),
        spec=client.V1PersistentVolumeClaimSpec(access_modes=["ReadWriteOnce"]))


class FakeCore:
    def __init__(self, pods=(), pvcs=()):
        self.pods = {(p.metadata.namespace, p.metadata.name): p for p in pods}
        self.pvcs = {(c.metadata.namespace, c.metadata.name): c for c in pvcs}
        self.calls = []                 # order of delete calls
        self.on_read = {}               # hook: key -> function run when the object is read again

    def _items(self, store, ns=None):
        return type("L", (), {"items": [o for (n, _), o in store.items() if ns is None or n == ns]})()

    def list_pod_for_all_namespaces(self):
        return self._items(self.pods)

    def list_namespaced_pod(self, ns):
        return self._items(self.pods, ns)

    def list_persistent_volume_claim_for_all_namespaces(self):
        return self._items(self.pvcs)

    def list_namespaced_persistent_volume_claim(self, ns):
        return self._items(self.pvcs, ns)

    def read_namespaced_pod(self, name, ns):
        hook = self.on_read.pop(("pod", ns, name), None)
        if hook:
            hook()
        if (ns, name) not in self.pods:
            raise NotFound()
        return self.pods[(ns, name)]

    def read_namespaced_persistent_volume_claim(self, name, ns):
        hook = self.on_read.pop(("pvc", ns, name), None)
        if hook:
            hook()
        if (ns, name) not in self.pvcs:
            raise NotFound()
        return self.pvcs[(ns, name)]

    def delete_namespaced_pod(self, name, ns, body=None):
        self.calls.append(("pod", name, body.preconditions.uid if body else None))
        del self.pods[(ns, name)]

    def delete_namespaced_persistent_volume_claim(self, name, ns, body=None):
        self.calls.append(("pvc", name, body.preconditions.uid if body else None))
        del self.pvcs[(ns, name)]


class FakeMetrics:
    """cpu: {pod_name: millicores or list of values (one per reading)}; missing pod = no reading."""

    def __init__(self, cpu, ns="cleanup-test"):
        self.cpu, self.ns, self.calls = cpu, ns, 0

    def _value(self, v):
        if isinstance(v, list):
            return v[min(self.calls, len(v) - 1)]
        return v

    def _items(self):
        items = []
        for name, v in self.cpu.items():
            val = self._value(v)
            if val is None:
                continue
            items.append({"metadata": {"namespace": self.ns, "name": name},
                          "containers": [{"name": "c", "usage": {"cpu": f"{int(val * 1e6)}n"}}]})
        self.calls += 1
        return {"items": items}

    def list_cluster_custom_object(self, group, version, plural):
        return self._items()

    def list_namespaced_custom_object(self, group, version, ns, plural):
        return self._items()

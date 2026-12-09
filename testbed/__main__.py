"""Test resource script (Methodology Step 4).

    python -m testbed create --context kind-cleanup-test            # build the test set + answers.csv
    python -m testbed late-arrival --context kind-cleanup-test      # used as the pre-delete hook
    python -m testbed reset --context kind-cleanup-test             # delete the test namespace
"""
import argparse
import csv
import sys
import time

from .cases import ANSWER_COLUMNS, answer_rows, build_test_set, late_arrival_manifest


def connect(context):
    from kubernetes import client, config
    config.load_kube_config(context=context)
    return client.ApiClient(), client.CoreV1Api(), client.AppsV1Api()


def _status(e):
    return getattr(e, "status", None)


def delete_namespace(core, ns, timeout=300):
    try:
        core.delete_namespace(ns)
    except Exception as e:
        if _status(e) != 404:
            raise
        return
    print(f"Deleting namespace {ns} ...", flush=True)
    end = time.time() + timeout
    while time.time() < end:
        try:
            core.read_namespace(ns)
        except Exception as e:
            if _status(e) == 404:
                return
            raise
        time.sleep(3)
    sys.exit(f"Namespace {ns} was not deleted within {timeout}s")


def wait_until(check, what, timeout=600, every=5):
    end = time.time() + timeout
    while time.time() < end:
        ok, detail = check()
        if ok:
            return
        print(f"  waiting for {what}: {detail}", flush=True)
        time.sleep(every)
    sys.exit(f"Timed out waiting for {what}")


def all_started(core, apps, ns, statefulsets, may_fail=()):
    def check():
        pods = core.list_namespaced_pod(ns).items
        not_ready = [p.metadata.name for p in pods
                     if (p.status.phase or "") not in ("Running", "Succeeded")
                     and not (p.metadata.name in may_fail and p.status.phase == "Failed")]
        sts_bad = []
        for name in statefulsets:
            s = apps.read_namespaced_stateful_set(name, ns)
            if (s.status.ready_replicas or 0) != s.spec.replicas:
                sts_bad.append(name)
        return (not not_ready and not sts_bad and pods), f"{len(not_ready)} pods starting {sts_bad or ''}"
    return check


def create(args):
    from kubernetes import utils
    api, core, apps = connect(args.context)
    ts = build_test_set(args.namespace, args.storage_class)

    exists = True
    try:
        core.read_namespace(args.namespace)
    except Exception as e:
        if _status(e) != 404:
            raise
        exists = False
    if exists:
        if not args.reset:
            sys.exit(f"Namespace {args.namespace} already exists. Use --reset to delete and rebuild it.")
        delete_namespace(core, args.namespace)
    core.create_namespace({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": args.namespace}})

    print(f"Creating {len(ts.objects)} objects in {args.namespace} ...", flush=True)
    for obj in ts.objects:
        utils.create_from_dict(api, obj, namespace=args.namespace)

    wait_until(all_started(core, apps, args.namespace, list(ts.scale_after) + list(ts.delete_after),
                           ts.may_fail), "pods to start")

    for name, replicas in ts.scale_after.items():
        print(f"Scaling StatefulSet {name} to {replicas} ...", flush=True)
        apps.patch_namespaced_stateful_set_scale(name, args.namespace, {"spec": {"replicas": replicas}})

    for name, replicas in ts.scale_deployments_after.items():
        print(f"Scaling Deployment {name} to {replicas} ...", flush=True)
        apps.patch_namespaced_deployment_scale(name, args.namespace, {"spec": {"replicas": replicas}})

    for name in ts.delete_after:
        print(f"Deleting StatefulSet {name} (its PVC is kept by Kubernetes) ...", flush=True)
        apps.delete_namespaced_stateful_set(name, args.namespace)

    expected_pods = dict(ts.scale_after)
    expected_pods.update(ts.scale_deployments_after)
    expected_pods.update({n: 0 for n in ts.delete_after})

    def scaled():
        bad = [n for n, r in expected_pods.items()
               if len(core.list_namespaced_pod(args.namespace, label_selector=f"app={n}").items) != r]
        return not bad, f"{bad}"
    wait_until(scaled, "apps to scale down")

    rows = answer_rows(ts)
    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ANSWER_COLUMNS)
        w.writeheader()
        w.writerows(rows)

    clear = sum(r["case_type"] == "clear" for r in rows)
    print(f"Done. {len(rows)} resources in the answer sheet ({clear} clear, {len(rows) - clear} hard).")
    print(f"Answer sheet: {args.out}")
    print("Wait about 1 minute for CPU readings before running the tool (check: kubectl top pods -n "
          f"{args.namespace}).")


def late_arrival(args):
    _, core, _ = connect(args.context)
    core.create_namespaced_pod(args.namespace, late_arrival_manifest(args.namespace))
    print("late-arrival pod created (now uses late-pvc)")


def reset(args):
    _, core, _ = connect(args.context)
    delete_namespace(core, args.namespace)
    print(f"Namespace {args.namespace} deleted")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="testbed", description="Create the test resources and the answer sheet.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("create", "late-arrival", "reset"):
        p = sub.add_parser(name)
        p.add_argument("--context", help="kubectl context (local, EKS or AKS cluster)")
        p.add_argument("--namespace", default="cleanup-test")
        if name == "create":
            p.add_argument("--storage-class", help="storage class for PVCs (default: the cluster default)")
            p.add_argument("--out", default="answers.csv", help="answer sheet file")
            p.add_argument("--reset", action="store_true", help="delete and rebuild the namespace if it exists")
    args = ap.parse_args(argv)
    {"create": create, "late-arrival": late_arrival, "reset": reset}[args.cmd](args)


if __name__ == "__main__":
    main()

"""Command-line entry point: runs the five layers in order.

    python -m cleanup_tool --settings settings.yaml --context kind-cleanup-test
"""
import argparse
import dataclasses
import sys
import time
import uuid

from .action import Actor
from .collector import Collector
from .config import connect, load_settings
from .decision import decide
from .output import summary, write_log


def run(core, metrics, settings, sleep=time.sleep, apps=None, batch=None):
    start = time.monotonic()
    collector = Collector(core, metrics, settings, sleep=sleep, apps_api=apps, batch_api=batch)   # Layer 2
    pods, pvcs = collector.collect()
    workloads = collector.list_workloads() if settings.rules == "extended" else None
    pod_d, pvc_d = decide(pods, pvcs, settings, workloads)               # Layer 3
    Actor(core, collector, settings, sleep=sleep).apply(pod_d, pvc_d)    # Layer 4
    decisions = pod_d + pvc_d
    run_id = uuid.uuid4().hex[:8]
    path = write_log(decisions, settings, run_id)                        # Layer 5
    return decisions, summary(decisions, settings, time.monotonic() - start), path


def run_many_limits(core, metrics, settings, limits, sleep=time.sleep, apps=None, batch=None):
    """Test-only: watch CPU once, then decide for several time limits.

    The CPU readings and workloads do not depend on the time limit, so one watch period serves
    every limit. Each limit gets its own run_id in the decision log, exactly as a separate run would.
    """
    if settings.mode != "test-only":
        raise ValueError("several time limits in one run are only allowed in test-only mode")
    start = time.monotonic()
    collector = Collector(core, metrics, settings, sleep=sleep, apps_api=apps, batch_api=batch)
    pods, pvcs = collector.collect()
    workloads = collector.list_workloads() if settings.rules == "extended" else None
    out = []
    for limit in limits:
        s = dataclasses.replace(settings, time_limit_days=limit)
        pod_d, pvc_d = decide(pods, pvcs, s, workloads)
        Actor(core, collector, s, sleep=sleep).apply(pod_d, pvc_d)
        decisions = pod_d + pvc_d
        run_id = uuid.uuid4().hex[:8]
        path = write_log(decisions, s, run_id)
        out.append((run_id, decisions, summary(decisions, s, time.monotonic() - start), path))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cleanup_tool",
                                 description="Find and safely remove idle pods and orphaned PVCs.")
    ap.add_argument("--settings", required=True, help="path to the settings YAML file")
    ap.add_argument("--context", help="kubectl context to use (local, EKS or AKS cluster)")
    ap.add_argument("--mode", choices=["test-only", "delete"], help="overrides the mode in the settings file")
    ap.add_argument("--time-limit", type=int, dest="time_limit_days", help="overrides time_limit_days (3, 7 or 14)")
    ap.add_argument("--cluster-name", dest="cluster_name", help="name written to the log, e.g. eks or aks")
    ap.add_argument("--rules", choices=["extended", "extended-v1", "pattern"],
                    help="extended = this tool (v2); extended-v1 = without the workload check; "
                         "pattern = base-paper Garbage Collection baseline")
    ap.add_argument("--pre-delete-hook", dest="pre_delete_hook", help="experiment only: command run before deleting")
    ap.add_argument("--log-file", dest="log_file", help="overrides the decision log file")
    ap.add_argument("--time-limits", type=int, nargs="+", dest="time_limits",
                    help="test-only: watch CPU once and decide for each of these time limits (e.g. 3 7 14)")
    args = ap.parse_args(argv)

    settings = load_settings(args.settings, mode=args.mode, time_limit_days=args.time_limit_days,
                             cluster_name=args.cluster_name, rules=args.rules,
                             pre_delete_hook=args.pre_delete_hook, log_file=args.log_file)                          # Layer 1
    if settings.mode == "delete":
        print("WARNING: delete mode - marked resources will be removed.", file=sys.stderr)
    if args.time_limits and settings.mode != "test-only":
        sys.exit("--time-limits can only be used in test-only mode")
    core, metrics = connect(args.context)
    from kubernetes import client
    if args.time_limits:
        for run_id, _, text, path in run_many_limits(core, metrics, settings, args.time_limits,
                                                     apps=client.AppsV1Api(), batch=client.BatchV1Api()):
            print(text)
            print(f"Run ID: {run_id}")
        print(f"Decision log: {path}")
        return
    _, text, path = run(core, metrics, settings, apps=client.AppsV1Api(), batch=client.BatchV1Api())
    print(text)
    print(f"Decision log: {path}")


if __name__ == "__main__":
    main()

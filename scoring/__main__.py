"""Results script.

  # score the latest run in the decision log against the answer sheet
  python -m scoring score --log decision_log.csv --answers answers.csv

  # delete mode: also check the real cluster (run straight after the cleanup run)
  python -m scoring score --verify --context kind-cleanup-test

  # Kubernetes built-in garbage collection baseline: record what Kubernetes removed by itself
  python -m scoring observe --context kind-cleanup-test --cluster-name local --time-limit 7
"""
import argparse
import sys
import uuid
from datetime import datetime, timezone

from cleanup_tool.output import COLUMNS as LOG_COLUMNS

from .score import (GROUPS, RESULT_COLUMNS, append_csv, extra_removals, read_csv, runs_in_log,
                    score_run, verify_against_cluster)

DETAIL_COLUMNS = ["run_id", "kind", "name", "case", "case_type", "expected", "predicted", "result",
                  "outcome", "rule", "reason"]


def connect(context):
    from kubernetes import client, config
    config.load_kube_config(context=context)
    return client.CoreV1Api()


def exists_checker(core, ns):
    """Return still_exists(kind, name). A pod or PVC that is being deleted counts as gone."""
    pods = {p.metadata.name: p for p in core.list_namespaced_pod(ns).items}
    pvcs = {p.metadata.name: p for p in core.list_namespaced_persistent_volume_claim(ns).items}

    def still_exists(kind, name):
        obj = (pods if kind == "pod" else pvcs).get(name)
        return obj is not None and obj.metadata.deletion_timestamp is None
    return still_exists


def fmt(v):
    return "-" if v is None else f"{v:.2f}"


def print_summary(summaries, detail):
    s = summaries[0]
    print(f"\nRun {s['run_id']} | {s['cluster']} | rules={s['rules']} | mode={s['mode']} | "
          f"time limit={s['time_limit_days']} days")
    print(f"{'group':6} {'n':>3} {'TP':>3} {'FP':>3} {'FN':>3} {'TN':>3}  precision recall  FPR   FNR  errors")
    for r in summaries:
        print(f"{r['group']:6} {r['resources']:>3} {r['TP']:>3} {r['FP']:>3} {r['FN']:>3} {r['TN']:>3}  "
              f"{fmt(r['precision']):>9} {fmt(r['recall']):>6} {fmt(r['fpr']):>5} {fmt(r['fnr']):>5} {r['errors']:>6}")
    mistakes = [d for d in detail if d["result"] in ("FP", "FN")]
    if mistakes:
        print("Mistakes:")
        for d in mistakes:
            label = "removed but needed" if d["result"] == "FP" else "left behind"
            print(f"  [{d['result']}] {d['kind']} {d['name']} ({d['case']}) - {label}; rule={d['rule'] or '-'}")
    else:
        print("No mistakes.")


def cmd_score(args):
    runs = runs_in_log(read_csv(args.log))
    answers = read_csv(args.answers)
    if not runs:
        sys.exit("The decision log is empty.")
    if args.run_id:
        ids = [args.run_id]
    elif args.all:
        ids = list(runs)
    else:
        ids = [list(runs)[-1]]
    failed = False
    for rid in ids:
        if rid not in runs:
            sys.exit(f"Run {rid} is not in {args.log}")
        summaries, detail = score_run(runs[rid], answers)
        print_summary(summaries, detail)
        for r in extra_removals(runs[rid], answers):
            print(f"  WARNING: {r['kind']} {r['name']} was removed but is not on the answer sheet")
        if args.verify:
            problems = verify_against_cluster(detail, summaries[0]["mode"],
                                              exists_checker(connect(args.context), args.namespace))
            if summaries[0]["mode"] != "delete":
                print("Cluster check skipped (test-only run removes nothing).")
            elif problems:
                failed = True
                print("Cluster check FAILED:")
                for p in problems:
                    print("  " + p)
            else:
                print("Cluster check passed: the cluster matches the decision log.")
        append_csv(args.results, summaries, RESULT_COLUMNS)
        append_csv(args.details, detail, DETAIL_COLUMNS)
    print(f"\nSaved to {args.results} and {args.details}")
    if failed:
        sys.exit(1)


def cmd_observe(args):
    """Kubernetes built-in GC baseline: no cleaner runs. Anything Kubernetes removed by itself is
    logged as 'removed', everything still there as 'kept', so it can be scored like any cleaner."""
    answers = read_csv(args.answers)
    still_exists = exists_checker(connect(args.context), args.namespace)
    run_id = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    for a in answers:
        gone = not still_exists(a["kind"], a["name"])
        rows.append({"run_id": run_id, "timestamp": now, "cluster": args.cluster_name, "rules": "k8s-gc",
                     "mode": "observe", "time_limit_days": args.time_limit, "kind": a["kind"],
                     "namespace": args.namespace, "name": a["name"], "age_days": a["age_days"],
                     "rule": "k8s-gc", "outcome": "removed" if gone else "kept",
                     "reason": "removed by Kubernetes" if gone else "still in the cluster",
                     "cpu_readings_m": "", "duration_ms": 0, "error": ""})
    append_csv(args.log, rows, LOG_COLUMNS)
    print(f"Recorded Kubernetes GC run {run_id}: {sum(r['outcome'] == 'removed' for r in rows)} of "
          f"{len(rows)} resources removed by Kubernetes. Score it with: python -m scoring score --run-id {run_id}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="scoring", description="Score cleaner runs against the answer sheet.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("score", "observe"):
        p = sub.add_parser(name)
        p.add_argument("--log", default="decision_log.csv")
        p.add_argument("--answers", default="answers.csv")
        p.add_argument("--context", help="kubectl context")
        p.add_argument("--namespace", default="cleanup-test")
    s = sub.choices["score"]
    s.add_argument("--run-id", help="score this run (default: the latest run)")
    s.add_argument("--all", action="store_true", help="score every run in the log")
    s.add_argument("--verify", action="store_true", help="delete mode: compare the log with the real cluster")
    s.add_argument("--results", default="results.csv")
    s.add_argument("--details", default="results_detail.csv")
    o = sub.choices["observe"]
    o.add_argument("--cluster-name", default="local")
    o.add_argument("--time-limit", type=int, default=7)
    args = ap.parse_args(argv)
    {"score": cmd_score, "observe": cmd_observe}[args.cmd](args)


if __name__ == "__main__":
    main()

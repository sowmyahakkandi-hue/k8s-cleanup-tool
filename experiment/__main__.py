"""Experiment runner (Methodology Step 5): runs every cleaner, time limit and repeat in one go.

  # local check, test-only (nothing deleted; one test set is reused for every run)
  python -m experiment --context kind-cleanup-test --cluster-name local --repeats 1

  # final runs on a cloud cluster, delete mode (test set rebuilt before every run)
  python -m experiment --context <eks-context> --cluster-name eks --mode delete --repeats 3

Each run: (rebuild test set) -> wait for CPU readings -> run the cleaner -> score it.
Outputs: decision_log.csv, results.csv, results_detail.csv and experiment_runs.csv.
"""
import argparse
import csv
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

CLEANERS = ("k8s-gc", "pattern", "extended")
ALL_CLEANERS = CLEANERS + ("extended-v1",)
RUN_COLUMNS = ["started", "cluster", "cleaner", "mode", "time_limit_days", "repeat", "run_id",
               "run_seconds", "exit_code"]


def py(*args):
    return [sys.executable, "-m", *args]


def ctx(args):
    return ["--context", args.context] if args.context else []


def step(cmd, check=True):
    print("\n>>> " + " ".join(cmd[2:]), flush=True)
    code = subprocess.run(cmd).returncode
    if check and code != 0:
        sys.exit(f"Step failed (exit {code}): {' '.join(cmd[2:])}")
    return code


def build_test_set(args):
    cmd = py("testbed", "create", "--reset", "--namespace", args.namespace, "--out", args.answers, *ctx(args))
    if args.storage_class:
        cmd += ["--storage-class", args.storage_class]
    step(cmd)


def wait_for_cpu_readings(args, timeout=420):
    """Wait until metrics-server reports CPU for every running pod in the test namespace."""
    from kubernetes import client, config
    config.load_kube_config(context=args.context)
    core, custom = client.CoreV1Api(), client.CustomObjectsApi()
    end = time.time() + timeout
    while time.time() < end:
        running = {p.metadata.name for p in core.list_namespaced_pod(args.namespace).items
                   if p.status.phase == "Running"}
        try:
            items = custom.list_namespaced_custom_object("metrics.k8s.io", "v1beta1", args.namespace, "pods")["items"]
            have = {i["metadata"]["name"] for i in items}
        except Exception:
            have = set()
        missing = running - have
        if running and not missing:
            print(f"CPU readings available for all {len(running)} running pods.", flush=True)
            return
        print(f"  waiting for CPU readings: {len(missing)} of {len(running)} pods missing", flush=True)
        time.sleep(15)
    print("WARNING: some pods still have no CPU readings; the tool will keep them (unsure = keep).")


def latest_run_id(log):
    if not os.path.exists(log):
        return ""
    with open(log, newline="") as f:
        rows = list(csv.DictReader(f))
    return rows[-1]["run_id"] if rows else ""


def record(args, row):
    new = not os.path.exists(args.runs_file) or os.path.getsize(args.runs_file) == 0
    with open(args.runs_file, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RUN_COLUMNS)
        if new:
            w.writeheader()
        w.writerow(row)


def new_run_ids(log, before_count):
    if not os.path.exists(log):
        return []
    with open(log, newline="") as f:
        rows = list(csv.DictReader(f))
    ids = []
    for r in rows[before_count:]:
        if r["run_id"] not in ids:
            ids.append(r["run_id"])
    return ids


def log_rows(log):
    if not os.path.exists(log):
        return 0
    with open(log, newline="") as f:
        return sum(1 for _ in csv.DictReader(f))


def score(args, run_id):
    cmd = py("scoring", "score", "--run-id", run_id, "--log", args.log, "--answers", args.answers,
             "--namespace", args.namespace, *ctx(args))
    if args.mode == "delete":
        cmd.append("--verify")
    step(cmd, check=False)


def run_all_limits_once(args, cleaner, repeat):
    """Test-only fast path: one pass covers every time limit.

    extended: one CPU watch, decisions for each limit. k8s-gc: one wait, observed for each limit.
    pattern: no watch, so each limit is simply run (seconds each).
    """
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    before = log_rows(args.log)
    t0 = time.time()
    code = 0
    if cleaner == "extended":
        code = step(py("cleanup_tool", "--settings", args.settings, "--rules", "extended", "--mode", "test-only",
                       "--time-limits", *[str(l) for l in args.limits], "--cluster-name", args.cluster_name,
                       "--log-file", args.log, *ctx(args)), check=False)
    elif cleaner == "k8s-gc":
        print(f"\n>>> Kubernetes built-in GC: waiting {args.gc_wait}s, then recording what it removed", flush=True)
        time.sleep(args.gc_wait)
        for limit in args.limits:
            code = step(py("scoring", "observe", "--log", args.log, "--answers", args.answers, "--namespace",
                           args.namespace, "--cluster-name", args.cluster_name, "--time-limit", str(limit),
                           *ctx(args)), check=False) or code
    else:
        for limit in args.limits:
            code = step(py("cleanup_tool", "--settings", args.settings, "--rules", cleaner, "--mode", "test-only",
                           "--time-limit", str(limit), "--cluster-name", args.cluster_name, "--log-file", args.log,
                           *ctx(args)), check=False) or code
    seconds = round(time.time() - t0, 1)
    ids = new_run_ids(args.log, before)
    for limit, run_id in zip(args.limits, ids):
        record(args, {"started": started, "cluster": args.cluster_name, "cleaner": cleaner, "mode": args.mode,
                      "time_limit_days": limit, "repeat": repeat, "run_id": run_id,
                      "run_seconds": seconds if cleaner != "pattern" else round(seconds / len(args.limits), 1),
                      "exit_code": code})
        score(args, run_id)
    if len(ids) != len(args.limits):
        print(f"WARNING: expected {len(args.limits)} runs from {cleaner}, found {len(ids)}")


def run_cleaner(args, cleaner, limit, repeat):
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    before = latest_run_id(args.log)
    t0 = time.time()
    if cleaner == "k8s-gc":
        # no cleaner runs: give Kubernetes the same time as one watch period, then record what it removed
        print(f"\n>>> Kubernetes built-in GC: waiting {args.gc_wait}s, then recording what it removed", flush=True)
        time.sleep(args.gc_wait)
        code = step(py("scoring", "observe", "--log", args.log, "--answers", args.answers, "--namespace",
                       args.namespace, "--cluster-name", args.cluster_name, "--time-limit", str(limit), *ctx(args)),
                    check=False)
    else:
        cmd = py("cleanup_tool", "--settings", args.settings, "--rules", cleaner, "--mode", args.mode,
                 "--time-limit", str(limit), "--cluster-name", args.cluster_name, "--log-file", args.log, *ctx(args))
        if args.mode == "delete":
            hook = f'"{sys.executable}" -m testbed late-arrival --namespace {args.namespace}'
            if args.context:
                hook += f" --context {args.context}"
            cmd += ["--pre-delete-hook", hook]
        code = step(cmd, check=False)
    seconds = round(time.time() - t0, 1)
    run_id = latest_run_id(args.log)
    if run_id == before:
        run_id = ""
    record(args, {"started": started, "cluster": args.cluster_name, "cleaner": cleaner, "mode": args.mode,
                  "time_limit_days": limit, "repeat": repeat, "run_id": run_id, "run_seconds": seconds,
                  "exit_code": code})
    if run_id:
        score = py("scoring", "score", "--run-id", run_id, "--log", args.log, "--answers", args.answers,
                   "--namespace", args.namespace, *ctx(args))
        if args.mode == "delete":
            score.append("--verify")
        step(score, check=False)
    else:
        print(f"WARNING: {cleaner} run wrote nothing to the log (exit {code})")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="experiment", description="Run the full experiment.")
    ap.add_argument("--context", help="kubectl context")
    ap.add_argument("--cluster-name", required=True, help="local, eks or aks (written to every log)")
    ap.add_argument("--settings", default="settings.yaml")
    ap.add_argument("--mode", choices=["test-only", "delete"], default="test-only")
    ap.add_argument("--limits", type=int, nargs="+", default=[3, 7, 14])
    ap.add_argument("--cleaners", nargs="+", choices=ALL_CLEANERS, default=list(CLEANERS))
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--namespace", default="cleanup-test")
    ap.add_argument("--storage-class")
    ap.add_argument("--gc-wait", type=int, default=60, help="seconds to wait before recording the Kubernetes GC result")
    ap.add_argument("--answers", default="answers.csv")
    ap.add_argument("--log", default="decision_log.csv")
    ap.add_argument("--runs-file", default="experiment_runs.csv")
    ap.add_argument("--keep", action="store_true", help="do not delete the test namespace at the end")
    ap.add_argument("--separate-runs", action="store_true",
                    help="test-only: watch CPU separately for every time limit (slower, the old behaviour)")
    args = ap.parse_args(argv)

    total = args.repeats * len(args.limits) * len(args.cleaners)
    print(f"Experiment on {args.cluster_name}: {total} runs ({args.repeats} repeats x {len(args.limits)} "
          f"time limits x {len(args.cleaners)} cleaners), mode={args.mode}")
    n = 0
    for repeat in range(1, args.repeats + 1):
        if args.mode == "test-only":   # nothing is deleted, so one test set serves every run in this repeat
            build_test_set(args)
            wait_for_cpu_readings(args)
            if not args.separate_runs:
                for cleaner in args.cleaners:
                    n += len(args.limits)
                    print(f"\n========== Runs up to {n}/{total}: repeat {repeat}, {cleaner}, "
                          f"time limits {', '.join(map(str, args.limits))} days ==========")
                    run_all_limits_once(args, cleaner, repeat)
                continue
        for limit in args.limits:
            for cleaner in args.cleaners:
                n += 1
                print(f"\n========== Run {n}/{total}: repeat {repeat}, {cleaner}, time limit {limit} days ==========")
                if args.mode == "delete":   # every delete run starts from the same state
                    build_test_set(args)
                    wait_for_cpu_readings(args)
                run_cleaner(args, cleaner, limit, repeat)
    if not args.keep:
        step(py("testbed", "reset", "--namespace", args.namespace, *ctx(args)), check=False)
    print("\nFinished. Results: results.csv (measures), results_detail.csv (every resource), "
          f"{args.runs_file} (run times), {args.log} (decisions)")


if __name__ == "__main__":
    main()

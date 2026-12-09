"""Layer 5 - Output Layer.

Writes every decision to a CSV decision log (FR7) and prints a short summary.
"""
import csv
import os
from collections import Counter
from datetime import datetime, timezone

COLUMNS = ["run_id", "timestamp", "cluster", "rules", "mode", "time_limit_days", "kind", "namespace", "name",
           "age_days", "rule", "outcome", "reason", "cpu_readings_m", "duration_ms", "error"]


def write_log(decisions, settings, run_id, path=None):
    path = path or settings.log_file
    new_file = not os.path.exists(path) or os.path.getsize(path) == 0
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new_file:
            w.writeheader()
        for d in decisions:
            w.writerow({
                "run_id": run_id, "timestamp": now, "cluster": settings.cluster_name,
                "rules": settings.rules, "mode": settings.mode, "time_limit_days": settings.time_limit_days,
                "kind": d.kind, "namespace": d.namespace, "name": d.name, "age_days": d.age_days,
                "rule": d.rule, "outcome": d.outcome, "reason": d.reason,
                "cpu_readings_m": ";".join("" if r is None else f"{r:.3f}" for r in d.cpu_readings),
                "duration_ms": d.duration_ms, "error": d.error,
            })
    return path


def summary(decisions, settings, run_seconds):
    counts = Counter((d.kind, d.outcome) for d in decisions)
    lines = [
        f"Cluster: {settings.cluster_name} | rules: {settings.rules} | mode: {settings.mode} | time limit: {settings.time_limit_days} days",
        f"Run time: {run_seconds:.1f} s",
    ]
    for kind in ("pod", "pvc"):
        parts = [f"{o}={counts[(kind, o)]}" for o in ("removed", "would-remove", "kept", "error")
                 if counts[(kind, o)]]
        lines.append(f"  {kind.upper()}s: " + (", ".join(parts) if parts else "none found"))
    for d in decisions:
        if d.outcome in ("removed", "would-remove", "error"):
            lines.append(f"    [{d.outcome}] {d.kind} {d.namespace}/{d.name} - {d.error or d.reason}")
    return "\n".join(lines)

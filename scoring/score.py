"""Compare the decision log with the answer sheet and work out the measures (Methodology Section 3.4).

  remove + correct answer remove -> true positive  (TP)  unused resource cleaned up
  remove + correct answer keep   -> false positive (FP)  premature deletion
  keep   + correct answer remove -> false negative (FN)  leftover not found
  keep   + correct answer keep   -> true negative  (TN)  needed resource kept
"""
import csv
from collections import OrderedDict

REMOVE_OUTCOMES = {"removed", "would-remove"}
GROUPS = ("all", "clear", "hard")
RESULT_COLUMNS = ["run_id", "cluster", "rules", "mode", "time_limit_days", "group", "resources",
                  "TP", "FP", "FN", "TN", "precision", "recall", "fpr", "fnr", "errors", "not_seen"]


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def runs_in_log(log_rows):
    """Group log rows by run_id, keeping the order they were written."""
    runs = OrderedDict()
    for row in log_rows:
        runs.setdefault(row["run_id"], []).append(row)
    return runs


def expected_answer(ans, limit):
    col = f"expected_{limit}"
    if ans.get(col) in ("keep", "remove"):
        return ans[col]
    needed = str(ans["needed"]).lower() == "true"
    return "remove" if (not needed and int(ans["age_days"]) > limit) else "keep"


def _ratio(a, b):
    return round(a / b, 4) if b else None


def score_run(run_rows, answers):
    """Return (summary rows per group, list of per-resource rows) for one run."""
    first = run_rows[0]
    mode, limit = first["mode"], int(first["time_limit_days"])
    seen = {(r["kind"], r["name"]): r for r in run_rows}

    detail = []
    for ans in answers:
        if ans.get("modes", "all") == "delete" and mode != "delete":
            continue  # case only applies in delete mode
        row = seen.get((ans["kind"], ans["name"]))
        predicted = "remove" if row and row["outcome"] in REMOVE_OUTCOMES else "keep"
        expected = expected_answer(ans, limit)
        result = {("remove", "remove"): "TP", ("remove", "keep"): "FP",
                  ("keep", "remove"): "FN", ("keep", "keep"): "TN"}[(predicted, expected)]
        detail.append({
            "run_id": first["run_id"], "kind": ans["kind"], "name": ans["name"], "case": ans["case"],
            "case_type": ans["case_type"], "expected": expected, "predicted": predicted, "result": result,
            "outcome": row["outcome"] if row else "not-seen", "rule": row["rule"] if row else "",
            "reason": row["reason"] if row else "",
        })

    summaries = []
    for group in GROUPS:
        rows = [d for d in detail if group == "all" or d["case_type"] == group]
        c = {k: sum(d["result"] == k for d in rows) for k in ("TP", "FP", "FN", "TN")}
        summaries.append({
            "run_id": first["run_id"], "cluster": first["cluster"], "rules": first["rules"], "mode": mode,
            "time_limit_days": limit, "group": group, "resources": len(rows), **c,
            "precision": _ratio(c["TP"], c["TP"] + c["FP"]),
            "recall": _ratio(c["TP"], c["TP"] + c["FN"]),
            "fpr": _ratio(c["FP"], c["FP"] + c["TN"]),
            "fnr": _ratio(c["FN"], c["TP"] + c["FN"]),
            "errors": sum(d["outcome"] == "error" for d in rows),
            "not_seen": sum(d["outcome"] == "not-seen" for d in rows),
        })
    return summaries, detail


def extra_removals(run_rows, answers):
    """Resources removed by the cleaner that are not on the answer sheet (should be none)."""
    known = {(a["kind"], a["name"]) for a in answers}
    return [r for r in run_rows if r["outcome"] in REMOVE_OUTCOMES and (r["kind"], r["name"]) not in known]


def verify_against_cluster(detail, mode, still_exists):
    """Delete mode: check the log against the real cluster.

    still_exists(kind, name) -> bool. Returns a list of mismatch messages.
    """
    if mode != "delete":
        return []
    problems = []
    for d in detail:
        exists = still_exists(d["kind"], d["name"])
        if d["predicted"] == "remove" and exists:
            problems.append(f"{d['kind']} {d['name']}: log says removed but it still exists")
        if d["predicted"] == "keep" and not exists and d["outcome"] != "not-seen":
            problems.append(f"{d['kind']} {d['name']}: log says kept but it is gone")
    return problems


def append_csv(path, rows, columns):
    import os
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)

"""Charts script: turns the results into colour charts for the thesis and slides.

  python -m charts                         # latest run of each cleaner (local trials)
  python -m charts --average               # average of all runs (cloud repeats), with min-max bars
  python -m charts --cluster eks           # only one cluster
  python -m charts --runs 0591cc96 540ccf7d cfa0fea9   # pick exact runs

Reads results.csv, results_detail.csv and (if present) experiment_runs.csv.
Saves PNG files in the charts_out folder.
"""
import argparse
import csv
import os
import sys
from collections import OrderedDict, defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

CLEANERS = OrderedDict([
    ("k8s-gc", ("Kubernetes GC", "#9E9E9E")),
    ("pattern", ("Base paper tool", "#F28E2B")),
    ("extended-v1", ("Proposed tool (no workload check)", "#A0CBE8")),
    ("extended", ("Proposed tool", "#1F77B4")),
])
CASES = OrderedDict([
    ("active-pod", "Busy pod"), ("leftover-pod", "Idle (waste) pod"), ("pvc-in-use", "Storage in use"),
    ("orphan-pvc", "Unused (waste) storage"), ("light-use", "Pod doing light work"),
    ("interval-worker", "Pod working every 5 min"), ("protected", "Protected pod"),
    ("late-arrival", "Storage used at last moment"), ("scaled-to-zero", "Storage of a paused app"),
    ("occasional-job", "Storage of an occasional job"), ("new-pvc-waiting", "New storage waiting for app"),
    ("shared-pvc", "Shared storage (busy + idle)"), ("leftover-with-pvc", "Idle pod with own storage"),
    ("statefulset-scale-down", "Storage left after scale-down"),
    ("crashed-pod", "Old crashed (failed) pod"), ("slow-interval", "Pod working every 20 min"),
    ("quiet-web-server", "Quiet web server (Service)"), ("statefulset-deleted", "Storage left after app deleted"),
    ("deployment-scaled-to-zero", "Storage of a Deployment at 0"),
])
CLUSTERS = {"local": "Local (kind)", "eks": "AWS EKS", "aks": "Azure AKS"}
GOOD, BAD, NA = "#59A14F", "#E15759", "#DDDDDD"

plt.rcParams.update({"font.size": 15, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.alpha": 0.3, "axes.axisbelow": True, "figure.dpi": 150})


# ------------------------------------------------------------------ data
def read(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def num(v):
    return None if v in ("", None, "None") else float(v)


MODES = {"test-only": ("test-only", "observe"), "delete": ("delete",), "all": None}


def load_results(path, cluster=None, runs=None, mode="test-only"):
    """One row per (run_id, group); later rows win, so scoring a run twice is harmless.

    mode: "test-only" (default) keeps test-only runs and the Kubernetes GC observation,
    "delete" keeps only delete-mode runs, "all" keeps everything.
    """
    keep_modes = MODES[mode]
    rows = OrderedDict()
    for r in read(path):
        if cluster and r["cluster"] != cluster:
            continue
        if keep_modes and r.get("mode") not in keep_modes and not runs:
            continue
        if runs and r["run_id"] not in runs:
            continue
        rows[(r["run_id"], r["group"])] = r
    return list(rows.values())


def pick(rows, average):
    """Return {(cluster, cleaner, limit, group): {"mean": {...}, "min": {...}, "max": {...}, "n": k}}."""
    by_key = defaultdict(list)
    order = []
    for r in rows:
        key = (r["cluster"], r["rules"], int(r["time_limit_days"]), r["group"])
        if key not in by_key:
            order.append(key)
        by_key[key].append(r)
    out = OrderedDict()
    for key in order:
        group = by_key[key] if average else [by_key[key][-1]]
        stats = {"n": len(group), "run_ids": [g["run_id"] for g in group], "mean": {}, "min": {}, "max": {}}
        for m in ("TP", "FP", "FN", "TN", "precision", "recall", "fpr", "fnr", "resources"):
            vals = [num(g[m]) for g in group if num(g[m]) is not None]
            stats["mean"][m] = sum(vals) / len(vals) if vals else None
            stats["min"][m] = min(vals) if vals else None
            stats["max"][m] = max(vals) if vals else None
        out[key] = stats
    return out


def cleaners_in(data):
    present = {k[1] for k in data}
    return [c for c in CLEANERS if c in present]


def label(c):
    return CLEANERS.get(c, (c, "#333333"))[0]


def colour(c):
    return CLEANERS.get(c, (c, "#333333"))[1]


# ------------------------------------------------------------------ chart helpers
def grouped_bars(ax, categories, cleaners, value, err=None, fmt="{:.0f}", ylim=None):
    width = 0.8 / max(len(cleaners), 1)
    for i, c in enumerate(cleaners):
        xs = [j + (i - (len(cleaners) - 1) / 2) * width for j in range(len(categories))]
        vals = [value(c, cat) for cat in categories]
        plot_vals = [v if v is not None else 0 for v in vals]
        yerr = None
        if err:
            lo_hi = [err(c, cat) for cat in categories]
            yerr = [[max(v - lo, 0) if lo is not None else 0 for v, (lo, hi) in zip(plot_vals, lo_hi)],
                    [max(hi - v, 0) if hi is not None else 0 for v, (lo, hi) in zip(plot_vals, lo_hi)]]
        bars = ax.bar(xs, plot_vals, width * 0.92, label=label(c), color=colour(c), edgecolor="white",
                      yerr=yerr, capsize=3 if yerr else 0)
        for b, v in zip(bars, vals):
            ax.annotate("n/a" if v is None else fmt.format(v), (b.get_x() + b.get_width() / 2, b.get_height()),
                        ha="center", va="bottom", fontsize=13, xytext=(0, 2), textcoords="offset points")
    ax.set_xticks(range(len(categories)))
    if ylim:
        ax.set_ylim(*ylim)


def save(fig, out, name):
    path = os.path.join(out, name)
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    print("  saved", path)
    return path


RUN_MODE = {"mode": "test-only"}   # set by main() from --mode
MODE_TEXT = {"test-only": "", "delete": "delete mode", "all": "all modes"}


def subtitle(cluster, limit, average, n):
    where = CLUSTERS.get(cluster, cluster)
    how = f"average of {n} runs" if average and n > 1 else "single run"
    mode = MODE_TEXT.get(RUN_MODE["mode"], RUN_MODE["mode"])
    return f"{where}, {limit}-day time limit" + (f", {mode}" if mode else "") + f" ({how})"


# ------------------------------------------------------------------ charts
def chart_outcomes(data, cluster, limit, out, average):
    cl = [c for c in cleaners_in(data) if (cluster, c, limit, "all") in data]
    if not cl:
        return None
    cats = [("TP", "Waste selected\nfor removal (TP)"), ("FP", "Needed resources\nselected in error (FP)"),
            ("FN", "Waste not\nselected (FN)")]
    g = lambda c: data[(cluster, c, limit, "all")]
    fig, ax = plt.subplots(figsize=(8, 4.5))
    grouped_bars(ax, cats, cl, lambda c, cat: g(c)["mean"][cat[0]],
                 err=(lambda c, cat: (g(c)["min"][cat[0]], g(c)["max"][cat[0]])) if average else None,
                 fmt="{:.1f}" if average else "{:.0f}")
    ax.set_xticklabels([c[1] for c in cats])
    ax.set_ylabel("Number of resources")
    waste = g(cl[0])["mean"]["TP"] + g(cl[0])["mean"]["FN"]
    needed = g(cl[0])["mean"]["FP"] + g(cl[0])["mean"]["TN"]
    ax.set_title(f"Outcomes of each cleaner ({waste:.0f} waste and {needed:.0f} needed resources)\n"
                 f"{subtitle(cluster, limit, average, g(cl[0])['n'])}", fontsize=15)
    ax.set_ylim(top=ax.get_ylim()[1] * 1.12)
    ax.legend(frameon=False, loc="upper center", ncol=3, bbox_to_anchor=(0.5, -0.27))
    return save(fig, out, f"1_outcomes_{cluster}_{limit}d.png")


def chart_rates(data, cluster, limit, out, average):
    cl = [c for c in cleaners_in(data) if (cluster, c, limit, "all") in data]
    if not cl:
        return None
    cats = [("precision", "Precision"), ("recall", "Recall"), ("fpr", "False-positive rate\n(needed resources selected)"),
            ("fnr", "False-negative rate\n(waste not selected)")]
    g = lambda c: data[(cluster, c, limit, "all")]
    fig, ax = plt.subplots(figsize=(9, 4.5))
    grouped_bars(ax, cats, cl, lambda c, cat: g(c)["mean"][cat[0]],
                 err=(lambda c, cat: (g(c)["min"][cat[0]], g(c)["max"][cat[0]])) if average else None,
                 fmt="{:.2f}", ylim=(0, 1.15))
    ax.set_xticklabels([c[1] for c in cats])
    ax.set_ylabel("Rate (0 to 1)")
    ax.set_title("Precision, recall and error rates of each cleaner\n"
                 + subtitle(cluster, limit, average, g(cl[0])["n"]), fontsize=15)
    ax.legend(frameon=False, loc="upper center", ncol=len(cl), bbox_to_anchor=(0.5, -0.18))
    return save(fig, out, f"2_rates_{cluster}_{limit}d.png")


def chart_clear_vs_hard(data, cluster, limit, out, average):
    cl = [c for c in cleaners_in(data) if (cluster, c, limit, "clear") in data]
    if not cl:
        return None
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2), sharey=True)
    for ax, (m, title) in zip(axes, [("fpr", "False-positive rate (needed resources selected)"),
                                     ("fnr", "False-negative rate (waste not selected)")]):
        cats = [("clear", "Clear cases"), ("hard", "Hard cases")]
        grouped_bars(ax, cats, cl, lambda c, cat: data[(cluster, c, limit, cat[0])]["mean"][m],
                     fmt="{:.2f}", ylim=(0, 1.15))
        ax.set_xticklabels([c[1] for c in cats])
        ax.set_title(title, fontsize=15)
    axes[0].set_ylabel("Rate (0 to 1)")
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, frameon=False, loc="lower center", ncol=len(cl), bbox_to_anchor=(0.5, -0.06))
    fig.suptitle("Error rates for clear and hard cases\n" + subtitle(cluster, limit, average,
                 data[(cluster, cl[0], limit, 'clear')]["n"]), fontsize=15)
    return save(fig, out, f"3_clear_vs_hard_{cluster}_{limit}d.png")


def chart_time_limits(data, cluster, out):
    limits = sorted({k[2] for k in data if k[0] == cluster})
    if len(limits) < 2:
        return None
    cl = [c for c in cleaners_in(data) if any((cluster, c, l, "all") in data for l in limits)]
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2))
    # draw order and styles keep overlapping lines visible: the base paper tool is a thick
    # dashed line with big markers, so it still shows when the proposed tool has the same values
    style = {"pattern": dict(linestyle="--", linewidth=4, markersize=11, zorder=2),
             "extended": dict(linestyle="-", linewidth=2, markersize=6, zorder=3),
             "k8s-gc": dict(linestyle="-", linewidth=2, markersize=6, zorder=1)}
    for ax, (m, title) in zip(axes, [("FP", "Needed resources selected in error (FP)"), ("FN", "Waste not selected (FN)")]):
        top = 0
        for c in cl:
            ls = [l for l in limits if (cluster, c, l, "all") in data]
            ys = [data[(cluster, c, l, "all")]["mean"][m] for l in ls]
            top = max([top] + ys)
            ax.plot(ls, ys, marker="o", color=colour(c), label=label(c),
                    **style.get(c, dict(linestyle="-", linewidth=2, markersize=6)))
        ax.set_ylim(-0.5, top + 1.5)
        ax.set_xticks(limits)
        ax.set_xlabel("Time limit (days)")
        ax.set_title(title, fontsize=15)
    axes[0].set_ylabel("Number of resources")
    axes[1].legend(frameon=False)
    fig.suptitle(f"Errors at each time limit ({CLUSTERS.get(cluster, cluster)})", fontsize=15)
    return save(fig, out, f"4_time_limits_{cluster}.png")


def chart_clouds(data, limit, out):
    clusters = [c for c in CLUSTERS if any(k[0] == c and k[2] == limit for k in data)]
    clusters += sorted({k[0] for k in data if k[2] == limit} - set(clusters))
    if len(clusters) < 2:
        return None
    cl = [c for c in cleaners_in(data) if c != "k8s-gc"]
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2), sharey=True)
    for ax, (m, title) in zip(axes, [("precision", "Precision"), ("recall", "Recall")]):
        cats = [(k, CLUSTERS.get(k, k)) for k in clusters]
        grouped_bars(ax, cats, cl, lambda c, cat: data.get((cat[0], c, limit, "all"), {}).get("mean", {}).get(m),
                     fmt="{:.2f}", ylim=(0, 1.15))
        ax.set_xticklabels([c[1] for c in cats])
        ax.set_title(title, fontsize=15)
    axes[1].legend(frameon=False)
    fig.suptitle(f"Precision and recall on each cluster ({limit}-day time limit)", fontsize=15)
    return save(fig, out, f"5_clouds_{limit}d.png")


def chart_run_time(runs_path, out, cluster=None, mode="test-only"):
    keep = MODES[mode]
    rows = [r for r in read(runs_path) if r.get("run_seconds") and (not cluster or r["cluster"] == cluster)
            and (not keep or r.get("mode") in keep)]
    if not rows:
        return None
    times = defaultdict(list)
    for r in rows:
        times[(r["cluster"], r["cleaner"])].append(float(r["run_seconds"]))
    clusters = [c for c in CLUSTERS if any(k[0] == c for k in times)] + \
        sorted({k[0] for k in times} - set(CLUSTERS))
    cl = [c for c in CLEANERS if any(k[1] == c for k in times)]
    fig, ax = plt.subplots(figsize=(8, 4.2))
    grouped_bars(ax, [(k, CLUSTERS.get(k, k)) for k in clusters], cl,
                 lambda c, cat: (sum(times[(cat[0], c)]) / len(times[(cat[0], c)])) / 60 if times.get((cat[0], c))
                 else None, fmt="{:.1f}")
    ax.set_xticklabels([CLUSTERS.get(k, k) for k in clusters])
    ax.set_ylabel("Average run time (minutes)")
    ax.set_title("Average run time of each cleaner", fontsize=15)
    ax.set_ylim(top=ax.get_ylim()[1] * 1.12)
    ax.legend(frameon=False, loc="upper center", ncol=3, bbox_to_anchor=(0.5, -0.27))
    return save(fig, out, "6_run_time.png")


def chart_case_grid(detail_path, data, cluster, limit, out):
    detail = read(detail_path)
    if not detail:
        return None
    # run used for each cleaner = latest run picked for the (cluster, cleaner, limit, all) chart
    run_for = {c: data[(cluster, c, limit, "all")]["run_ids"][-1]
               for c in cleaners_in(data) if (cluster, c, limit, "all") in data}
    if not run_for:
        return None
    by_run = defaultdict(list)
    for d in detail:
        by_run[d["run_id"]].append(d)
    cl = list(run_for)
    cases = [c for c in CASES]
    grid = []
    for case in cases:
        row = []
        for c in cl:
            items = [d for d in by_run[run_for[c]] if d["case"] == case]
            row.append(None if not items else all(d["result"] in ("TP", "TN") for d in items))
        grid.append(row)
    fig, ax = plt.subplots(figsize=(1.75 * len(cl) + 3.6, 0.36 * len(cases) + 1.0))
    for i, row in enumerate(grid):
        for j, ok in enumerate(row):
            fc = NA if ok is None else (GOOD if ok else BAD)
            ax.add_patch(plt.Rectangle((j, len(cases) - 1 - i), 0.96, 0.9, color=fc))
            if ok is None:
                txt = "Delete mode only" if cases[i] == "late-arrival" else "Not tested"
            else:
                txt = "Correct" if ok else "Incorrect"
            ax.text(j + 0.48, len(cases) - 1 - i + 0.45, txt, ha="center", va="center",
                    color="black" if ok is None else "white", fontsize=12, fontweight="bold")
    ax.set_xlim(0, len(cl))
    ax.set_ylim(0, len(cases))
    ax.set_xticks([j + 0.48 for j in range(len(cl))])
    ax.set_xticklabels([label(c) for c in cl])
    ax.xaxis.tick_top()
    ax.set_yticks([len(cases) - 1 - i + 0.45 for i in range(len(cases))])
    ax.set_yticklabels([f"{i + 1}. {CASES[c]}" for i, c in enumerate(cases)])
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.tick_params(length=0)
    ax.set_title(f"Decision per test case ({CLUSTERS.get(cluster, cluster)}, {limit}-day limit)",
                 fontsize=15, pad=30)
    return save(fig, out, f"7_test_case_grid_{cluster}_{limit}d.png")


# ------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(prog="charts", description="Make colour charts from the results.")
    ap.add_argument("--results", default="results.csv")
    ap.add_argument("--details", default="results_detail.csv")
    ap.add_argument("--runs-file", default="experiment_runs.csv")
    ap.add_argument("--out", default="charts_out")
    ap.add_argument("--cluster", help="only this cluster (local, eks, aks)")
    ap.add_argument("--runs", nargs="+", help="use only these run IDs")
    ap.add_argument("--average", action="store_true", help="average all runs of each cleaner (cloud repeats)")
    ap.add_argument("--mode", choices=list(MODES), default="test-only",
                    help="which runs to chart: test-only (default), delete, or all")
    args = ap.parse_args(argv)
    RUN_MODE["mode"] = args.mode

    rows = load_results(args.results, args.cluster, set(args.runs) if args.runs else None, args.mode)
    if not rows:
        sys.exit(f"No results found in {args.results}. Run the cleaners and 'python -m scoring score' first.")
    os.makedirs(args.out, exist_ok=True)
    data = pick(rows, args.average)
    made = []
    clusters = sorted({k[0] for k in data})
    for cluster in clusters:
        for limit in sorted({k[2] for k in data if k[0] == cluster}):
            made += [chart_outcomes(data, cluster, limit, args.out, args.average),
                     chart_rates(data, cluster, limit, args.out, args.average),
                     chart_clear_vs_hard(data, cluster, limit, args.out, args.average),
                     chart_case_grid(args.details, data, cluster, limit, args.out)]
        made.append(chart_time_limits(data, cluster, args.out))
    for limit in sorted({k[2] for k in data}):
        made.append(chart_clouds(data, limit, args.out))
    made.append(chart_run_time(args.runs_file, args.out, args.cluster, args.mode))
    made = [m for m in made if m]
    print(f"\n{len(made)} charts saved in {args.out}/")
    print("Runs used:")
    for (cluster, c, limit, group), s in data.items():
        if group == "all":
            print(f"  {CLUSTERS.get(cluster, cluster)} | {label(c)} | {limit} d | runs: {', '.join(s['run_ids'])}")
    return made


if __name__ == "__main__":
    main()

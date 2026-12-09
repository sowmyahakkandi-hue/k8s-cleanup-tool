"""The charts script makes its PNG files from scored runs (no cluster needed)."""
import os

from charts.__main__ import main as charts_main
from scoring.__main__ import main as scoring_main
from tests.test_scoring import run_tool, write_answers


def test_charts_are_created(tmp_path):
    write_answers(tmp_path / "answers.csv")
    run_tool(tmp_path, "pattern")
    run_tool(tmp_path, "extended")
    res, det = str(tmp_path / "results.csv"), str(tmp_path / "details.csv")
    scoring_main(["score", "--all", "--log", str(tmp_path / "decision_log.csv"), "--answers",
                  str(tmp_path / "answers.csv"), "--results", res, "--details", det])
    made = charts_main(["--results", res, "--details", det, "--out", str(tmp_path / "out"),
                        "--runs-file", str(tmp_path / "none.csv")])
    names = {os.path.basename(m) for m in made}
    assert {"1_outcomes_local_7d.png", "2_rates_local_7d.png", "3_clear_vs_hard_local_7d.png",
            "7_test_case_grid_local_7d.png"} <= names
    assert all(os.path.getsize(m) > 1000 for m in made)


def test_average_mode_and_duplicate_scoring(tmp_path):
    write_answers(tmp_path / "answers.csv")
    for _ in range(2):
        run_tool(tmp_path, "extended")
    res, det = str(tmp_path / "results.csv"), str(tmp_path / "details.csv")
    args = ["score", "--all", "--log", str(tmp_path / "decision_log.csv"), "--answers",
            str(tmp_path / "answers.csv"), "--results", res, "--details", det]
    scoring_main(args)
    scoring_main(args)  # scored twice: must not count twice
    from charts.__main__ import load_results, pick
    data = pick(load_results(res), average=True)
    assert data[("local", "extended", 7, "all")]["n"] == 2


def test_delete_runs_left_out_of_test_only_charts(tmp_path):
    import csv
    from charts.__main__ import load_results, pick
    from scoring.score import RESULT_COLUMNS
    path = tmp_path / "r.csv"
    base = {"cluster": "aks", "rules": "extended", "time_limit_days": 7, "group": "all", "resources": 39,
            "TP": 9, "FN": 1, "TN": 27, "precision": 0.82, "recall": 0.9, "fpr": 0.07, "fnr": 0.1,
            "errors": 0, "not_seen": 0}
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RESULT_COLUMNS)
        w.writeheader()
        w.writerow({**base, "run_id": "t1", "mode": "test-only", "FP": 2})
        w.writerow({**base, "run_id": "d1", "mode": "delete", "FP": 1, "resources": 40})
    test_only = pick(load_results(path), average=True)
    assert test_only[("aks", "extended", 7, "all")]["mean"]["FP"] == 2
    delete = pick(load_results(path, mode="delete"), average=True)
    assert delete[("aks", "extended", 7, "all")]["mean"]["FP"] == 1

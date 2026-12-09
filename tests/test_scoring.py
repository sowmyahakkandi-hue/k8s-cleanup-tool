"""Tests for the results script: a simulated test set is run through the tool and scored."""
import csv

from cleanup_tool.config import Settings
from cleanup_tool.main import run
from scoring.__main__ import main as scoring_main
from scoring.score import read_csv, runs_in_log, score_run, verify_against_cluster
from testbed.cases import ANSWER_COLUMNS, answer_rows, build_test_set
from tests.fakes import FakeCore, FakeMetrics, make_pod, make_pvc

NO_SLEEP = lambda s: None


def simulated_cluster():
    """What the cluster looks like after `python -m testbed create` (clear cases + some hard cases)."""
    pods, pvcs, cpu = [], [], {}
    for a in (1, 5, 10, 20):
        pods += [make_pod(f"busy-a{a}", age_days=a), make_pod(f"idle-a{a}", age_days=a),
                 make_pod(f"inuse-user-a{a}", age_days=a, pvcs=[f"inuse-a{a}"])]
        pvcs += [make_pvc(f"inuse-a{a}", age_days=a), make_pvc(f"orphan-a{a}", age_days=a)]
        cpu.update({f"busy-a{a}": 80, f"idle-a{a}": 0, f"inuse-user-a{a}": 80})
    pods += [make_pod("light-use", age_days=20), make_pod("own-leftover", age_days=20, pvcs=["own-data"]),
             make_pod("app-down-0", age_days=20, pvcs=["data-app-down-0"], owner=True)]
    pvcs += [make_pvc("own-data", age_days=20), make_pvc("data-app-down-1", age_days=20),
             make_pvc("data-app-down-0", age_days=20)]
    cpu.update({"light-use": 15, "own-leftover": 0, "app-down-0": 0})
    return pods, pvcs, cpu


SIMULATED = {"busy-a1", "busy-a5", "busy-a10", "busy-a20", "idle-a1", "idle-a5", "idle-a10", "idle-a20",
             "inuse-user-a1", "inuse-user-a5", "inuse-user-a10", "inuse-user-a20", "inuse-a1", "inuse-a5",
             "inuse-a10", "inuse-a20", "orphan-a1", "orphan-a5", "orphan-a10", "orphan-a20", "light-use",
             "own-leftover", "own-data", "data-app-down-1", "data-app-down-0", "app-down-0"}


def write_answers(path):
    rows = [r for r in answer_rows(build_test_set()) if r["name"] in SIMULATED]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ANSWER_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return read_csv(path)


def run_tool(tmp_path, rules, mode="test-only"):
    pods, pvcs, cpu = simulated_cluster()
    core = FakeCore(pods, pvcs)
    s = Settings(time_limit_days=7, cpu_cutoff_millicores=5, watch_period_minutes=1, readings=3, mode=mode,
                 rules=rules, namespaces=["cleanup-test"], use_simulated_age=True, delete_wait_seconds=5,
                 log_file=str(tmp_path / "decision_log.csv")).validate()
    run(core, FakeMetrics(cpu), s, sleep=NO_SLEEP)
    return core


def latest(tmp_path):
    runs = runs_in_log(read_csv(tmp_path / "decision_log.csv"))
    return runs[list(runs)[-1]]


def by_group(summaries):
    return {s["group"]: s for s in summaries}


def test_extended_rules_score_perfectly_on_clear_cases(tmp_path):
    answers = write_answers(tmp_path / "answers.csv")
    run_tool(tmp_path, "extended")
    summaries, detail = score_run(latest(tmp_path), answers)
    clear = by_group(summaries)["clear"]
    # at limit 7: idle-a10, idle-a20, orphan-a10, orphan-a20 are the unused old resources
    assert (clear["TP"], clear["FP"], clear["FN"]) == (4, 0, 0)
    assert clear["precision"] == 1.0 and clear["recall"] == 1.0 and clear["fpr"] == 0.0


def test_pattern_rules_show_premature_deletion(tmp_path):
    answers = write_answers(tmp_path / "answers.csv")
    run_tool(tmp_path, "pattern")
    summaries, detail = score_run(latest(tmp_path), answers)
    clear = by_group(summaries)["clear"]
    # busy-a10, busy-a20, inuse-user-a10, inuse-user-a20 are old but still working -> wrongly removed
    assert clear["FP"] == 4
    assert clear["fpr"] > 0
    wrong = {d["name"] for d in detail if d["result"] == "FP"}
    assert {"busy-a20", "light-use"} <= wrong


def test_pattern_leaves_own_pvc_behind(tmp_path):
    answers = write_answers(tmp_path / "answers.csv")
    run_tool(tmp_path, "pattern")
    _, detail = score_run(latest(tmp_path), answers)
    own = next(d for d in detail if d["name"] == "own-data")
    assert own["result"] == "FN"


def test_delete_mode_cases_skipped_in_test_only_runs():
    answers = [{"kind": "pvc", "name": "late-pvc", "case": "late-arrival", "case_type": "hard", "age_days": "20",
                "needed": "True", "modes": "delete", "expected_7": "keep"}]
    log = [{"run_id": "r1", "cluster": "local", "rules": "extended", "mode": "test-only", "time_limit_days": "7",
            "kind": "pvc", "name": "late-pvc", "outcome": "kept", "rule": "", "reason": ""}]
    summaries, detail = score_run(log, answers)
    assert detail == [] and summaries[0]["resources"] == 0


def test_cluster_check_finds_mismatch(tmp_path):
    answers = write_answers(tmp_path / "answers.csv")
    core = run_tool(tmp_path, "extended", mode="delete")
    _, detail = score_run(latest(tmp_path), answers)
    names = lambda store: {n for (_, n) in store}
    exists = lambda kind, name: name in names(core.pods if kind == "pod" else core.pvcs)
    assert verify_against_cluster(detail, "delete", exists) == []
    # pretend idle-a20 was not really deleted
    assert verify_against_cluster(detail, "delete", lambda k, n: exists(k, n) or n == "idle-a20")


def test_command_line_writes_results(tmp_path, capsys):
    write_answers(tmp_path / "answers.csv")
    run_tool(tmp_path, "extended")
    run_tool(tmp_path, "pattern")
    scoring_main(["score", "--all", "--log", str(tmp_path / "decision_log.csv"),
                  "--answers", str(tmp_path / "answers.csv"), "--results", str(tmp_path / "results.csv"),
                  "--details", str(tmp_path / "details.csv")])
    out = capsys.readouterr().out
    assert "rules=extended" in out and "rules=pattern" in out and "Mistakes:" in out
    results = read_csv(tmp_path / "results.csv")
    assert len(results) == 6  # 2 runs x (all, clear, hard)


def test_one_watch_gives_same_decisions_as_separate_runs(tmp_path):
    """Watching CPU once and deciding for 3, 7 and 14 days must match three separate runs."""
    from cleanup_tool.main import run_many_limits
    pods, pvcs, cpu = simulated_cluster()
    metrics = FakeMetrics(cpu)
    base = Settings(time_limit_days=7, cpu_cutoff_millicores=5, watch_period_minutes=1, readings=3,
                    mode="test-only", rules="extended", namespaces=["cleanup-test"], use_simulated_age=True,
                    log_file=str(tmp_path / "many.csv")).validate()
    many = run_many_limits(FakeCore(pods, pvcs), metrics, base, [3, 7, 14], sleep=NO_SLEEP)
    assert len({m[0] for m in many}) == 3                     # one run_id per limit
    assert metrics.calls == 3                                 # CPU read once (3 readings), not 9
    for limit, (_, decisions, _, _) in zip([3, 7, 14], many):
        p2, v2, c2 = simulated_cluster()
        single = Settings(time_limit_days=limit, cpu_cutoff_millicores=5, watch_period_minutes=1, readings=3,
                          mode="test-only", rules="extended", namespaces=["cleanup-test"],
                          use_simulated_age=True, log_file=str(tmp_path / f"single{limit}.csv")).validate()
        d1 = run(FakeCore(p2, v2), FakeMetrics(c2), single, sleep=NO_SLEEP)[0]
        key = lambda ds: sorted((d.kind, d.name, d.outcome) for d in ds)
        assert key(decisions) == key(d1)
    rows = read_csv(tmp_path / "many.csv")
    assert sorted({r["time_limit_days"] for r in rows}) == ["14", "3", "7"]


def test_many_limits_refused_in_delete_mode(tmp_path):
    import pytest
    from cleanup_tool.main import run_many_limits
    s = Settings(time_limit_days=7, mode="delete", namespaces=["cleanup-test"],
                 log_file=str(tmp_path / "x.csv")).validate()
    with pytest.raises(ValueError):
        run_many_limits(FakeCore([], []), FakeMetrics({}), s, [3, 7])

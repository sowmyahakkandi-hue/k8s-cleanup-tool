"""Tests for the rules (FR1-FR3) and the safety controls (FR4-FR7),
including the hard cases from Table 1 of the Methodology."""
import csv

import pytest

from cleanup_tool.collector import parse_cpu
from cleanup_tool.config import Settings, load_settings
from cleanup_tool.main import run
from tests.fakes import FakeCore, FakeMetrics, make_pod, make_pvc

NO_SLEEP = lambda s: None


def settings(tmp_path, **kw):
    base = dict(time_limit_days=7, cpu_cutoff_millicores=5, watch_period_minutes=1, readings=3,
                mode="delete", namespaces=["cleanup-test"], use_simulated_age=True,
                delete_wait_seconds=5, log_file=str(tmp_path / "log.csv"))
    base.update(kw)
    return Settings(**base).validate()


def result(decisions, kind, name):
    return next(d for d in decisions if d.kind == kind and d.name == name)


# ---------------------------------------------------------------- helpers
def test_parse_cpu_units():
    assert parse_cpu("250m") == 250
    assert parse_cpu("1") == 1000
    assert parse_cpu("2500000n") == pytest.approx(2.5)
    assert parse_cpu("1500u") == pytest.approx(1.5)


def test_settings_reject_bad_values(tmp_path):
    with pytest.raises(ValueError):
        Settings(time_limit_days=5).validate()
    with pytest.raises(ValueError):
        Settings(time_limit_days=7, mode="remove-all").validate()
    f = tmp_path / "s.yaml"
    f.write_text("time_limit_days: 3\nmode: test-only\n")
    assert load_settings(str(f), time_limit_days=14).time_limit_days == 14


# ---------------------------------------------------------------- FR1 idle pod
def test_old_idle_pod_is_removed(tmp_path):
    core = FakeCore([make_pod("leftover", age_days=10)])
    d, _, _ = run(core, FakeMetrics({"leftover": 1.0}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "leftover").outcome == "removed"


def test_young_idle_pod_is_kept(tmp_path):
    core = FakeCore([make_pod("young", age_days=5)])
    d, _, _ = run(core, FakeMetrics({"young": 0.5}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "young").rule == "too-young"


def test_old_pod_with_light_real_use_is_kept(tmp_path):            # hard case
    core = FakeCore([make_pod("light", age_days=20)])
    d, _, _ = run(core, FakeMetrics({"light": 8.0}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "light").rule == "active"


def test_pod_working_at_intervals_is_kept_if_one_reading_is_busy(tmp_path):   # hard case
    core = FakeCore([make_pod("bursty", age_days=20)])
    d, _, _ = run(core, FakeMetrics({"bursty": [0.5, 40.0, 0.5]}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "bursty").outcome == "kept"


def test_missing_cpu_reading_means_keep(tmp_path):
    core = FakeCore([make_pod("nometrics", age_days=20)])
    d, _, _ = run(core, FakeMetrics({}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "nometrics").rule == "missing-cpu-data"


def test_pod_with_owner_is_kept(tmp_path):
    core = FakeCore([make_pod("from-deployment", age_days=20, owner=True)])
    d, _, _ = run(core, FakeMetrics({"from-deployment": 0.1}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "from-deployment").rule == "has-owner"


# ---------------------------------------------------------------- FR3 protection
def test_idle_pod_in_protected_area_is_kept(tmp_path):            # hard case
    core = FakeCore([make_pod("sys", ns="kube-system", age_days=20),
                     make_pod("tagged", age_days=20, labels={"cleanup/do-not-delete": "true"})])
    m = FakeMetrics({"tagged": 0.1})
    d, _, _ = run(core, m, settings(tmp_path, namespaces=None), sleep=NO_SLEEP)
    assert result(d, "pod", "sys").rule == "protected"
    assert result(d, "pod", "tagged").rule == "protected"
    assert core.calls == []


# ---------------------------------------------------------------- FR2 orphaned PVC
def test_old_pvc_with_no_pod_is_removed_and_new_pvc_kept(tmp_path):   # hard case: new PVC waiting
    core = FakeCore(pvcs=[make_pvc("old-data", age_days=20), make_pvc("new-data", age_days=1)])
    d, _, _ = run(core, FakeMetrics({}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pvc", "old-data").outcome == "removed"
    assert result(d, "pvc", "new-data").rule == "too-young"


def test_leftover_pod_sharing_pvc_with_active_pod(tmp_path):      # hard case
    core = FakeCore([make_pod("leftover", age_days=20, pvcs=["shared"]),
                     make_pod("worker", age_days=20, pvcs=["shared"])],
                    [make_pvc("shared", age_days=20)])
    d, _, _ = run(core, FakeMetrics({"leftover": 0.2, "worker": 50}), settings(tmp_path), sleep=NO_SLEEP)
    assert result(d, "pod", "leftover").outcome == "removed"
    assert result(d, "pvc", "shared").outcome == "kept"


def test_leftover_pod_with_own_pvc_removes_both_pod_first(tmp_path):   # hard case + FR6
    pod, pvc = make_pod("leftover", age_days=20, pvcs=["own"]), make_pvc("own", age_days=20)
    core = FakeCore([pod], [pvc])
    d, _, _ = run(core, FakeMetrics({"leftover": 0.2}), settings(tmp_path), sleep=NO_SLEEP)
    assert [c[0] for c in core.calls] == ["pod", "pvc"]
    assert core.calls[0][2] == pod.metadata.uid and core.calls[1][2] == pvc.metadata.uid   # UID preconditions


# ---------------------------------------------------------------- FR4 test-only
def test_test_only_mode_removes_nothing(tmp_path):
    core = FakeCore([make_pod("leftover", age_days=20, pvcs=["own"])], [make_pvc("own", age_days=20)])
    d, _, _ = run(core, FakeMetrics({"leftover": 0.2}), settings(tmp_path, mode="test-only"), sleep=NO_SLEEP)
    assert core.calls == []
    assert {x.outcome for x in d} == {"would-remove"}


# ---------------------------------------------------------------- FR5 re-check
def test_pod_that_becomes_active_before_removal_is_kept(tmp_path):    # hard case
    core = FakeCore([make_pod("waking", age_days=20)])
    # 3 readings during collection are idle, the 4th (re-check) is busy
    d, _, _ = run(core, FakeMetrics({"waking": [0.2, 0.2, 0.2, 30.0]}), settings(tmp_path), sleep=NO_SLEEP)
    r = result(d, "pod", "waking")
    assert r.outcome == "kept" and "re-check" in r.reason
    assert core.calls == []


def test_pvc_that_gets_a_new_pod_before_removal_is_kept(tmp_path):    # hard case
    core = FakeCore(pvcs=[make_pvc("data", age_days=20)])
    core.on_read[("pvc", "cleanup-test", "data")] = lambda: core.pods.update(
        {("cleanup-test", "newcomer"): make_pod("newcomer", age_days=0, pvcs=["data"])})
    d, _, _ = run(core, FakeMetrics({}), settings(tmp_path), sleep=NO_SLEEP)
    r = result(d, "pvc", "data")
    assert r.outcome == "kept" and "newcomer" in r.reason


# ---------------------------------------------------------------- FR7 log
def test_every_decision_is_logged(tmp_path):
    core = FakeCore([make_pod("a", age_days=20), make_pod("b", age_days=1)], [make_pvc("c", age_days=20)])
    s = settings(tmp_path, cluster_name="eks")
    d, text, path = run(core, FakeMetrics({"a": 0.1, "b": 0.1}), s, sleep=NO_SLEEP)
    rows = list(csv.DictReader(open(path)))
    assert len(rows) == 3
    assert {r["cluster"] for r in rows} == {"eks"}
    assert all(r["outcome"] and r["reason"] for r in rows)
    assert "PODs" in text

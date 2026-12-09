"""Tests for the base-paper baseline mode and the test resource script."""
import sys

import pytest

from cleanup_tool.config import Settings
from cleanup_tool.main import run
from testbed.cases import (AGE_LABEL, PROTECT_LABEL, answer_rows, build_test_set,
                           late_arrival_manifest)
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


# ---------------------------------------------------------------- baseline (pattern) mode
def test_rules_setting_is_checked():
    with pytest.raises(ValueError):
        Settings(time_limit_days=7, rules="magic").validate()


def test_pattern_removes_old_busy_pod_but_extended_keeps_it(tmp_path):
    """The base pattern has no activity check, so it removes an old pod that is still working."""
    pattern = run(FakeCore([make_pod("busy-old", age_days=20)]), FakeMetrics({"busy-old": 80}),
                  settings(tmp_path, rules="pattern"), sleep=NO_SLEEP)[0]
    extended = run(FakeCore([make_pod("busy-old", age_days=20)]), FakeMetrics({"busy-old": 80}),
                   settings(tmp_path, rules="extended"), sleep=NO_SLEEP)[0]
    assert result(pattern, "pod", "busy-old").outcome == "removed"
    assert result(pattern, "pod", "busy-old").rule == "pattern-ttl"
    assert result(extended, "pod", "busy-old").outcome == "kept"


def test_pattern_needs_no_cpu_readings(tmp_path):
    metrics = FakeMetrics({"p": 1})
    run(FakeCore([make_pod("p", age_days=20)]), metrics, settings(tmp_path, rules="pattern"), sleep=NO_SLEEP)
    assert metrics.calls == 0


def test_pattern_keeps_pvc_of_pod_it_removes_in_same_run(tmp_path):
    """Without coordination, the PVC still has a user at decision time and is left behind."""
    core = FakeCore([make_pod("leftover", age_days=20, pvcs=["own"])], [make_pvc("own", age_days=20)])
    d, _, _ = run(core, FakeMetrics({}), settings(tmp_path, rules="pattern"), sleep=NO_SLEEP)
    assert result(d, "pod", "leftover").outcome == "removed"
    assert result(d, "pvc", "own").outcome == "kept"


def test_pattern_still_respects_protection_and_age(tmp_path):
    core = FakeCore([make_pod("tagged", age_days=20, labels={"cleanup/do-not-delete": "true"}),
                     make_pod("young", age_days=2)])
    d, _, _ = run(core, FakeMetrics({}), settings(tmp_path, rules="pattern"), sleep=NO_SLEEP)
    assert result(d, "pod", "tagged").rule == "protected"
    assert result(d, "pod", "young").rule == "too-young"
    assert core.calls == []


def test_pre_delete_hook_runs_only_in_delete_mode(tmp_path):
    marker = tmp_path / "hook-ran"
    hook = f'"{sys.executable}" -c "open(r\'{marker}\', \'w\').close()"'  # works on Windows and Linux
    run(FakeCore([]), FakeMetrics({}), settings(tmp_path, mode="test-only", pre_delete_hook=hook), sleep=NO_SLEEP)
    assert not marker.exists()
    run(FakeCore([]), FakeMetrics({}), settings(tmp_path, mode="delete", pre_delete_hook=hook), sleep=NO_SLEEP)
    assert marker.exists()


# ---------------------------------------------------------------- test resource script
def test_clear_cases_cover_every_age():
    rows = answer_rows(build_test_set())
    clear = [r for r in rows if r["case_type"] == "clear"]
    for case in ("active-pod", "leftover-pod", "orphan-pvc"):
        assert sorted(r["age_days"] for r in clear if r["case"] == case) == [1, 5, 10, 20]


def test_answer_depends_on_construction_and_time_limit():
    rows = {r["name"]: r for r in answer_rows(build_test_set())}
    # unused and old enough -> remove; unused but younger than the limit -> keep
    assert rows["idle-a5"]["expected_3"] == "remove"
    assert rows["idle-a5"]["expected_7"] == "keep"
    assert rows["orphan-a20"]["expected_14"] == "remove"
    # needed resources are always kept, whatever their age
    assert {rows["busy-a20"][f"expected_{t}"] for t in (3, 7, 14)} == {"keep"}
    assert {rows["interval-worker"][f"expected_{t}"] for t in (3, 7, 14)} == {"keep"}


def test_all_fifteen_hard_cases_present():
    cases = {r["case"] for r in answer_rows(build_test_set()) if r["case_type"] == "hard"}
    assert cases == {"light-use", "interval-worker", "protected", "late-arrival", "scaled-to-zero",
                     "occasional-job", "new-pvc-waiting", "shared-pvc", "leftover-with-pvc",
                     "statefulset-scale-down", "crashed-pod", "slow-interval", "quiet-web-server",
                     "statefulset-deleted", "deployment-scaled-to-zero"}


def test_new_hard_case_answers_and_manifests():
    ts = build_test_set()
    rows = {r["name"]: r for r in answer_rows(ts)}
    assert rows["crashed-pod"]["expected_7"] == "remove"           # failed leftover
    assert rows["data-app-gone-0"]["expected_7"] == "remove"       # StatefulSet deleted, PVC kept
    for keep in ("slow-worker", "quiet-web", "deploy-data"):
        assert {rows[keep][f"expected_{t}"] for t in (3, 7, 14)} == {"keep"}
    kinds = {(o["kind"], o["metadata"]["name"]) for o in ts.objects}
    assert ("Service", "quiet-web") in kinds and ("Deployment", "web-off") in kinds
    crashed = next(o for o in ts.objects if o["metadata"]["name"] == "crashed-pod")
    assert crashed["spec"]["restartPolicy"] == "Never"
    assert ts.delete_after == ["app-gone"] and ts.scale_deployments_after == {"web-off": 0}
    assert "crashed-pod" in ts.may_fail


def test_hard_case_answers_match_methodology_table():
    rows = {r["name"]: r for r in answer_rows(build_test_set())}
    assert rows["shared-leftover"]["expected_7"] == "remove" and rows["shared-data"]["expected_7"] == "keep"
    assert rows["own-leftover"]["expected_7"] == "remove" and rows["own-data"]["expected_7"] == "remove"
    assert rows["data-app-down-1"]["expected_7"] == "remove" and rows["data-app-off-0"]["expected_7"] == "keep"
    assert rows["late-pvc"]["modes"] == "delete"


def test_manifests_carry_age_labels_and_names_are_unique():
    ts = build_test_set("ns1", "standard")
    names = [(o["kind"], o["metadata"]["name"]) for o in ts.objects]
    assert len(names) == len(set(names))
    for o in ts.objects:
        assert AGE_LABEL in o["metadata"]["labels"]
        assert o["metadata"]["namespace"] == "ns1"
    pvcs = [o for o in ts.objects if o["kind"] == "PersistentVolumeClaim"]
    assert all(p["spec"]["storageClassName"] == "standard" for p in pvcs)


def test_protected_and_late_arrival_manifests():
    ts = build_test_set()
    protected = next(o for o in ts.objects if o["metadata"]["name"] == "protected-idle")
    assert protected["metadata"]["labels"][PROTECT_LABEL] == "true"
    late = late_arrival_manifest("cleanup-test")
    assert late["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] == "late-pvc"

"""The experiment runner calls the steps in the right order (no cluster needed)."""
import experiment.__main__ as ex


def fake_run(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ex, "build_test_set", lambda a: calls.append("build"))
    monkeypatch.setattr(ex, "wait_for_cpu_readings", lambda a: calls.append("wait"))
    monkeypatch.setattr(ex, "run_cleaner", lambda a, c, l, r: calls.append(f"{c}-{l}"))
    monkeypatch.setattr(ex, "run_all_limits_once", lambda a, c, r: calls.append(f"{c}-all"))
    monkeypatch.setattr(ex, "step", lambda cmd, check=True: calls.append("reset") or 0)
    return calls


def test_test_only_watches_once_for_all_limits(monkeypatch, tmp_path):
    calls = fake_run(monkeypatch, tmp_path)
    ex.main(["--cluster-name", "local", "--limits", "3", "7", "--cleaners", "pattern", "extended"])
    assert calls == ["build", "wait", "pattern-all", "extended-all", "reset"]


def test_separate_runs_keeps_old_behaviour(monkeypatch, tmp_path):
    calls = fake_run(monkeypatch, tmp_path)
    ex.main(["--cluster-name", "local", "--limits", "3", "7", "--cleaners", "pattern", "extended",
             "--separate-runs"])
    assert calls == ["build", "wait", "pattern-3", "extended-3", "pattern-7", "extended-7", "reset"]


def test_delete_mode_rebuilds_before_every_run(monkeypatch, tmp_path):
    calls = fake_run(monkeypatch, tmp_path)
    ex.main(["--cluster-name", "eks", "--mode", "delete", "--limits", "7", "--repeats", "2",
             "--cleaners", "extended"])
    assert calls == ["build", "wait", "extended-7", "build", "wait", "extended-7", "reset"]

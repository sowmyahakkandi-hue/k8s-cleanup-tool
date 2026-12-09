"""Version 2: PVCs that an application still plans to use are kept."""
from kubernetes import client

from cleanup_tool.config import Settings
from cleanup_tool.main import run
from tests.fakes import FakeCore, FakeMetrics, make_pod, make_pvc

NO_SLEEP = lambda s: None
NS = "cleanup-test"


class Items:
    def __init__(self, items):
        self.items = items


def meta(name):
    return client.V1ObjectMeta(name=name, namespace=NS)


def pod_template(pvc=None):
    vols = [client.V1Volume(name="d", persistent_volume_claim=client.V1PersistentVolumeClaimVolumeSource(
        claim_name=pvc))] if pvc else []
    return client.V1PodTemplateSpec(spec=client.V1PodSpec(containers=[client.V1Container(name="c")], volumes=vols))


def statefulset(name, replicas):
    return client.V1StatefulSet(metadata=meta(name), spec=client.V1StatefulSetSpec(
        replicas=replicas, selector=client.V1LabelSelector(), service_name=name, template=pod_template(),
        volume_claim_templates=[client.V1PersistentVolumeClaim(metadata=client.V1ObjectMeta(name="data"))]))


def job(name, pvc):
    return client.V1Job(metadata=meta(name), spec=client.V1JobSpec(template=pod_template(pvc)))


def cronjob(name, pvc):
    return client.V1CronJob(metadata=meta(name), spec=client.V1CronJobSpec(
        schedule="0 * * * *", job_template=client.V1JobTemplateSpec(spec=client.V1JobSpec(template=pod_template(pvc)))))


class FakeApps:
    def __init__(self, sts=(), deployments=()):
        self.sts, self.dep = list(sts), list(deployments)

    def list_namespaced_stateful_set(self, ns):
        return Items([o for o in self.sts if o.metadata.namespace == ns])

    def list_stateful_set_for_all_namespaces(self):
        return Items(self.sts)

    def list_namespaced_deployment(self, ns):
        return Items(self.dep)

    def list_deployment_for_all_namespaces(self):
        return Items(self.dep)

    def list_namespaced_daemon_set(self, ns):
        return Items([])

    def list_daemon_set_for_all_namespaces(self):
        return Items([])


class FakeBatch:
    def __init__(self, jobs=(), cronjobs=()):
        self.jobs, self.cron = list(jobs), list(cronjobs)

    def list_namespaced_job(self, ns):
        return Items(self.jobs)

    def list_job_for_all_namespaces(self):
        return Items(self.jobs)

    def list_namespaced_cron_job(self, ns):
        return Items(self.cron)

    def list_cron_job_for_all_namespaces(self):
        return Items(self.cron)


def settings(tmp_path, **kw):
    base = dict(time_limit_days=7, watch_period_minutes=1, readings=3, mode="test-only", namespaces=[NS],
                use_simulated_age=True, delete_wait_seconds=5, log_file=str(tmp_path / "log.csv"))
    base.update(kw)
    return Settings(**base).validate()


def cluster():
    pvcs = [make_pvc("data-app-off-0", age_days=20), make_pvc("data-app-down-0", age_days=20),
            make_pvc("data-app-down-1", age_days=20), make_pvc("job-data", age_days=20),
            make_pvc("cron-data", age_days=20), make_pvc("orphan", age_days=20)]
    apps = FakeApps(sts=[statefulset("app-off", 0), statefulset("app-down", 1)])
    batch = FakeBatch(jobs=[job("occasional-job", "job-data")], cronjobs=[cronjob("nightly", "cron-data")])
    return FakeCore([], pvcs), apps, batch


def outcomes(decisions):
    return {d.name: (d.outcome, d.rule) for d in decisions}


def test_v2_keeps_pvcs_that_applications_still_plan_to_use(tmp_path):
    core, apps, batch = cluster()
    d = outcomes(run(core, FakeMetrics({}), settings(tmp_path), sleep=NO_SLEEP, apps=apps, batch=batch)[0])
    assert d["data-app-off-0"] == ("kept", "workload-claim")      # app paused, not gone
    assert d["data-app-down-0"] == ("kept", "workload-claim")     # copy 0 still runs
    assert d["job-data"] == ("kept", "workload-claim")
    assert d["cron-data"] == ("kept", "workload-claim")
    assert d["data-app-down-1"][0] == "would-remove"              # scale-down leftover is still found
    assert d["orphan"][0] == "would-remove"


def test_v1_has_no_workload_check(tmp_path):
    core, apps, batch = cluster()
    d = outcomes(run(core, FakeMetrics({}), settings(tmp_path, rules="extended-v1"), sleep=NO_SLEEP,
                     apps=apps, batch=batch)[0])
    assert d["data-app-off-0"][0] == "would-remove"
    assert d["job-data"][0] == "would-remove"


def test_statefulset_deleted_means_its_pvcs_are_leftovers(tmp_path):
    core, _, batch = cluster()
    d = outcomes(run(core, FakeMetrics({}), settings(tmp_path), sleep=NO_SLEEP, apps=FakeApps(), batch=batch)[0])
    assert d["data-app-off-0"][0] == "would-remove"


def test_similar_name_is_not_mistaken_for_a_statefulset_pvc(tmp_path):
    core = FakeCore([], [make_pvc("data-app-off-backup", age_days=20)])
    apps = FakeApps(sts=[statefulset("app-off", 0)])
    d = outcomes(run(core, FakeMetrics({}), settings(tmp_path), sleep=NO_SLEEP, apps=apps, batch=FakeBatch())[0])
    assert d["data-app-off-backup"][0] == "would-remove"


def test_recheck_keeps_pvc_when_a_job_starts_referring_to_it(tmp_path):
    core = FakeCore([], [make_pvc("late", age_days=20)])
    batch = FakeBatch()
    s = settings(tmp_path, mode="delete", pre_delete_hook=None)
    import cleanup_tool.action as action
    original = action.Actor.apply

    def apply_with_change(self, pods_d, pvcs_d):
        batch.jobs.append(job("new-job", "late"))      # a job appears just before removal
        return original(self, pods_d, pvcs_d)
    action.Actor.apply = apply_with_change
    try:
        d = run(core, FakeMetrics({}), s, sleep=NO_SLEEP, apps=FakeApps(), batch=batch)[0]
    finally:
        action.Actor.apply = original
    late = next(x for x in d if x.name == "late")
    assert late.outcome == "kept" and "Job new-job" in late.reason
    assert core.calls == []


def test_pod_rules_unchanged_by_v2(tmp_path):
    core = FakeCore([make_pod("idle", age_days=20), make_pod("busy", age_days=20)], [])
    d = outcomes(run(core, FakeMetrics({"idle": 0, "busy": 80}), settings(tmp_path), sleep=NO_SLEEP,
                     apps=FakeApps(), batch=FakeBatch())[0])
    assert d["idle"][0] == "would-remove" and d["busy"][0] == "kept"

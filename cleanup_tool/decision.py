"""Layer 3 - Decision Layer (rules).

Pure functions with no cluster access, so every rule can be unit tested.

  Idle pod:     older than the time limit AND every CPU reading below the cut-off.
  Orphaned PVC: older than the time limit AND no active pod uses it
                (no pod at all, or only pods that are themselves marked idle)
                AND (v2) no application still plans to use it:
                  - a StatefulSet scaled to zero keeps all its PVCs (the app is paused, not gone);
                  - a StatefulSet keeps the PVCs of copies it still runs (ordinal < replicas);
                    PVCs of copies removed by a scale-down are leftovers;
                  - a PVC named in a Deployment, DaemonSet, Job or CronJob pod template is kept.

The tool keeps a resource whenever it is unsure (NFR1): protected resources,
pods with an owner, pods that are not running and pods with missing CPU data
are never marked.
"""
from .models import Decision

USING_PHASES = {"Pending", "Running", "Unknown"}   # pods in these phases still hold their PVC


def is_protected(namespace, labels, s):
    if namespace in s.protected_namespaces:
        return True, f"namespace '{namespace}' is protected"
    if str((labels or {}).get(s.protect_label, "")).lower() == "true":
        return True, f"has label {s.protect_label}=true"
    return False, ""


def _pod(p, marked, rule, reason):
    return Decision("pod", p.namespace, p.name, p.uid, round(p.age_days, 2), marked, rule, reason,
                    list(p.cpu_readings))


def decide_pod(p, s):
    protected, why = is_protected(p.namespace, p.labels, s)
    if protected:
        return _pod(p, False, "protected", why)
    if p.has_owner:
        # Deleting it would only make its controller create a new one (out of scope).
        return _pod(p, False, "has-owner", "created by a controller (Deployment, Job, ...)")
    if p.phase != "Running":
        return _pod(p, False, "not-running", f"phase is {p.phase}")
    if p.age_days <= s.time_limit_days:
        return _pod(p, False, "too-young", f"age {p.age_days:.1f} d is not over the {s.time_limit_days}-day limit")
    if not p.cpu_readings or any(r is None for r in p.cpu_readings):
        return _pod(p, False, "missing-cpu-data", "at least one CPU reading was missing")
    peak = max(p.cpu_readings)
    if peak >= s.cpu_cutoff_millicores:
        return _pod(p, False, "active", f"peak CPU {peak:.2f}m reached the {s.cpu_cutoff_millicores}m cut-off")
    return _pod(p, True, "idle-pod",
                f"older than {s.time_limit_days} d and all {len(p.cpu_readings)} readings below "
                f"{s.cpu_cutoff_millicores}m (peak {peak:.2f}m)")


def workload_claim(c, workloads):
    """v2: return a reason if an application still plans to use this PVC, else None."""
    if not workloads:
        return None
    for (ns, name), (replicas, templates) in workloads["statefulsets"].items():
        if ns != c.namespace:
            continue
        for t in templates:
            prefix = f"{t}-{name}-"
            rest = c.name[len(prefix):]
            if c.name.startswith(prefix) and rest.isdigit():
                ordinal = int(rest)
                if replicas == 0:
                    return f"StatefulSet {name} is scaled to zero; its storage is kept for when it starts again"
                if ordinal < replicas:
                    return f"belongs to copy {ordinal} of StatefulSet {name}, which still runs {replicas} copies"
                return None   # copy removed by a scale-down: a real leftover
    owner = workloads["template_claims"].get((c.namespace, c.name))
    if owner:
        return f"named in the pod template of {owner}, which will use it when it runs"
    return None


def decide_pvc(c, pods, idle_pod_keys, s, workloads=None):
    def d(marked, rule, reason):
        return Decision("pvc", c.namespace, c.name, c.uid, round(c.age_days, 2), marked, rule, reason)

    protected, why = is_protected(c.namespace, c.labels, s)
    if protected:
        return d(False, "protected", why)
    if c.age_days <= s.time_limit_days:
        return d(False, "too-young", f"age {c.age_days:.1f} d is not over the {s.time_limit_days}-day limit")
    users = [p for p in pods
             if p.namespace == c.namespace and c.name in p.pvc_names and p.phase in USING_PHASES]
    active = [p.name for p in users if p.key not in idle_pod_keys]
    if active:
        return d(False, "in-use", "used by active pod(s): " + ", ".join(active))
    planned = workload_claim(c, workloads)
    if planned:
        return d(False, "workload-claim", planned)
    if users:
        return d(True, "orphaned-pvc", "only used by idle pod(s) that will be removed first: "
                 + ", ".join(p.name for p in users))
    return d(True, "orphaned-pvc", f"older than {s.time_limit_days} d and no pod uses it")


# ---------------------------------------------------------------- baseline
# Garbage Collection pattern of Maia et al. (2026), Sections 6.5 and 6.8:
# resources are removed once they are older than a set time limit (time to live),
# and storage is removed when no service uses it. There is no activity check,
# no re-check and no special ordering. System namespaces and the protect label
# are still respected, since the pattern asks for administrator control (6.4).

def decide_pod_pattern(p, s):
    protected, why = is_protected(p.namespace, p.labels, s)
    if protected:
        return _pod(p, False, "protected", why)
    if p.has_owner:
        return _pod(p, False, "has-owner", "handled by its owner (cascading deletion)")
    if p.age_days <= s.time_limit_days:
        return _pod(p, False, "too-young", f"age {p.age_days:.1f} d is not over the {s.time_limit_days}-day limit")
    return _pod(p, True, "pattern-ttl", f"older than the {s.time_limit_days}-day time limit")


def decide_pvc_pattern(c, pods, s):
    def d(marked, rule, reason):
        return Decision("pvc", c.namespace, c.name, c.uid, round(c.age_days, 2), marked, rule, reason)

    protected, why = is_protected(c.namespace, c.labels, s)
    if protected:
        return d(False, "protected", why)
    if c.age_days <= s.time_limit_days:
        return d(False, "too-young", f"age {c.age_days:.1f} d is not over the {s.time_limit_days}-day limit")
    users = [p.name for p in pods
             if p.namespace == c.namespace and c.name in p.pvc_names and p.phase in USING_PHASES]
    if users:
        return d(False, "in-use", "used by pod(s): " + ", ".join(users))
    return d(True, "pattern-ttl", f"older than the {s.time_limit_days}-day time limit and not used by any pod")


def decide(pods, pvcs, s, workloads=None):
    if s.rules == "pattern":
        return [decide_pod_pattern(p, s) for p in pods], [decide_pvc_pattern(c, pods, s) for c in pvcs]
    pod_decisions = [decide_pod(p, s) for p in pods]
    idle_keys = {(x.namespace, x.name) for x in pod_decisions if x.marked}
    wl = workloads if s.rules == "extended" else None      # extended-v1 = no workload check
    pvc_decisions = [decide_pvc(c, pods, idle_keys, s, wl) for c in pvcs]
    return pod_decisions, pvc_decisions

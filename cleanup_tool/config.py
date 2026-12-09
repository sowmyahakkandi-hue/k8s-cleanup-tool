"""Layer 1 - Input Layer.

Reads the settings file, checks it, and connects to the chosen cluster
(local, EKS or AKS) through a kubectl context.
"""
from dataclasses import dataclass, field
from typing import List, Optional

import yaml

ALLOWED_TIME_LIMITS = (3, 7, 14)
DEFAULT_PROTECTED = ["kube-system", "kube-public", "kube-node-lease"]


@dataclass
class Settings:
    time_limit_days: int
    cpu_cutoff_millicores: float = 5.0
    watch_period_minutes: float = 10.0
    readings: int = 5
    mode: str = "test-only"                        # "test-only" or "delete"
    protected_namespaces: List[str] = field(default_factory=lambda: list(DEFAULT_PROTECTED))
    protect_label: str = "cleanup/do-not-delete"   # any resource with this label set to "true" is skipped
    namespaces: Optional[List[str]] = None          # None = all namespaces
    use_simulated_age: bool = False                 # experiment only: read age from a label
    simulated_age_label: str = "cleanup-test/age-days"
    delete_wait_seconds: int = 120                  # how long to wait for a pod to disappear
    log_file: str = "decision_log.csv"
    cluster_name: str = "local"
    rules: str = "extended"                         # "extended" (this tool, v2), "extended-v1" (no workload check) or "pattern" (base-paper baseline)
    pre_delete_hook: Optional[str] = None           # experiment only: command run just before deletions

    def validate(self):
        errors = []
        if self.time_limit_days not in ALLOWED_TIME_LIMITS:
            errors.append(f"time_limit_days must be one of {ALLOWED_TIME_LIMITS}, got {self.time_limit_days}")
        if self.mode not in ("test-only", "delete"):
            errors.append(f"mode must be 'test-only' or 'delete', got {self.mode!r}")
        if self.rules not in ("extended", "extended-v1", "pattern"):
            errors.append(f"rules must be 'extended', 'extended-v1' or 'pattern', got {self.rules!r}")
        if self.readings < 2:
            errors.append("readings must be at least 2 so activity is checked over time")
        if self.watch_period_minutes <= 0:
            errors.append("watch_period_minutes must be greater than 0")
        if self.cpu_cutoff_millicores < 0:
            errors.append("cpu_cutoff_millicores cannot be negative")
        if errors:
            raise ValueError("Invalid settings:\n  - " + "\n  - ".join(errors))
        return self

    @property
    def interval_seconds(self):
        """Gap between two CPU readings, so the readings cover the whole watch period."""
        return self.watch_period_minutes * 60 / (self.readings - 1)


def load_settings(path, **overrides):
    with open(path) as f:
        raw = yaml.safe_load(f) or {}
    raw.update({k: v for k, v in overrides.items() if v is not None})
    known = set(Settings.__dataclass_fields__)
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"Unknown settings: {sorted(unknown)}")
    return Settings(**raw).validate()


def connect(context=None):
    """Return Kubernetes API clients for the given kubectl context."""
    from kubernetes import client, config as kconfig
    kconfig.load_kube_config(context=context)
    return client.CoreV1Api(), client.CustomObjectsApi()

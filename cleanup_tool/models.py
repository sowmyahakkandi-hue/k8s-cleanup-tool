"""Plain data objects shared by all layers of the tool."""
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class PodInfo:
    namespace: str
    name: str
    uid: str
    age_days: float
    phase: str                                   # Pending, Running, Succeeded, Failed, Unknown
    labels: Dict[str, str] = field(default_factory=dict)
    has_owner: bool = False                      # created by a Deployment, Job, StatefulSet, ...
    pvc_names: List[str] = field(default_factory=list)
    cpu_readings: List[Optional[float]] = field(default_factory=list)   # millicores, None = missing

    @property
    def key(self):
        return (self.namespace, self.name)


@dataclass
class PVCInfo:
    namespace: str
    name: str
    uid: str
    age_days: float
    labels: Dict[str, str] = field(default_factory=dict)
    volume_name: Optional[str] = None

    @property
    def key(self):
        return (self.namespace, self.name)


@dataclass
class Decision:
    kind: str            # "pod" or "pvc"
    namespace: str
    name: str
    uid: str
    age_days: float
    marked: bool         # True = marked for removal by the rules
    rule: str            # idle-pod, orphaned-pvc, protected, too-young, ...
    reason: str          # human readable explanation
    cpu_readings: List[Optional[float]] = field(default_factory=list)
    outcome: str = ""    # removed, would-remove, kept, error
    error: str = ""
    duration_ms: int = 0

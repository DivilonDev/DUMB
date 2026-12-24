"""Read-only resource pressure sampling and reversible DUMB work admission."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import posixpath
import threading
import time

import psutil

from utils.notifications import notify_event

DEFAULT_RESOURCE_PROTECTION = {
    "enabled": True,
    "sample_interval_sec": 5,
    "enter_samples": 3,
    "recovery_seconds": 120,
    "warning_memory_percent": 85,
    "critical_memory_percent": 92,
    "defer_scheduled_updates": True,
    "defer_scheduled_backups": True,
    "limit_preinstall_parallelism": True,
}

_PRESSURE_WORK = {
    "api": "defer_scheduled_updates",
    "update": "defer_scheduled_updates",
    "symlink_backup": "defer_scheduled_backups",
    "installation_backup": "defer_scheduled_backups",
}


@dataclass(frozen=True)
class ResourceSample:
    source: str = "unknown"
    observed_at: float = 0.0
    memory_percent: float | None = None
    memory_available_bytes: int | None = None
    memory_limit_bytes: int | None = None
    swap_used_bytes: int | None = None
    swap_percent: float | None = None
    cpu_percent: float | None = None
    psi: dict = field(default_factory=dict)
    event_deltas: dict = field(default_factory=dict)
    cpu_throttled_percent: float | None = None

    @property
    def known(self):
        return self.source != "unknown"


def _unescape_mount_path(value):
    for escaped, decoded in (
        ("\\040", " "),
        ("\\011", "\t"),
        ("\\012", "\n"),
        ("\\134", "\\"),
    ):
        value = value.replace(escaped, decoded)
    return value


def _parse_proc_cgroup(contents):
    memberships = {}
    for line in contents.splitlines():
        hierarchy, separator, remainder = line.partition(":")
        if not separator:
            continue
        controllers, separator, path = remainder.partition(":")
        if not separator or not path.startswith("/"):
            continue
        names = {name for name in controllers.split(",") if name}
        if hierarchy == "0" and not names:
            memberships["v2"] = path
        for name in names:
            memberships[name] = path
    return memberships


def _parse_mountinfo(contents):
    mounts = []
    for line in contents.splitlines():
        left, separator, right = line.partition(" - ")
        if not separator:
            continue
        before, after = left.split(), right.split()
        if len(before) < 6 or len(after) < 3:
            continue
        mounts.append(
            {
                "root": _unescape_mount_path(before[3]),
                "point": _unescape_mount_path(before[4]),
                "options": set(before[5].split(",")) | set(after[2].split(",")),
                "filesystem": after[0],
            }
        )
    return mounts


def _cgroup_path(mount, membership):
    """Resolve a process cgroup below a visible mount without escaping it."""
    member = posixpath.normpath(membership)
    root = posixpath.normpath(mount["root"])
    point = posixpath.normpath(mount["point"])
    if not member.startswith("/") or not point.startswith("/"):
        return None
    if ".." in member.split("/") or ".." in root.split("/"):
        return None
    if member == "/":
        relative = ""
    elif root == "/":
        relative = member.lstrip("/")
    elif member == root:
        relative = ""
    elif member.startswith(root.rstrip("/") + "/"):
        relative = member[len(root.rstrip("/") + "/") :]
    else:
        return None
    candidate = posixpath.normpath(posixpath.join(point, relative))
    if candidate != point and not candidate.startswith(point.rstrip("/") + "/"):
        return None
    return candidate


def resolve_cgroup_paths(proc_cgroup, mountinfo):
    memberships = _parse_proc_cgroup(proc_cgroup)
    result = {}
    for mount in _parse_mountinfo(mountinfo):
        if mount["filesystem"] == "cgroup2" and "v2" in memberships:
            result["v2"] = _cgroup_path(mount, memberships["v2"])
        if mount["filesystem"] != "cgroup":
            continue
        for controller in ("memory", "cpu", "cpuacct"):
            if controller in mount["options"] and controller in memberships:
                result[controller] = _cgroup_path(mount, memberships[controller])
    return {key: value for key, value in result.items() if value is not None}


def _parse_key_values(contents):
    values = {}
    for line in contents.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            number = int(parts[1])
        except ValueError:
            continue
        if number >= 0:
            values[parts[0]] = number
    return values


def _parse_psi(contents):
    result = {}
    for line in contents.splitlines():
        parts = line.split()
        if not parts or parts[0] not in {"some", "full"}:
            continue
        values = {}
        for part in parts[1:]:
            key, separator, raw = part.partition("=")
            if separator and key in {"avg10", "avg60", "avg300"}:
                try:
                    value = float(raw)
                except ValueError:
                    continue
                if math.isfinite(value) and value >= 0:
                    values[key] = value
        if values:
            result[parts[0]] = values
    return result


def _integer(read_text, path, *, allow_max=False):
    try:
        raw = read_text(path).strip()
    except (OSError, UnicodeError, ValueError):
        return None
    if allow_max and raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


class ResourceSampler:
    """Sample current cgroup signals, otherwise host signals with host provenance."""

    def __init__(self, read_text=None, wall_clock=time.time):
        self._read_text = read_text or self._read_file
        self._wall_clock = wall_clock
        self._previous_counters = {}

    @staticmethod
    def _read_file(path):
        with open(path, encoding="utf-8") as handle:
            return handle.read(65537)

    def _text(self, path):
        try:
            contents = self._read_text(path)
        except (OSError, UnicodeError, ValueError):
            return ""
        return contents if isinstance(contents, str) and len(contents) <= 65536 else ""

    def _cgroup_paths(self):
        cgroup = self._text("/proc/self/cgroup")
        mountinfo = self._text("/proc/self/mountinfo")
        if not cgroup or not mountinfo:
            return {}
        return resolve_cgroup_paths(cgroup, mountinfo)

    def _psi(self, base, resource):
        return _parse_psi(self._text(posixpath.join(base, resource + ".pressure")))

    def _event_deltas(self, key, counters):
        previous = self._previous_counters.get(key, {})
        deltas = {
            name: max(0, value - previous.get(name, value))
            for name, value in counters.items()
        }
        self._previous_counters[key] = counters
        return deltas

    def _cpu_throttled(self, key, counters):
        periods = counters.get("nr_periods")
        throttled = counters.get("nr_throttled")
        if periods is None or throttled is None:
            return None
        previous = self._previous_counters.get(key)
        self._previous_counters[key] = (periods, throttled)
        if previous is None:
            return None
        period_delta = periods - previous[0]
        throttled_delta = throttled - previous[1]
        if period_delta <= 0 or throttled_delta < 0:
            return None
        return min(100.0, 100.0 * throttled_delta / period_delta)

    @staticmethod
    def _memory_values(current, limit, inactive):
        if current is None or limit is None or limit <= 0:
            return None, None
        available = max(0, limit - max(0, current - max(0, inactive)))
        return available, max(0.0, min(100.0, 100.0 * (limit - available) / limit))

    def sample(self):
        paths = self._cgroup_paths()
        if paths.get("v2"):
            sample = self._sample_v2(paths["v2"])
            if sample.known:
                return sample
        if paths.get("memory") or paths.get("cpu") or paths.get("cpuacct"):
            sample = self._sample_v1(paths)
            if sample.known:
                return sample
        return self._sample_host()

    def _sample_v2(self, base):
        current = _integer(self._read_text, posixpath.join(base, "memory.current"))
        limit = _integer(
            self._read_text, posixpath.join(base, "memory.max"), allow_max=True
        )
        memory_stat = _parse_key_values(self._text(posixpath.join(base, "memory.stat")))
        available, percent = self._memory_values(
            current, limit, memory_stat.get("inactive_file", 0)
        )
        event_text = self._text(posixpath.join(base, "memory.events.local"))
        if not event_text:
            event_text = self._text(posixpath.join(base, "memory.events"))
        events = _parse_key_values(event_text)
        swap_used = _integer(
            self._read_text, posixpath.join(base, "memory.swap.current")
        )
        swap_limit = _integer(
            self._read_text, posixpath.join(base, "memory.swap.max"), allow_max=True
        )
        swap_percent = (
            max(0.0, min(100.0, 100.0 * swap_used / swap_limit))
            if swap_used is not None and swap_limit
            else None
        )
        psi = {
            name: parsed
            for name in ("cpu", "memory", "io")
            if (parsed := self._psi(base, name))
        }
        cpu_stats = _parse_key_values(self._text(posixpath.join(base, "cpu.stat")))
        has_data = current is not None or bool(cpu_stats) or bool(psi)
        return ResourceSample(
            source="cgroup-v2" if has_data else "unknown",
            observed_at=self._wall_clock(),
            memory_percent=percent,
            memory_available_bytes=available,
            memory_limit_bytes=limit,
            swap_used_bytes=swap_used,
            swap_percent=swap_percent,
            psi=psi,
            event_deltas=self._event_deltas("v2-memory", events),
            cpu_throttled_percent=self._cpu_throttled("v2-cpu", cpu_stats),
        )

    def _sample_v1(self, paths):
        memory_base = paths.get("memory")
        cpu_base = paths.get("cpu") or paths.get("cpuacct")
        current = limit = available = percent = swap_used = swap_percent = None
        events = {}
        if memory_base:
            current = _integer(
                self._read_text,
                posixpath.join(memory_base, "memory.usage_in_bytes"),
            )
            raw_limit = _integer(
                self._read_text, posixpath.join(memory_base, "memory.limit_in_bytes")
            )
            limit = raw_limit if raw_limit is not None and raw_limit < 1 << 60 else None
            memory_stat = _parse_key_values(
                self._text(posixpath.join(memory_base, "memory.stat"))
            )
            available, percent = self._memory_values(
                current,
                limit,
                memory_stat.get(
                    "total_inactive_file", memory_stat.get("inactive_file", 0)
                ),
            )
            memsw = _integer(
                self._read_text,
                posixpath.join(memory_base, "memory.memsw.usage_in_bytes"),
            )
            if memsw is not None and current is not None:
                swap_used = max(0, memsw - current)
                memsw_limit = _integer(
                    self._read_text,
                    posixpath.join(memory_base, "memory.memsw.limit_in_bytes"),
                )
                if memsw_limit is not None and memsw_limit < 1 << 60:
                    swap_limit = max(0, memsw_limit - (limit or 0))
                    if swap_limit:
                        swap_percent = max(
                            0.0, min(100.0, 100.0 * swap_used / swap_limit)
                        )
            failcnt = _integer(
                self._read_text, posixpath.join(memory_base, "memory.failcnt")
            )
            if failcnt is not None:
                events = self._event_deltas("v1-memory", {"failcnt": failcnt})
        cpu_stats = (
            _parse_key_values(self._text(posixpath.join(cpu_base, "cpu.stat")))
            if cpu_base
            else {}
        )
        has_data = current is not None or bool(cpu_stats)
        return ResourceSample(
            source="cgroup-v1" if has_data else "unknown",
            observed_at=self._wall_clock(),
            memory_percent=percent,
            memory_available_bytes=available,
            memory_limit_bytes=limit,
            swap_used_bytes=swap_used,
            swap_percent=swap_percent,
            event_deltas=events,
            cpu_throttled_percent=self._cpu_throttled("v1-cpu", cpu_stats),
        )

    def _sample_host(self):
        try:
            memory = psutil.virtual_memory()
            swap = psutil.swap_memory()
            total, available = int(memory.total), int(memory.available)
            if total <= 0 or available < 0:
                raise ValueError("Host memory counters are invalid.")
            psi = {
                name: parsed
                for name in ("cpu", "memory", "io")
                if (parsed := _parse_psi(self._text(f"/proc/pressure/{name}")))
            }
            return ResourceSample(
                source="host",
                observed_at=self._wall_clock(),
                memory_percent=max(
                    0.0, min(100.0, 100.0 * (total - available) / total)
                ),
                memory_available_bytes=available,
                memory_limit_bytes=total,
                swap_used_bytes=int(swap.used),
                swap_percent=float(swap.percent),
                cpu_percent=float(psutil.cpu_percent(interval=None)),
                psi=psi,
            )
        except (AttributeError, OSError, TypeError, ValueError):
            return ResourceSample(source="unknown", observed_at=self._wall_clock())


class ResourceGuard:
    """Hysteretic state machine; it only defers work that has not started."""

    def __init__(self, config_manager=None, sampler=None, monotonic=time.monotonic):
        self.config_manager = config_manager
        self.sampler = sampler or ResourceSampler()
        self._monotonic = monotonic
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._sample = ResourceSample()
        self._state = "unknown"
        self._high_samples = 0
        self._critical_samples = 0
        self._below_since = None
        self._reason = "Resource pressure has not been sampled yet."
        self._notified_condition_key = None

    def _settings(self):
        settings = DEFAULT_RESOURCE_PROTECTION.copy()
        manager = self.config_manager
        if isinstance(manager, dict):
            dumb = manager.get("dumb", {})
        else:
            dumb = manager.get("dumb", {}) if hasattr(manager, "get") else {}
        custom = dumb.get("resource_protection", {}) if isinstance(dumb, dict) else {}
        if isinstance(custom, dict):
            settings.update(custom)
        return settings

    @staticmethod
    def _pressure_level(sample, settings):
        if not sample.known:
            return "unknown", "No reliable resource sample is available."
        warning = float(settings.get("warning_memory_percent", 85))
        critical = float(settings.get("critical_memory_percent", 92))
        memory = sample.memory_percent
        psi = sample.psi
        mem_some = float(psi.get("memory", {}).get("some", {}).get("avg10", 0))
        mem_full = float(psi.get("memory", {}).get("full", {}).get("avg10", 0))
        cpu_some = float(psi.get("cpu", {}).get("some", {}).get("avg10", 0))
        io_some = float(psi.get("io", {}).get("some", {}).get("avg10", 0))
        swap = sample.swap_percent
        reasons = []
        if memory is not None and memory >= critical:
            reasons.append(f"memory {memory:.1f}% >= {critical:.1f}%")
        elif memory is not None and memory >= warning:
            reasons.append(f"memory {memory:.1f}% >= {warning:.1f}%")
        if mem_full >= 5:
            reasons.append(f"memory full PSI avg10 {mem_full:.1f}%")
        elif mem_some >= 5:
            reasons.append(f"memory some PSI avg10 {mem_some:.1f}%")
        if cpu_some >= 15:
            reasons.append(f"CPU some PSI avg10 {cpu_some:.1f}%")
        if io_some >= 20:
            reasons.append(f"I/O some PSI avg10 {io_some:.1f}%")
        if swap is not None and swap >= 80 and memory is not None and memory >= warning:
            reasons.append(f"swap use {swap:.1f}% while memory is under pressure")
        if sample.source == "host" and (sample.cpu_percent or 0) >= 95:
            reasons.append(f"host CPU use {sample.cpu_percent:.1f}%")
        if (sample.cpu_throttled_percent or 0) >= 50:
            reasons.append(f"CPU throttling {sample.cpu_throttled_percent:.1f}%")
        event = sample.event_deltas
        critical_event = any(
            event.get(name, 0) > 0 for name in ("max", "oom", "oom_kill", "failcnt")
        )
        high_event = event.get("high", 0) > 0
        if (
            critical_event
            or (memory is not None and memory >= critical)
            or mem_full >= 5
        ):
            if critical_event:
                reasons.append("cgroup memory-limit event increased")
            return "critical", "; ".join(reasons)
        if reasons or high_event:
            if high_event and not reasons:
                reasons.append("cgroup memory.high counter increased")
            return "elevated", "; ".join(reasons)
        return "normal", "Resource pressure is below protective thresholds."

    def observe(self, sample=None):
        sample = sample or self.sampler.sample()
        level, reason = self._pressure_level(sample, self._settings())
        now = self._monotonic()
        settings = self._settings()
        enter_samples = max(1, int(settings.get("enter_samples", 3)))
        recovery_seconds = max(1, int(settings.get("recovery_seconds", 120)))
        critical_samples = min(enter_samples, 2)
        with self._lock:
            previous_state = self._state
            self._sample = sample
            if level == "unknown":
                self._state = "unknown"
                self._high_samples = self._critical_samples = 0
                self._below_since = None
                self._reason = reason
            elif level == "critical":
                self._critical_samples += 1
                self._high_samples = max(1, self._high_samples)
                self._below_since = None
                if self._critical_samples >= critical_samples:
                    self._state = "critical"
                elif self._state == "unknown":
                    self._state = "normal"
            elif level == "elevated":
                self._high_samples += 1
                self._critical_samples = 0
                self._below_since = None
                if self._state == "critical":
                    pass
                elif self._high_samples >= enter_samples:
                    self._state = "elevated"
                elif self._state == "unknown":
                    self._state = "normal"
            else:
                self._high_samples = self._critical_samples = 0
                if self._state in {"elevated", "critical"}:
                    if self._below_since is None:
                        self._below_since = now
                    elif now - self._below_since >= recovery_seconds:
                        self._state = "normal"
                        self._below_since = None
                elif self._state == "unknown":
                    self._state = "normal"
            self._reason = reason
            status = self.status()
        self._notify_transition(previous_state, status)
        return status

    def _notify_transition(self, previous_state, status):
        current_state = status["state"]
        source = status["source"]
        cgroup_sample = source in {"cgroup-v1", "cgroup-v2"}

        if (
            current_state in {"elevated", "critical"}
            and current_state != previous_state
            and cgroup_sample
            and status["enabled"]
        ):
            condition_key = f"resource_guard:{current_state}"
            actions = [
                name.replace("_", " ")
                for name, active in status["eligible_actions"].items()
                if active
            ]
            action_summary = (
                "DUMB is applying these safeguards to new work: "
                f"{', '.join(actions)}."
                if actions
                else "No automatic work deferrals are enabled."
            )
            queued = notify_event(
                "resource.guard.pressure",
                "critical" if current_state == "critical" else "warning",
                f"DUMB resource pressure is {current_state}",
                f"Cgroup sample: {status['reason']} {action_summary} DUMB does not "
                "stop running services or jobs.",
                metadata={
                    "condition_key": condition_key,
                    "state": current_state,
                    "source": source,
                    "reason": status["reason"],
                },
            )
            if queued:
                self._notified_condition_key = condition_key
            return

        if current_state == "normal" and cgroup_sample and self._notified_condition_key:
            condition_key = self._notified_condition_key
            self._notified_condition_key = None
            notify_event(
                "recovery",
                "success",
                "DUMB resource pressure recovered",
                "Cgroup resource pressure stayed below the protective thresholds "
                "for the recovery interval. Deferred work can resume on the next "
                "scheduler pass; running services were not stopped.",
                metadata={
                    "condition_key": condition_key,
                    "recovered_event_type": "resource.guard.pressure",
                    "source": source,
                },
            )

    def status(self):
        with self._lock:
            settings = self._settings()
            pressure_active = self._state in {"elevated", "critical"}
            enabled = bool(settings.get("enabled", True))
            automation_eligible = bool(
                enabled
                and pressure_active
                and self._sample.source in {"cgroup-v1", "cgroup-v2"}
            )
            controls = {
                name: bool(settings.get(name, True))
                for name in (
                    "defer_scheduled_updates",
                    "defer_scheduled_backups",
                    "limit_preinstall_parallelism",
                )
            }
            active_actions = {
                "defer_scheduled_updates": bool(
                    automation_eligible and controls["defer_scheduled_updates"]
                ),
                "defer_scheduled_backups": bool(
                    automation_eligible and controls["defer_scheduled_backups"]
                ),
                "limit_preinstall_parallelism": bool(
                    automation_eligible and controls["limit_preinstall_parallelism"]
                ),
            }
            return {
                "enabled": enabled,
                "state": self._state,
                "source": self._sample.source,
                "reason": self._reason,
                "sample": asdict(self._sample),
                "defer_new_scheduled_work": bool(
                    enabled
                    and pressure_active
                    and self._sample.source in {"cgroup-v1", "cgroup-v2"}
                ),
                "pressure_active": pressure_active,
                "automation_eligible": automation_eligible,
                "eligible_actions": active_actions,
                "policy": {
                    "enabled": enabled,
                    "sample_interval_sec": settings.get("sample_interval_sec", 5),
                    "enter_samples": settings.get("enter_samples", 3),
                    "recovery_seconds": settings.get("recovery_seconds", 120),
                    "defer_scheduled_updates": controls["defer_scheduled_updates"],
                    "defer_scheduled_backups": controls["defer_scheduled_backups"],
                    "limit_preinstall_parallelism": controls[
                        "limit_preinstall_parallelism"
                    ],
                },
                "thresholds": {
                    "warning_memory_percent": settings.get(
                        "warning_memory_percent", 85
                    ),
                    "critical_memory_percent": settings.get(
                        "critical_memory_percent", 92
                    ),
                    "memory_psi_some_avg10_percent": 5,
                    "memory_psi_full_avg10_percent": 5,
                    "cpu_psi_some_avg10_percent": 15,
                    "io_psi_some_avg10_percent": 20,
                    "swap_percent_while_memory_pressure": 80,
                    "cpu_throttled_percent": 50,
                },
            }

    def defer_reason(self, work_kind):
        settings = self._settings()
        option = _PRESSURE_WORK.get(work_kind)
        if (
            not option
            or not settings.get("enabled", True)
            or not settings.get(option, True)
        ):
            return None
        with self._lock:
            if self._state not in {
                "elevated",
                "critical",
            } or self._sample.source not in {"cgroup-v1", "cgroup-v2"}:
                return None
            return {
                "state": self._state,
                "source": self._sample.source,
                "reason": self._reason,
            }

    def preinstall_worker_limit(self, worker_count):
        settings = self._settings()
        with self._lock:
            if (
                settings.get("enabled", True)
                and settings.get("limit_preinstall_parallelism", True)
                and self._sample.source in {"cgroup-v1", "cgroup-v2"}
                and self._state in {"elevated", "critical"}
            ):
                return 1
        return max(1, int(worker_count))

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
        self.observe()

        def monitor():
            while not self._stop.is_set():
                settings = self._settings()
                try:
                    interval = float(settings.get("sample_interval_sec", 5))
                except (TypeError, ValueError):
                    interval = 5.0
                if self._stop.wait(max(2.0, min(60.0, interval))):
                    return
                try:
                    self.observe()
                except Exception:
                    self.observe(
                        ResourceSample(source="unknown", observed_at=time.time())
                    )

        self._thread = threading.Thread(
            target=monitor, name="resource-pressure-monitor", daemon=True
        )
        self._thread.start()

    def shutdown(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2)


_GUARD = None
_GUARD_LOCK = threading.Lock()


def get_resource_guard(config_manager=None):
    global _GUARD
    with _GUARD_LOCK:
        if _GUARD is None:
            _GUARD = ResourceGuard(config_manager=config_manager)
        elif config_manager is not None and _GUARD.config_manager is None:
            _GUARD.config_manager = config_manager
        return _GUARD

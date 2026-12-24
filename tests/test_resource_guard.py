import unittest
from unittest.mock import patch

from utils.notifications import (
    STARTUP_SUPPRESSED_EVENT_TYPES,
    SUPPORTED_EVENT_TYPES,
    _startup_event_is_suppressed,
)
from utils.resource_guard import (
    ResourceGuard,
    ResourceSample,
    ResourceSampler,
    resolve_cgroup_paths,
)


class CgroupPathTests(unittest.TestCase):
    def test_resolves_cgroup_v2_membership_below_mount_root(self):
        paths = resolve_cgroup_paths(
            "0::/system.slice/dumb.service\n",
            "29 23 0:26 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n",
        )
        self.assertEqual(paths, {"v2": "/sys/fs/cgroup/system.slice/dumb.service"})

    def test_resolves_v1_controllers_and_escaped_mounts(self):
        paths = resolve_cgroup_paths(
            "2:memory:/docker/abc\n3:cpu,cpuacct:/docker/abc\n",
            "26 23 0:24 / /sys/fs/cgroup/cpu,cpuacct rw - cgroup cgroup rw,cpu,cpuacct\n"
            "27 23 0:25 / /sys/fs/cgroup/memory\\040group rw - cgroup cgroup rw,memory\n",
        )
        self.assertEqual(paths["cpu"], "/sys/fs/cgroup/cpu,cpuacct/docker/abc")
        self.assertEqual(paths["cpuacct"], paths["cpu"])
        self.assertEqual(paths["memory"], "/sys/fs/cgroup/memory group/docker/abc")

    def test_rejects_membership_outside_visible_mount_root(self):
        paths = resolve_cgroup_paths(
            "0::/different/container\n",
            "29 23 0:26 /tenant /sys/fs/cgroup rw - cgroup2 cgroup rw\n",
        )
        self.assertEqual(paths, {})


class ResourceSamplerTests(unittest.TestCase):
    def test_v2_sample_reports_cgroup_source_and_pressure(self):
        files = {
            "/proc/self/cgroup": "0::/dumb\n",
            "/proc/self/mountinfo": (
                "29 23 0:26 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n"
            ),
            "/sys/fs/cgroup/dumb/memory.current": "900\n",
            "/sys/fs/cgroup/dumb/memory.max": "1000\n",
            "/sys/fs/cgroup/dumb/memory.stat": "inactive_file 100\n",
            "/sys/fs/cgroup/dumb/memory.events.local": "high 2\nmax 0\noom 0\noom_kill 0\n",
            "/sys/fs/cgroup/dumb/memory.swap.current": "25\n",
            "/sys/fs/cgroup/dumb/memory.swap.max": "100\n",
            "/sys/fs/cgroup/dumb/cpu.stat": "nr_periods 100\nnr_throttled 60\n",
            "/sys/fs/cgroup/dumb/memory.pressure": (
                "some avg10=6.00 avg60=2.00 avg300=0.50 total=500\n"
            ),
            "/sys/fs/cgroup/dumb/cpu.pressure": (
                "some avg10=17.00 avg60=9.00 avg300=2.00 total=500\n"
            ),
        }

        def read_text(path):
            if path not in files:
                raise FileNotFoundError(path)
            return files[path]

        sampler = ResourceSampler(read_text=read_text, wall_clock=lambda: 10.0)
        first = sampler.sample()
        self.assertEqual(first.source, "cgroup-v2")
        self.assertEqual(first.memory_percent, 80.0)
        self.assertEqual(first.memory_available_bytes, 200)
        self.assertEqual(first.swap_percent, 25.0)
        self.assertEqual(first.psi["memory"]["some"]["avg10"], 6.0)
        self.assertEqual(first.event_deltas["high"], 0)

        files["/sys/fs/cgroup/dumb/memory.events.local"] = (
            "high 3\nmax 0\noom 0\noom_kill 0\n"
        )
        files["/sys/fs/cgroup/dumb/cpu.stat"] = "nr_periods 200\nnr_throttled 120\n"
        second = sampler.sample()
        self.assertEqual(second.event_deltas["high"], 1)
        self.assertEqual(second.cpu_throttled_percent, 60.0)

    def test_v1_sample_uses_v1_limit_counters_and_explicit_source(self):
        files = {
            "/proc/self/cgroup": "2:memory:/group\n3:cpu,cpuacct:/group\n",
            "/proc/self/mountinfo": (
                "26 23 0:24 / /sys/fs/cgroup/cpu,cpuacct rw - cgroup cgroup rw,cpu,cpuacct\n"
                "27 23 0:25 / /sys/fs/cgroup/memory\\040group rw - cgroup cgroup rw,memory\n"
            ),
            "/sys/fs/cgroup/cpu,cpuacct/group/cpu.stat": (
                "nr_periods 100\nnr_throttled 80\n"
            ),
            "/sys/fs/cgroup/memory group/group/memory.usage_in_bytes": "900\n",
            "/sys/fs/cgroup/memory group/group/memory.limit_in_bytes": "1000\n",
            "/sys/fs/cgroup/memory group/group/memory.stat": (
                "total_inactive_file 100\n"
            ),
            "/sys/fs/cgroup/memory group/group/memory.failcnt": "0\n",
            "/sys/fs/cgroup/memory group/group/memory.memsw.usage_in_bytes": "950\n",
            "/sys/fs/cgroup/memory group/group/memory.memsw.limit_in_bytes": "1200\n",
        }

        def read_text(path):
            if path not in files:
                raise FileNotFoundError(path)
            return files[path]

        sample = ResourceSampler(read_text=read_text).sample()
        self.assertEqual(sample.source, "cgroup-v1")
        self.assertEqual(sample.memory_percent, 80.0)
        self.assertEqual(sample.swap_percent, 25.0)
        self.assertEqual(sample.psi, {})

    def test_unknown_cgroup_and_unreadable_host_are_not_reported_as_host(self):
        def read_text(_path):
            raise FileNotFoundError

        sampler = ResourceSampler(read_text=read_text)
        with (
            patch("utils.resource_guard.psutil.virtual_memory", side_effect=OSError),
            patch("utils.resource_guard.psutil.swap_memory", side_effect=OSError),
        ):
            self.assertEqual(sampler.sample().source, "unknown")

    def test_host_fallback_has_host_provenance(self):
        def read_text(_path):
            raise FileNotFoundError

        with (
            patch(
                "utils.resource_guard.psutil.virtual_memory",
                return_value=type("Memory", (), {"total": 1000, "available": 300})(),
            ),
            patch(
                "utils.resource_guard.psutil.swap_memory",
                return_value=type("Swap", (), {"used": 5, "percent": 10})(),
            ),
            patch("utils.resource_guard.psutil.cpu_percent", return_value=20),
        ):
            sample = ResourceSampler(read_text=read_text).sample()
        self.assertEqual(sample.source, "host")
        self.assertEqual(sample.memory_percent, 70.0)
        self.assertEqual(sample.cpu_percent, 20.0)


class ResourceGuardTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.config = {
            "dumb": {
                "resource_protection": {
                    "enabled": True,
                    "enter_samples": 3,
                    "recovery_seconds": 120,
                }
            }
        }
        self.guard = ResourceGuard(
            config_manager=self.config, monotonic=lambda: self.now
        )

    @staticmethod
    def sample(level="normal", source="cgroup-v2"):
        percent = {"normal": 50.0, "elevated": 87.0, "critical": 95.0}.get(level)
        return ResourceSample(
            source=source,
            memory_percent=percent,
            memory_limit_bytes=1000,
            memory_available_bytes=1000 - int((percent or 0) * 10),
        )

    def test_pressure_event_is_available_during_startup(self):
        self.assertIn("resource.guard.pressure", SUPPORTED_EVENT_TYPES)
        self.assertNotIn("resource.guard.pressure", STARTUP_SUPPRESSED_EVENT_TYPES)
        self.assertFalse(_startup_event_is_suppressed("resource.guard.pressure"))
        self.assertFalse(
            _startup_event_is_suppressed(
                "recovery",
                {"recovered_event_type": "resource.guard.pressure"},
            )
        )
        self.assertTrue(_startup_event_is_suppressed("recovery"))

    def test_pressure_requires_sustained_samples_and_releases_after_hysteresis(self):
        self.assertEqual(self.guard.observe(self.sample("elevated"))["state"], "normal")
        self.assertEqual(self.guard.observe(self.sample("elevated"))["state"], "normal")
        status = self.guard.observe(self.sample("elevated"))
        self.assertEqual(status["state"], "elevated")
        self.assertIsNotNone(self.guard.defer_reason("update"))

        self.now = 10
        self.assertEqual(self.guard.observe(self.sample("normal"))["state"], "elevated")
        self.now = 129
        self.assertEqual(self.guard.observe(self.sample("normal"))["state"], "elevated")
        self.now = 131
        self.assertEqual(self.guard.observe(self.sample("normal"))["state"], "normal")
        self.assertIsNone(self.guard.defer_reason("update"))

    def test_critical_pressure_escalates_after_two_samples(self):
        self.assertEqual(self.guard.observe(self.sample("critical"))["state"], "normal")
        status = self.guard.observe(self.sample("critical"))
        self.assertEqual(status["state"], "critical")
        self.assertTrue(status["defer_new_scheduled_work"])
        self.assertTrue(status["pressure_active"])
        self.assertTrue(status["eligible_actions"]["defer_scheduled_updates"])
        self.assertTrue(status["eligible_actions"]["limit_preinstall_parallelism"])
        self.assertEqual(status["thresholds"]["critical_memory_percent"], 92)

    @patch("utils.resource_guard.notify_event", return_value=["queued"])
    def test_pressure_notifications_follow_state_transitions(self, notify_event):
        for _ in range(3):
            self.guard.observe(self.sample("elevated"))
        self.assertEqual(notify_event.call_count, 1)
        self.assertEqual(notify_event.call_args.args[0], "resource.guard.pressure")
        self.assertEqual(notify_event.call_args.args[1], "warning")
        self.assertEqual(
            notify_event.call_args.kwargs["metadata"]["condition_key"],
            "resource_guard:elevated",
        )
        self.assertIn(
            "does not stop running services or jobs", notify_event.call_args.args[3]
        )

        self.guard.observe(self.sample("critical"))
        self.guard.observe(self.sample("critical"))
        self.assertEqual(notify_event.call_count, 2)
        self.assertEqual(notify_event.call_args.args[1], "critical")
        self.assertEqual(
            notify_event.call_args.kwargs["metadata"]["condition_key"],
            "resource_guard:critical",
        )

        self.guard.observe(self.sample("normal"))
        self.now = 120
        self.guard.observe(self.sample("normal"))
        self.assertEqual(notify_event.call_count, 3)
        self.assertEqual(notify_event.call_args.args[0], "recovery")
        self.assertEqual(
            notify_event.call_args.kwargs["metadata"]["recovered_event_type"],
            "resource.guard.pressure",
        )

    @patch("utils.resource_guard.notify_event", return_value=["queued"])
    def test_unreliable_sample_does_not_report_recovery(self, notify_event):
        for _ in range(3):
            self.guard.observe(self.sample("elevated"))
        self.guard.observe(self.sample("normal", source="unknown"))
        self.assertEqual(notify_event.call_count, 1)

        self.guard.observe(self.sample("normal"))
        self.assertEqual(notify_event.call_count, 2)
        self.assertEqual(notify_event.call_args.args[0], "recovery")

    @patch("utils.resource_guard.notify_event")
    def test_host_pressure_does_not_claim_cgroup_protection(self, notify_event):
        for _ in range(3):
            self.guard.observe(self.sample("elevated", source="host"))

        notify_event.assert_not_called()

    def test_status_distinguishes_pressure_from_disabled_actions(self):
        for _ in range(3):
            self.guard.observe(self.sample("elevated"))
        self.config["dumb"]["resource_protection"].update(
            enabled=False,
            defer_scheduled_updates=False,
            defer_scheduled_backups=False,
            limit_preinstall_parallelism=False,
        )

        status = self.guard.status()

        self.assertTrue(status["pressure_active"])
        self.assertFalse(status["automation_eligible"])
        self.assertFalse(status["defer_new_scheduled_work"])
        self.assertFalse(status["eligible_actions"]["defer_scheduled_updates"])
        self.assertFalse(status["eligible_actions"]["defer_scheduled_backups"])
        self.assertFalse(status["eligible_actions"]["limit_preinstall_parallelism"])
        self.assertFalse(status["policy"]["enabled"])

    def test_unknown_source_never_automates(self):
        status = self.guard.observe(self.sample("critical", source="unknown"))
        self.assertEqual(status["state"], "unknown")
        self.assertFalse(status["defer_new_scheduled_work"])
        self.assertIsNone(self.guard.defer_reason("installation_backup"))

    def test_host_metrics_are_labelled_but_do_not_control_container_jobs(self):
        self.guard.observe(self.sample("elevated", source="host"))
        self.guard.observe(self.sample("elevated", source="host"))
        status = self.guard.observe(self.sample("elevated", source="host"))
        self.assertEqual(status["source"], "host")
        self.assertFalse(status["defer_new_scheduled_work"])
        self.assertTrue(status["pressure_active"])
        self.assertFalse(status["automation_eligible"])
        self.assertIsNone(self.guard.defer_reason("update"))
        self.assertEqual(self.guard.preinstall_worker_limit(4), 4)

    def test_disabled_guard_never_defers_and_pressure_serializes_preinstall(self):
        self.guard.observe(self.sample("elevated"))
        self.guard.observe(self.sample("elevated"))
        self.guard.observe(self.sample("elevated"))
        self.assertEqual(self.guard.preinstall_worker_limit(4), 1)
        self.config["dumb"]["resource_protection"]["enabled"] = False
        self.assertEqual(self.guard.preinstall_worker_limit(4), 4)
        self.assertIsNone(self.guard.defer_reason("update"))


if __name__ == "__main__":
    unittest.main()

# Resource protection

DUMB's resource protection is enabled by default. It samples the resource limits
visible to the DUMB process and applies a reversible admission policy to new
background work. It does not stop, restart, terminate, or reconfigure a running
service or job.

## Signals and state

The reader resolves DUMB's current cgroup from **/proc/self/cgroup** and
**/proc/self/mountinfo**. It supports cgroup v2 and v1 memory and CPU counters.
When available, it also reads per-cgroup PSI for CPU, memory, and I/O. It
reports the source as **cgroup-v2**, **cgroup-v1**, **host**, or **unknown**.

The default elevated thresholds are 85% adjusted cgroup memory use, memory PSI
**some avg10** of 5%, CPU PSI **some avg10** of 15%, I/O PSI **some avg10** of
20%, or CPU throttling in at least 50% of sampled periods. Critical state starts
at 92% adjusted memory use, memory PSI **full avg10** of 5%, or a new cgroup
memory-limit event.

The guard requires three elevated samples to enter elevated state and two
critical samples to enter critical state. It waits 120 seconds below the
thresholds before returning to normal. Configuration can adjust the sampling
interval, entry count, memory thresholds, and recovery period.

Host metrics can be displayed as a labelled fallback, but they do not control
container tasks. If cgroup provenance is missing or unreadable, state is
**unknown** and no work is deferred.

## Actions

While an elevated or critical cgroup state is active, DUMB defers only new
scheduled API/service update workers and scheduled backups before they start.
The scheduler keeps the due work and retries after pressure clears. A scheduled
installation backup is deferred before its preview or archive worker begins.
Manual operations are not interrupted. Work that was already admitted continues.

During pre-install, new parallel workers are limited to one. The task list
continues and is not marked failed; DUMB does not cancel an install already in
progress.

## Configuration

Settings live under **dumb.resource_protection** in DUMB's configuration:

- **enabled**: enables automatic work deferrals and pre-install concurrency
  reduction. Default: true.
- **sample_interval_sec**: sample interval in seconds, from 2 to 60. Default: 5.
- **enter_samples**: consecutive elevated samples before deferring work. Default: 3.
- **recovery_seconds**: time below thresholds before returning to normal. Default: 120.
- **warning_memory_percent** and **critical_memory_percent**: adjusted cgroup
  memory thresholds. Defaults: 85 and 92.
- **defer_scheduled_updates**, **defer_scheduled_backups**, and
  **limit_preinstall_parallelism**: independently enable each action. Default:
  true.

Set **enabled** to false to disable automatic deferrals and pre-install
concurrency reduction. The current thresholds and enable switches are available
through DUMB's existing configuration. The backend also exposes a read-only
snapshot at **GET `/metrics/resource-protection`** for the interface to display
the guard state, sample provenance, reason, eligible protections, policy, and
thresholds. It returns the most recent background sample; reading it does not
trigger a new sample or change configuration. When DUMB authentication is
enabled, this endpoint follows the same dashboard authentication rules as other
metrics routes.

The response separates detected pressure from action eligibility. Host metrics
may report pressure while `automation_eligible` and every `eligible_actions`
entry remain false because only reliable cgroup v1/v2 samples can defer
container work. `eligible_actions` means that the guard would apply that
protection to newly admitted work; it does not mean a job is currently deferred.
The legacy `defer_new_scheduled_work` field retains its broad
pressure/enabled/cgroup meaning and also does not prove that a job is currently
deferred. Use `eligible_actions` plus the existing update or backup status
record to see policy eligibility and per-job deferral. The `policy` object
describes configured controls, while `thresholds` reports the values used to
interpret the sample.

The token-authenticated **GET `/metrics/prometheus`** scrape also exports the
cached guard summary as `dumb_resource_protection_state{state=...}`,
`dumb_resource_protection_automation_eligible`, and
`dumb_resource_protection_action_eligible{action=...}`. State labels are
`normal`, `elevated`, `critical`, and `unknown`; action labels are
`defer_scheduled_updates`, `defer_scheduled_backups`, and
`limit_preinstall_parallelism`. Labels come from fixed allowlists; the scrape
does not export the guard's reason, sample details, paths, or service names.
These gauges describe current policy eligibility for new work, not whether a
particular job was actually deferred. Reading them uses the existing cached
status and does not trigger a new resource sample.

Example response shape:

```json
{
  "enabled": true,
  "state": "elevated",
  "source": "cgroup-v2",
  "reason": "memory 87.0% >= 85.0%",
  "defer_new_scheduled_work": true,
  "pressure_active": true,
  "automation_eligible": true,
  "eligible_actions": {
    "defer_scheduled_updates": true,
    "defer_scheduled_backups": true,
    "limit_preinstall_parallelism": true
  },
  "policy": {
    "enabled": true,
    "sample_interval_sec": 5,
    "enter_samples": 3,
    "recovery_seconds": 120,
    "defer_scheduled_updates": true,
    "defer_scheduled_backups": true,
    "limit_preinstall_parallelism": true
  },
  "thresholds": {
    "warning_memory_percent": 85,
    "critical_memory_percent": 92,
    "memory_psi_some_avg10_percent": 5,
    "memory_psi_full_avg10_percent": 5,
    "cpu_psi_some_avg10_percent": 15,
    "io_psi_some_avg10_percent": 20,
    "swap_percent_while_memory_pressure": 80,
    "cpu_throttled_percent": 50
  },
  "sample": {
    "source": "cgroup-v2",
    "observed_at": 1730000000.0,
    "memory_percent": 87.0,
    "memory_available_bytes": 1300000000,
    "memory_limit_bytes": 10000000000,
    "swap_used_bytes": 0,
    "swap_percent": 0.0,
    "cpu_percent": 31.0,
    "psi": {},
    "event_deltas": {},
    "cpu_throttled_percent": 0.0
  }
}
```

The endpoint reports state and policy only. It does not expose host paths,
change settings, or stop/restart work. Frontend status and configuration
controls still need to consume this response.

## Limits

This is best-effort load shedding for work DUMB has not started yet. DUMB runs
inside the application container, so it cannot guarantee protection from host
OOM, manage other containers, or reserve resources for a media service. It
does not write cgroup limits or access the Docker socket. Keep container and
host resource limits in the deployment platform.

This code adds no package or service dependency. Native LXC environments that
do not expose readable cgroup counters remain in **unknown** and do not automate.

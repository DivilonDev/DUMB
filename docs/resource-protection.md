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
concurrency reduction. The backend currently reports deferral in existing
update and backup status records. A dedicated API response for live guard state,
sample provenance, and current thresholds, plus the corresponding frontend
status and configuration controls, remains a follow-up. The current thresholds
and enable switches are available through DUMB's existing configuration.

## Limits

This is best-effort load shedding for work DUMB has not started yet. DUMB runs
inside the application container, so it cannot guarantee protection from host
OOM, manage other containers, or reserve resources for a media service. It
does not write cgroup limits or access the Docker socket. Keep container and
host resource limits in the deployment platform.

This code adds no package or service dependency. Native LXC environments that
do not expose readable cgroup counters remain in **unknown** and do not automate.

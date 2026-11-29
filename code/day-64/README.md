# Day 64: Cgroup v2 CFS Bandwidth Throttler

## 1. What Are We Building & Why Does It Matter?
In multi-tenant cloud environments like Kubernetes and Docker clusters, processes must be constrained from monopolizing host CPUs. The Linux Completely Fair Scheduler (CFS) provides bandwidth rate-limiting through the `cpu.max` interface in Control Groups v2.

`cpu.max` accepts two parameters: `QUOTA` and `PERIOD` (measured in microseconds). For example, a configuration of `200000 100000` grants $200	ext{ms}$ of CPU time every $100	ext{ms}$ window (equivalent to $2.0$ CPU cores).

However, multi-threaded processes (such as Java or Go microservices) can drain their entire multi-core quota within the first few milliseconds of a period, causing the kernel to freeze the application for the remainder of the $100	ext{ms}$ window. This phenomenon—known as **micro-throttling**—produces severe p99 latency spikes. In this lab, we build a CFS bandwidth throttler simulator that tracks quota depletion, throttling events, and `cpu.stat` metrics.

## 2. Python Concepts for Beginners
Here are the core Python programming techniques used in this lab:

- **State Encapsulation with Properties**:
  Using Python `@property` to calculate dynamic metrics on the fly:
  ```python
  @property
  def effective_cores(self) -> float:
      return self.quota_usec / self.period_usec
  ```
- **Conditional Throttling Logic**:
  Splitting requests into admitted and stalled portions when a quota boundary is crossed:
  ```python
  admitted = self.remaining_quota
  stalled = requested_usec - admitted
  self.remaining_quota = 0
  self.is_throttled = True
  ```
- **Tracking Cumulative Telemetry via Dataclasses**:
  Recording execution history in a dedicated `CpuStat` dataclass for observability:
  ```python
  @dataclass
  class CpuStat:
      nr_periods: int = 0
      nr_throttled: int = 0
      throttled_usec: int = 0
      usage_usec: int = 0
  ```
- **Microsecond Time Units**:
  Linux kernel scheduling metrics are tracked in microseconds ($1	ext{ second} = 1,000,000\mu	ext{s}$).

## 3. Step-by-Step Code Walkthrough
1. **`CpuStat` Dataclass**: Stores metrics matching `/sys/fs/cgroup/<group>/cpu.stat` (`nr_periods`, `nr_throttled`, `throttled_usec`, and `usage_usec`).
2. **`CgroupCfsBandwidthThrottler`**:
   - Initialized with `quota_usec` and `period_usec`.
   - `consume_cpu()`: Deducts requested CPU execution time. If quota is exhausted, sets `is_throttled = True` and accumulates stall duration.
   - `on_period_tick()`: Simulates the high-resolution kernel period timer, resetting `remaining_quota` back to full capacity and unthrottling the workload.

## 4. How to Run & Expected Output
Execute the simulator script directly from your terminal:
```bash
python code/day-64/cgroup_cfs_bandwidth_throttler.py
```

Expected terminal output:
```text
=================================================================
Testing Day 64: Cgroup v2 CFS Bandwidth Throttler
=================================================================
[PASS] CFS throttler configured for 2.0 CPU cores.
[PASS] Normal workload within quota executed without throttling.
[PASS] Over-quota burst throttled: 80,000us admitted, 70,000us stalled.
[PASS] Subsequent requests during throttled state completely blocked.
[PASS] Period timer replenished quota and unthrottled process.
[PASS] cpu.stat verified: usage=250000us, throttled=120000us

ALL DAY 64 CFS BANDWIDTH THROTTLER TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **`ZeroDivisionError` on Effective Cores**:
  *Cause*: Initializing the throttler with `period_usec = 0`.
  *Fix*: Validate that `period_usec > 0` during initialization.
- **Negative Remaining Quota**:
  *Cause*: Unconditionally subtracting `requested_usec` without clamping at zero.
  *Fix*: Set `self.remaining_quota = 0` whenever requests exceed available quota.
- **Metric Desynchronization**:
  *Cause*: Forgetting to increment `nr_throttled` counter when throttling occurs.
  *Fix*: Increment `stat.nr_throttled += 1` on the transition to the throttled state.
- **Unintended Integer Rounding**:
  *Cause*: Using integer division `//` instead of float division `/` when computing effective cores.
  *Fix*: Use standard float division `self.quota_usec / self.period_usec`.

## 6. Beginner Exercises & Challenges
1. **Multi-Threaded Contention Simulator**: Simulate 8 concurrent worker threads competing for a 2-core quota and graph the millisecond-level latency spikes.
2. **CFS Burst Extension**: Implement the Linux 5.14+ `cpu.cfs_burst_us` mechanism, allowing unused quota from previous quiet periods to be rolled over into burst buffers.
3. **Proportional Weight Allocator**: Build a multi-cgroup scheduler where two competing cgroups share excess CPU cycles according to their `cpu.weight` ratios.
4. **Throttling Alert Webhook**: Write a notification hook that fires an alert whenever `throttled_usec / usage_usec > 0.20` within a 1-minute window.

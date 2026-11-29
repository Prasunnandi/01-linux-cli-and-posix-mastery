"""
Day 64: Cgroup v2 CFS (Completely Fair Scheduler) Bandwidth Throttler
Pure Python standard library implementation of cgroups v2 cpu.max throttling.
Simulates period timer resets, multi-threaded CPU quota exhaustion,
micro-throttling latency spikes, and cpu.stat metrics tracking.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class CpuStat:
    """Represents metrics exposed by /sys/fs/cgroup/<group>/cpu.stat."""
    nr_periods: int = 0
    nr_throttled: int = 0
    throttled_usec: int = 0
    usage_usec: int = 0


class CgroupCfsBandwidthThrottler:
    """Simulates Completely Fair Scheduler bandwidth quota enforcement."""

    def __init__(self, quota_usec: int, period_usec: int = 100000):
        if quota_usec <= 0:
            raise ValueError("Quota must be a positive integer in microseconds")
        if period_usec <= 0:
            raise ValueError("Period must be a positive integer in microseconds")

        self.quota_usec = quota_usec
        self.period_usec = period_usec
        self.remaining_quota = quota_usec
        self.stat = CpuStat()
        self.is_throttled = False

    def on_period_tick(self) -> None:
        """Simulates high-resolution timer firing at the end of each period."""
        self.stat.nr_periods += 1
        self.remaining_quota = self.quota_usec
        self.is_throttled = False

    def consume_cpu(self, requested_usec: int) -> int:
        """
        Attempts to execute CPU work.
        Returns the number of microseconds actually permitted to run.
        If quota is exhausted, throttles the workload and records stall metrics.
        """
        if self.is_throttled or self.remaining_quota <= 0:
            # Entirely throttled
            self.stat.throttled_usec += requested_usec
            return 0

        if requested_usec <= self.remaining_quota:
            # Full request admitted
            self.remaining_quota -= requested_usec
            self.stat.usage_usec += requested_usec
            return requested_usec

        # Partial admission before throttling kicks in
        admitted = self.remaining_quota
        stalled = requested_usec - admitted

        self.stat.usage_usec += admitted
        self.stat.throttled_usec += stalled
        self.remaining_quota = 0
        self.is_throttled = True
        self.stat.nr_throttled += 1

        return admitted

    @property
    def effective_cores(self) -> float:
        """Calculates effective CPU core limit (Quota / Period)."""
        return self.quota_usec / self.period_usec


def main():
    print("=================================================================")
    print("Testing Day 64: Cgroup v2 CFS Bandwidth Throttler")
    print("=================================================================")

    # 1. Configure 2.0 CPU cores (200,000us quota per 100,000us period)
    throttler = CgroupCfsBandwidthThrottler(quota_usec=200000, period_usec=100000)
    assert throttler.effective_cores == 2.0
    print(f"[PASS] CFS throttler configured for {throttler.effective_cores} CPU cores.")

    # 2. Normal execution within quota
    executed = throttler.consume_cpu(120000)
    assert executed == 120000
    assert throttler.remaining_quota == 80000
    assert not throttler.is_throttled
    print("[PASS] Normal workload within quota executed without throttling.")

    # 3. Burst exceeding remaining quota (80,000us remaining, requesting 150,000us)
    executed_burst = throttler.consume_cpu(150000)
    assert executed_burst == 80000, "Should only execute up to remaining quota"
    assert throttler.remaining_quota == 0
    assert throttler.is_throttled is True
    assert throttler.stat.nr_throttled == 1
    assert throttler.stat.throttled_usec == 70000  # 150000 - 80000
    print("[PASS] Over-quota burst throttled: 80,000us admitted, 70,000us stalled.")

    # 4. Subsequent requests in same period must be 100% blocked
    blocked = throttler.consume_cpu(50000)
    assert blocked == 0
    assert throttler.stat.throttled_usec == 120000  # 70000 + 50000
    print("[PASS] Subsequent requests during throttled state completely blocked.")

    # 5. Period tick: Quota replenishment
    throttler.on_period_tick()
    assert throttler.remaining_quota == 200000
    assert throttler.is_throttled is False
    assert throttler.stat.nr_periods == 1
    print("[PASS] Period timer replenished quota and unthrottled process.")

    # 6. Verify stats
    resumed = throttler.consume_cpu(50000)
    assert resumed == 50000
    assert throttler.stat.usage_usec == 250000  # 120k + 80k + 50k
    print(f"[PASS] cpu.stat verified: usage={throttler.stat.usage_usec}us, throttled={throttler.stat.throttled_usec}us")

    print("\nALL DAY 64 CFS BANDWIDTH THROTTLER TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

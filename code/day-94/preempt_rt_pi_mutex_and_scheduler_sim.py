"""
Day 94: Linux PREEMPT_RT Priority Inheritance Mutex & Scheduler Engine
====================================================================
Pure Python standard-library simulator of Real-Time Linux internals:
1. Priority-Inheritance rt_mutex vs standard un-boosted mutex (reproducing Mars Pathfinder inversion!).
2. Rate Monotonic Scheduling (Liu-Layland bound) & SCHED_DEADLINE EDF admission verifier.
3. sched_rt_runtime_us = 950000/1000000 (50ms stall!) vs isolcpus RT unthrottled mode.
4. IRQ affinity isolation checking whether NIC/NVMe interrupts collide with RT cores.
5. Automated verification test suite with strict assertions.
"""

from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Dict, List, Optional, Tuple


class SchedPolicy(Enum):
    SCHED_OTHER = "SCHED_OTHER"
    SCHED_FIFO = "SCHED_FIFO"
    SCHED_DEADLINE = "SCHED_DEADLINE"


@dataclass
class RTTask:
    tid: str
    policy: SchedPolicy
    base_priority: int            # 0 for SCHED_OTHER, 1..99 for SCHED_FIFO
    effective_priority: int
    period_us: int = 1000
    runtime_us: int = 100
    remaining_work_us: int = 0
    holding_lock: Optional[str] = None
    blocked_on_lock: Optional[str] = None
    completed_ticks: int = 0


@dataclass
class RTMutex:
    name: str
    use_priority_inheritance: bool
    owner: Optional[RTTask] = None
    waiters: List[RTTask] = field(default_factory=list)


class PreemptRTSchedulerSim:
    """Discrete-time RT scheduler demonstrating Priority Inversion & PI Chain Boosting."""

    def __init__(self) -> None:
        self.tasks: List[RTTask] = []
        self.mutexes: Dict[str, RTMutex] = {}

    def add_task(self, t: RTTask) -> None:
        self.tasks.append(t)

    def create_mutex(self, name: str, use_pi: bool) -> RTMutex:
        m = RTMutex(name=name, use_priority_inheritance=use_pi)
        self.mutexes[name] = m
        return m

    def try_acquire(self, task: RTTask, mutex_name: str) -> bool:
        m = self.mutexes[mutex_name]
        if m.owner is None:
            m.owner = task
            task.holding_lock = mutex_name
            return True
        # Lock contested -> task blocks; boost owner priority if PI is active!
        task.blocked_on_lock = mutex_name
        if task not in m.waiters:
            m.waiters.append(task)
        if m.use_priority_inheritance and task.effective_priority > m.owner.effective_priority:
            m.owner.effective_priority = task.effective_priority
        return False

    def release(self, task: RTTask, mutex_name: str) -> None:
        m = self.mutexes[mutex_name]
        if m.owner is not task:
            raise RuntimeError("Task does not own lock")
        m.owner = None
        task.holding_lock = None
        # Restore task priority to base_priority
        task.effective_priority = task.base_priority

        if m.waiters:
            # Wake highest effective-priority waiter!
            m.waiters.sort(key=lambda w: w.effective_priority, reverse=True)
            next_owner = m.waiters.pop(0)
            next_owner.blocked_on_lock = None
            m.owner = next_owner
            next_owner.holding_lock = mutex_name

    def step_tick(self, tick_us: int = 10) -> Optional[str]:
        """Picks highest effective-priority runnable task cleanly (PREEMPT_RT preemption)."""
        runnable = [t for t in self.tasks if t.remaining_work_us > 0 and t.blocked_on_lock is None]
        if not runnable:
            return None
        runnable.sort(key=lambda t: t.effective_priority, reverse=True)
        chosen = runnable[0]
        chosen.remaining_work_us = max(0, chosen.remaining_work_us - tick_us)
        chosen.completed_ticks += 1
        return chosen.tid


def check_liu_layland_rms(tasks: List[Tuple[float, float]]) -> Tuple[bool, float, float]:
    """
    Evaluates Rate Monotonic Schedulability for 1 core: [(runtime_c, period_t), ...].
    Returns (guaranteed_schedulable, total_utilization, liu_layland_bound).
    """
    n = len(tasks)
    if n == 0:
        return True, 0.0, 1.0
    util = sum(c / t for c, t in tasks)
    bound = n * (math.pow(2.0, 1.0 / n) - 1.0)
    return util <= bound, util, bound


def check_edf_deadline_admission(tasks: List[Tuple[float, float]], num_rt_cores: int, rt_ratio: float = 0.95) -> bool:
    """Models Linux kernel/sched/deadline.c global utilization admission check."""
    total_util = sum(c / t for c, t in tasks)
    return total_util <= (num_rt_cores * rt_ratio)


def simulate_rt_throttling_stall(
    rt_runtime_us: int, rt_period_us: int, total_window_us: int = 2_000_000
) -> int:
    """Computes total forced sleep stall microseconds induced by sched_rt_runtime_us."""
    if rt_runtime_us < 0:
        return 0  # Disabled throttling (-1) -> ZERO forced stalls!
    periods = total_window_us // rt_period_us
    stall_per_period = max(0, rt_period_us - rt_runtime_us)
    return periods * stall_per_period


def audit_core_isolation(
    rt_cores: List[int],
    isolcpus: List[int],
    nohz_full: List[int],
    irq_affinities: Dict[str, List[int]],
) -> List[str]:
    """Verifies real-time cores are protected from CFS tasks, ticks, and device IRQs."""
    issues: List[str] = []
    for c in rt_cores:
        if c not in isolcpus:
            issues.append(f"RT Core {c} missing from kernel cmdline isolcpus=")
        if c not in nohz_full:
            issues.append(f"RT Core {c} missing from nohz_full= (1kHz timer tick jitter!)")
        for irq_name, cpus in irq_affinities.items():
            if c in cpus:
                issues.append(f"Device IRQ '{irq_name}' routed onto isolated RT Core {c}!")
    return issues


def main() -> None:
    """Automated test suite covering Priority Inversion, PI Boost, RMS/EDF, Throttling & Isolation."""
    print("=== Testing Priority Inversion vs. PREEMPT_RT Priority Inheritance (PI) ===")
    # Scenario A: NO Priority Inheritance -> Low(Pri 0) holds Lock M, High(Pri 90) blocks on M,
    # Medium(Pri 50) starves Low indefinitely (High misses deadline)!
    sim_bad = PreemptRTSchedulerSim()
    m_bad = sim_bad.create_mutex("lock_m", use_pi=False)
    low_b = RTTask("Low-0", SchedPolicy.SCHED_OTHER, 0, 0, remaining_work_us=20)
    med_b = RTTask("Med-50", SchedPolicy.SCHED_FIFO, 50, 50, remaining_work_us=100)
    high_b = RTTask("High-90", SchedPolicy.SCHED_FIFO, 90, 90, remaining_work_us=10)
    for t in (low_b, med_b, high_b):
        sim_bad.add_task(t)

    assert sim_bad.try_acquire(low_b, "lock_m") is True
    assert sim_bad.try_acquire(high_b, "lock_m") is False
    # Next 10 ticks -> Medium-50 hogs CPU 100% because Low-0 stays at priority 0!
    ran_bad = [sim_bad.step_tick(10) for _ in range(5)]
    assert ran_bad == ["Med-50"] * 5 and high_b.blocked_on_lock == "lock_m"
    print("  [PASS] Standard non-PI mutex reproduced unbounded priority inversion by Med-50.")

    # Scenario B: PREEMPT_RT Priority Inheritance -> High(90) boosts Low(0) -> Low=90 beats Med(50)!
    sim_pi = PreemptRTSchedulerSim()
    m_pi = sim_pi.create_mutex("lock_m", use_pi=True)
    low_p = RTTask("Low-0", SchedPolicy.SCHED_OTHER, 0, 0, remaining_work_us=20)
    med_p = RTTask("Med-50", SchedPolicy.SCHED_FIFO, 50, 50, remaining_work_us=100)
    high_p = RTTask("High-90", SchedPolicy.SCHED_FIFO, 90, 90, remaining_work_us=10)
    for t in (low_p, med_p, high_p):
        sim_pi.add_task(t)

    assert sim_pi.try_acquire(low_p, "lock_m") is True
    assert sim_pi.try_acquire(high_p, "lock_m") is False
    assert low_p.effective_priority == 90, "PI mutex must boost Low-0 immediately to 90!"

    # Low runs immediately at Pri 90 (preempting Med-50!), finishes critical section & releases lock!
    assert sim_pi.step_tick(10) == "Low-0"
    assert sim_pi.step_tick(10) == "Low-0"
    sim_pi.release(low_p, "lock_m")
    assert low_p.effective_priority == 0 and high_p.blocked_on_lock is None
    # High-90 immediately runs next, beating Med-50 cleanly!
    assert sim_pi.step_tick(10) == "High-90"
    print("  [PASS] PREEMPT_RT rt_mutex boosted Low-0 to Pri 90 and unblocked High-90 before Med-50.")

    print("\n=== Testing Liu-Layland RMS & SCHED_DEADLINE EDF Admission Control ===")
    # Two tasks: U = 0.3 + 0.45 = 0.75 < RMS 2-task bound (2*(sqrt(2)-1) = 0.8284) -> PASSES RMS!
    ok_rms, util_1, bnd_1 = check_liu_layland_rms([(300, 1000), (450, 1000)])
    assert ok_rms is True and abs(bnd_1 - 0.8284) < 0.001

    # Three tasks totaling U = 0.85 > 3-task Liu-Layland bound (0.7797), YET <= 1.0 (EDF passes!)
    tasks_edf = [(300, 1000), (300, 1000), (250, 1000)]
    ok_rms_3, u3, b3 = check_liu_layland_rms(tasks_edf)
    assert ok_rms_3 is False  # Exceeds static RMS guaranteed bound!
    assert check_edf_deadline_admission(tasks_edf, num_rt_cores=1, rt_ratio=0.95) is True
    assert check_edf_deadline_admission([(600, 1000), (500, 1000)], num_rt_cores=1, rt_ratio=0.95) is False
    print("  [PASS] Liu-Layland RMS & SCHED_DEADLINE admission boundaries verified.")

    print("\n=== Testing RT Bandwidth Throttling Stalls & Isolated Core IRQ Hygiene ===")
    assert simulate_rt_throttling_stall(950_000, 1_000_000, 2_000_000) == 100_000  # 100 ms total stall in 2s!
    assert simulate_rt_throttling_stall(-1, 1_000_000, 2_000_000) == 0            # Disabled -> 0 stall!

    bad_issues = audit_core_isolation([4, 5], [4, 5], [4], {"nvme0q1": [0, 5]})
    assert len(bad_issues) == 2
    assert audit_core_isolation([4, 5], [4, 5], [4, 5], {"nvme0q1": [0, 1]}) == []
    print("  [PASS] 50ms/s throttling stall & isolated core IRQ affinity checks verified.")

    print("\nALL DAY 94 REAL-TIME LINUX & PREEMPT_RT TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

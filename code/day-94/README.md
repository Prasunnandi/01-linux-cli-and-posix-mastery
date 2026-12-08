# Day 94 Lab: Real-Time Linux (`PREEMPT_RT` PI Mutex & Scheduler Engine)

## 1. What Are We Building & Why Does It Matter?

Standard Linux kernels optimize for throughput rather than strict bounded tail latency. Under load, priority inversions (`Mars Pathfinder` bug), un-isolated timer ticks (`nohz_full`), device interrupts landing on RT cores, and Linux's default `95%` real-time throttling (`sched_rt_runtime_us = 950000`) induce $50\text{ ms}+$ jitter spikes lethal to HFT trading loops, audio DSP, and robotics.

In this lab, we construct a discrete-time Real-Time Linux simulator in pure Python. You will reproduce classic unbounded **Priority Inversion**, cure it via **`rt_mutex` Priority Inheritance (PI)** boosting, compute Liu–Layland Rate Monotonic bounds vs `SCHED_DEADLINE` Earliest-Deadline-First utilization caps, quantify `50 ms/s` throttling stalls, and audit core isolation (`isolcpus`, `nohz_full`, `/proc/irq` affinity).

---

## 2. Python Concepts for Beginners

### A. Priority-Ordered Task Selection with Custom Sort Keys

Simulating preemptive real-time scheduling requires dispatching whichever runnable task holds the highest `effective_priority`:

```python
runnable = [t for t in tasks if t.remaining_work_us > 0 and t.blocked_on_lock is None]
runnable.sort(key=lambda t: t.effective_priority, reverse=True)
chosen = runnable[0]
```

### B. Computing Mathematical Bounds with `math.pow()`

Liu and Layland proved static Rate Monotonic Scheduling on a single CPU guarantees zero missed deadlines whenever total utilization satisfies $U \le n(2^{1/n} - 1)$. Using Python's built-in `math.pow(2.0, 1.0 / n)` evaluates this exact worst-case threshold cleanly for any number of tasks $n$.

### C. Auditing Hardware/Kernel Configurations via Set Membership

Checking whether any device IRQ accidentally overlaps an isolated real-time CPU core (`[4, 5]`) takes crisp list membership checks (`if core in irq_cpus:`) emitting human-readable remediation alerts.

---

## 3. Step-by-Step Code Walkthrough

1. **`PreemptRTSchedulerSim` (`try_acquire` & `release`)**:
   - Models lock ownership and waiting queues. When `use_priority_inheritance=True`, a blocked high-priority `High-90` task immediately raises `Low-0.effective_priority` up to `90`, preempting `Med-50` so `Low-0` finishes and drops the lock without starvation!

2. **`check_liu_layland_rms()` & `check_edf_deadline_admission()`**:
   - Proves a 3-task workload (`U = 0.85`) exceeds the 3-task static RMS guarantee (`0.7797`), yet cleanly passes dynamic Earliest Deadline First (`SCHED_DEADLINE <= 0.95`) admission!

3. **`simulate_rt_throttling_stall()` & `audit_core_isolation()`**:
   - Quantifies why `sched_rt_runtime_us = 950000` inserts `50 ms` pauses per second (`100 ms` across 2s) and flags misrouted NVMe IRQs or missing `nohz_full` flags on isolated RT cores.

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-94/preempt_rt_pi_mutex_and_scheduler_sim.py
```

### Expected Output

```text
=== Testing Priority Inversion vs. PREEMPT_RT Priority Inheritance (PI) ===
  [PASS] Standard non-PI mutex reproduced unbounded priority inversion by Med-50.
  [PASS] PREEMPT_RT rt_mutex boosted Low-0 to Pri 90 and unblocked High-90 before Med-50.

=== Testing Liu-Layland RMS & SCHED_DEADLINE EDF Admission Control ===
  [PASS] Liu-Layland RMS & SCHED_DEADLINE admission boundaries verified.

=== Testing RT Bandwidth Throttling Stalls & Isolated Core IRQ Hygiene ===
  [PASS] 50ms/s throttling stall & isolated core IRQ affinity checks verified.

ALL DAY 94 REAL-TIME LINUX & PREEMPT_RT TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. Forgetting to Restore Owner Priority Upon `release()`
- **Cause**: Leaving `owner.effective_priority = 90` permanently after releasing the contested lock lets a `SCHED_OTHER` background thread keep hogging the CPU forever!
- **Fix**: Reset `task.effective_priority = task.base_priority` cleanly inside `release()` (or take `max(base, other_held_locks)` for nested locks).

### B. `ZeroDivisionError` in `check_liu_layland_rms()`
- **Cause**: Calling `check_liu_layland_rms([])` with zero tasks or `period_t == 0`.
- **Fix**: Guard `if n == 0: return True, 0.0, 1.0` cleanly at function entry.

### C. Negative Throttling Stalls When Passing `-1`
- **Cause**: Subtracting `-1` from `rt_period_us` when `sched_rt_runtime_us = -1` (unlimited RT budget).
- **Fix**: Treat `rt_runtime_us < 0` explicitly as `0` throttling delay!

---

## 6. Beginner Exercises & Challenges

1. **Nested Transitive Priority Inheritance Chains ($A \to B \to C$)**:
   Extend `try_acquire()` to follow `owner.blocked_on_lock` iteratively upward so if `High-90` blocks on `Lock1` held by `Med-40`, which in turn blocks on `Lock2` held by `Low-0`, `Low-0` inherits `90` transitively!

2. **Simulate Real EDF (`SCHED_DEADLINE`) Scheduling Selection**:
   Implement an EDF execution mode in `step_tick()` picking whichever task has the earliest `absolute_deadline` (`next_release_us`), verifying zero missed deadlines at $92\%$ total utilization!

3. **Kernel Command-Line (`grub` `/proc/cmdline`) Generator**:
   Write a helper outputting exact Linux boot parameters (`isolcpus=managed_irq,domain,... nohz_full=... rcu_nocbs=... idle=poll transparent_hugepage=never`) from an isolated-core list.

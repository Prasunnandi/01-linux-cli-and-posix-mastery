# Day 65: Cgroup v2 Memory Watermarks & OOM Scoring

## 1. What Are We Building & Why Does It Matter?
Unlike CPU, which can simply be throttled when oversubscribed, memory is an inelastic resource. When an application runs out of physical RAM and swap, the Linux kernel cannot wait—it must either reclaim page cache or execute the Out-Of-Memory (OOM) Killer to terminate processes.

Control Groups v2 redesigned memory management using a multi-tier watermark system:
- `memory.min`: Guaranteed minimum memory protected from host reclamation.
- `memory.low`: Best-effort protection against background page reclamation.
- `memory.high`: Soft throttle limit where allocating processes are forced to sleep, giving the kernel time to reclaim pages without terminating tasks.
- `memory.max`: Hard ceiling. If breached, the kernel invokes synchronous page reclamation, and if insufficient memory is freed, triggers the **OOM Killer**.

When OOM occurs, the kernel evaluates candidate processes using the `oom_badness` algorithm, factoring in memory footprint and the `/proc/[pid]/oom_score_adj` tuning offset. In this lab, we build a pure Python simulation of cgroups v2 memory watermarks and the OOM scoring engine.

## 2. Python Concepts for Beginners
Here are the foundational Python concepts demonstrated in this project:

- **Mathematical Clamping**:
  Clamping scores within the valid range $[0, 1000]$:
  ```python
  clamped_score = max(0, min(1000, score))
  ```
- **Page-to-Byte Conversion Arithmetic**:
  Linux kernel memory management operates in 4KB ($4,096	ext{ bytes}$) page units:
  ```python
  total_bytes = page_count * 4096
  ```
- **Victim Selection via `max()` with Key**:
  Iterating over dictionary values to find the candidate with the highest calculated score:
  ```python
  victim = max(active_procs, key=lambda p: calculate_score(p))
  ```
- **Sentinel Status Codes**:
  Returning tuples with explicit success booleans and informational status messages:
  ```python
  return False, "OOM: memory.max exceeded"
  ```

## 3. Step-by-Step Code Walkthrough
1. **`CgroupProcess`**: Encapsulates a process's resident memory pages (`rss_pages`), swap pages, and its OOM score adjustment (`oom_score_adj`).
2. **`CgroupMemoryController`**:
   - Initialized with `memory_high` and `memory_max` watermark thresholds.
   - `allocate_memory()`: Tests memory limits. If `memory.high` is crossed, it permits the allocation with a throttling warning. If `memory.max` is breached, it aborts and triggers the OOM killer.
3. **`calculate_oom_score()`**:
   - Computes normalized memory footprint points.
   - Adds `oom_score_adj`.
   - Protects processes with adjustment `-1000` (OOM-immune).
4. **`trigger_oom_killer()`**: Identifies the process with the highest score, marks it terminated, frees its allocated memory, and increments the OOM kill counter.

## 4. How to Run & Expected Output
Execute the test suite directly from your terminal:
```bash
python code/day-65/cgroup_memory_watermark_and_oom_sim.py
```

Expected terminal output:
```text
=================================================================
Testing Day 65: Cgroup Memory Watermarks & OOM Scoring
=================================================================
[PASS] Attached 3 processes. Current usage: 195 MB.
[PASS] memory.high soft throttle triggered correctly: THROTTLED: usage exceeded memory.high by 3145728 bytes
[PASS] OOM scores: p3 (batch)=805, p1 (worker)=32, p2 (db)=0
[PASS] OOM Killer executed: OOM: memory.max exceeded (286720000 > 268435456). Killed PID 103.
[PASS] Critical db_agent and worker processes preserved.

ALL DAY 65 MEMORY CONTROLLER TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **`ValueError: memory.high cannot exceed memory.max`**:
  *Cause*: Configuring a soft throttle threshold higher than the hard termination ceiling.
  *Fix*: Ensure `memory_high <= memory_max`.
- **Killing the Wrong Process during OOM**:
  *Cause*: Evaluating only `rss_pages` without adding `oom_score_adj`.
  *Fix*: High-priority daemon processes should have `oom_score_adj < 0` to decrease their vulnerability score.
- **Dangling Memory Usage after Kill**:
  *Cause*: Forgetting to deduct the victim's memory from `current_usage_bytes` upon termination.
  *Fix*: Subtract `(victim.rss_pages + victim.swap_pages) * 4096` when a process is killed.
- **`ZeroDivisionError` on OOM Normalization**:
  *Cause*: Setting `total_system_pages = 0`.
  *Fix*: Provide a realistic total system page count (e.g., 1,000,000 pages for 4GB RAM).

## 6. Beginner Exercises & Challenges
1. **`memory.oom.group` Simulation**: Implement a toggle where, if `oom_group = True`, the kernel terminates **all** processes in the cgroup when `memory.max` is breached.
2. **Page Cache Eviction Simulator**: Before triggering OOM, simulate reclaiming clean file-backed page cache pages to check if the allocation can succeed without killing processes.
3. **Pressure Stall Warning Generator**: Calculate simulated PSI memory pressure metrics and generate warnings when memory allocation latency exceeds $50	ext{ms}$.
4. **Hierarchical Memory Inheritance**: Build a parent-child cgroup structure where child cgroup memory allocations are charged recursively to the parent's `memory.current`.

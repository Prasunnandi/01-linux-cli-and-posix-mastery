# Day 94: Real-Time Linux: `PREEMPT_RT`, Priority Inheritance & Deterministic Low-Latency Tuning

Standard Linux kernels (`PREEMPT_NONE` / `PREEMPT_VOLUNTARY`) optimize for **average throughput** rather than **worst-case bounded latency**: a high-priority audio engine, CNC robotics loop, or high-frequency trading thread can stall for tens of milliseconds waiting behind a low-priority task holding an unpreemptible `spinlock_t`, serving an interrupt handler (`IRQ`), or triggering Transparent Huge Page (`THP`) compaction. Applying the **`CONFIG_PREEMPT_RT`** patchset (now upstreamed cleanly into Linux 6.12+) converts kernel spinlocks into preemptible **Priority-Inheritance Sleeping Mutexes (`rt_mutex`)**, shifts interrupt handlers into prioritized **threaded kernel IRQs (`irq/...`)**, and unlocks deterministic sub-20 $\mu$s tail latencies under **`SCHED_FIFO`**, **`SCHED_DEADLINE`**, **`isolcpus`**, **`nohz_full`**, and **`mlockall(2)`**.

---

## 1. Kernel Preemption Models & `PREEMPT_RT` Architecture

Notice how `CONFIG_PREEMPT_RT` fundamentally eliminates non-preemptible critical sections inside Ring 0:

```text
+---------------------------------------------------------------------------------------------------+
|                           Linux Kernel Preemption Spectrum & PREEMPT_RT                           |
+---------------------------------------------------------------------------------------------------+
| Config Option        | Preemption Scope                      | Worst-Case Wakeup Jitter | Role    |
+----------------------+---------------------------------------+--------------------------+---------+
| PREEMPT_NONE         | Syscall return & explicit schedule()  | 10 ms .. 100+ ms         | Batch   |
| PREEMPT_VOLUNTARY    | Adds might_sleep() resched checkpoints| 1 ms .. 15 ms            | Server  |
| PREEMPT (Desktop)    | Preemptible EXCEPT spinlocks/IRQs     | 500 us .. 5 ms           | Desktop |
| PREEMPT_RT (RealTime)| Spinlocks -> sleeping rt_mutex +      | < 15 us .. 50 us bound!  | HFT /   |
|                      | Hard IRQs -> Prioritized IRQ Threads  | (Requires CPU Isolation) | Robotics|
+---------------------------------------------------------------------------------------------------+
```

```mermaid
sequenceDiagram
    autonumber
    participant Low as Low-Pri Task (SCHED_OTHER, Pri 0)
    participant Med as Medium-Pri CPU Hog (SCHED_FIFO, Pri 50)
    participant High as High-Pri Control Task (SCHED_FIFO, Pri 90)

    Low->>Low: Acquires rt_mutex Lock M
    Note over High: High wakes up, needs Lock M -> BLOCKS on M!
    Note over Low,High: WITHOUT PI: Medium preempts Low forever -> High starves (Unbounded Inversion)!
    High-->>Low: Kernel PI Chain BOOSTS Low temporarily to Priority 90!
    Note over Low: Low preempts Medium immediately, finishes critical work, unlocks M!
    Low-->>High: Low restores to Pri 0; High grabs M instantly (< 15 us jitter)!
```

### The Five Real-Time Tuning Pillars (Beyond Just `PREEMPT_RT`)
1. **CPU Core Isolation (`isolcpus=managed_irq,domain,2-7`)**: Prevents the CFS scheduler from placing background user daemons (`cron`, `rsyslog`) onto critical real-time cores.
2. **Tickless Kernel (`nohz_full=2-7` + `rcu_nocbs=2-7`)**: Eliminates periodic $1000\text{ Hz}$ `1 ms` kernel timer tick interrupts (`hrtimer`) and offloads RCU callback sweeps off isolated CPUs when only 1 runnable task exists!
3. **IRQ Affinity Pinning (`/proc/irq/*/smp_affinity_list`)**: Steers all NIC, NVMe, and USB device interrupts strictly onto housekeeping cores (`0-1`).
4. **Memory Fault Prevention (`mlockall(MCL_CURRENT | MCL_FUTURE)`)**: Pins all heap, stack, and `.text` pages into RAM immediately at startup and faults stacks upfront so zero page faults (`do_page_fault`) ever occur on the hot path—paired with disabling **Transparent Huge Pages (`transparent_hugepage=never`)** and swap (`vm.swappiness=0`).
5. **Hardware C-States & Power Governors**: Disables deep CPU sleep states (`idle=poll` or `/dev/cpu_dma_latency = 0` + `intel_idle.max_cstate=0`) eliminating $100\text{ }\mu\text{s}$ C6 wake-up voltage ramp delays!

---

## 2. Linux Kernel C Structures: `struct sched_attr` & `struct rt_mutex` Priority Inheritance

### A. Real-Time Scheduler Policy Descriptor (`<linux/sched/types.h>`, `sched_setattr(2)`)

Modern Linux exposes `SCHED_FIFO`, `SCHED_RR`, and Constant-Bandwidth **`SCHED_DEADLINE` (EDF)** through `struct sched_attr`:

```c
#include <stdint.h>

#define SCHED_NORMAL    0
#define SCHED_FIFO      1   /* Fixed static priority (1..99): runs until blocks or yields! */
#define SCHED_RR        2   /* Fixed priority with round-robin quantum across ties */
#define SCHED_DEADLINE  6   /* Earliest Deadline First (Runtime / Deadline / Period ns) */

struct sched_attr {
    uint32_t size;             /* sizeof(struct sched_attr) */
    uint32_t sched_policy;     /* SCHED_FIFO, SCHED_RR, or SCHED_DEADLINE */
    uint64_t sched_flags;      /* SCHED_FLAG_RESET_ON_FORK, SCHED_FLAG_DL_OVERRUN */
    int32_t  sched_nice;       /* Nice value (-20..19) for SCHED_NORMAL/BATCH */
    uint32_t sched_priority;   /* Static RT Priority: 1 (lowest RT) .. 99 (highest RT!) */
    /* Constant Bandwidth Reservation Fields used strictly for SCHED_DEADLINE (nanoseconds): */
    uint64_t sched_runtime;    /* Worst-case execution budget Q_i per period */
    uint64_t sched_deadline;   /* Relative completion deadline D_i (Q_i <= D_i <= P_i) */
    uint64_t sched_period;     /* Repetition period P_i */
};
```

### B. Kernel Priority-Inheritance Lock (`kernel/locking/rtmutex_common.h`)

Under `CONFIG_PREEMPT_RT`, kernel `spin_lock()` translates transparently into a sleeping **`rt_mutex`** containing an explicit RB-tree waiter queue (`struct rb_root_cached waiters`) tracking the highest-priority blocked waiter so priority boosts propagate transitively across multi-lock dependency chains:

```c
struct rt_mutex_base {
    uint32_t         raw_lock;   /* Internal low-level raw_spinlock guarding waiter RB-tree */
    unsigned long    owner;      /* Task pointer of current lock holder + HAS_WAITERS bit (0x01) */
    void            *waiters_rb; /* Red-Black Tree ordered descending by blocked task priority! */
};
```

---

## 3. Mathematical Formalization: Real-Time Schedulability, Latency Bounds & Throttling

### A. Rate Monotonic & Earliest Deadline First (`SCHED_DEADLINE`) Admission Proofs
Suppose $n$ independent real-time periodic tasks execute on $m$ identical isolated CPU cores, where task $\tau_i$ consumes worst-case execution time $C_i$ every period $T_i$ (with relative deadline $D_i = T_i$). Total CPU utilization is:
$$U = \sum_{i=1}^{n} \frac{C_i}{T_i}$$
1. **Static Priority (`SCHED_FIFO` Rate-Monotonic Scheduling on 1 core)**: Tasks ordered by shortest period ($T_1 < T_2 < \dots < T_n$) are guaranteed **zero missed deadlines** by the **Liu–Layland Bound**:
   $$U \le n\big(2^{1/n} - 1\big) \xrightarrow{n \to \infty} \ln(2) \approx \mathbf{0.693}$$
2. **Dynamic `SCHED_DEADLINE` (EDF on 1 core)**: Optimal utilization bound reaches **100%** capacity cleanly:
   $$U = \sum_{i=1}^{n} \frac{C_i}{T_i} \le 1.0$$
   And on multi-core `m`-CPU `SCHED_DEADLINE`, Linux's admission control (`kernel/sched/deadline.c`) verifies global capacity $U \le m \cdot \frac{\text{sched\_rt\_runtime\_us}}{\text{sched\_rt\_period\_us}}$ before accepting any new real-time thread (`-EBUSY` otherwise!).

### B. `sched_rt_runtime_us` Starvation Bandwidth Guard
If a buggy infinite `while (1);` loop runs under `SCHED_FIFO` priority `99` on un-isolated cores, CFS (`sshd`, `systemd`) receives **zero** CPU forever, locking up the machine hard! To prevent permanent lockouts by default, Linux allocates:
$$\text{RT Quota Ratio} = \frac{\text{sched\_rt\_runtime\_us}}{\text{sched\_rt\_period\_us}} = \frac{950,000\text{ }\mu\text{s}}{1,000,000\text{ }\mu\text{s}} = \mathbf{95\%}$$
forcing all RT tasks to pause for $50\text{ ms}$ every $1\text{ s}$! Paradoxically, while protecting non-RT daemons, **that mandatory $50\text{ ms}$ pause causes massive $50\text{ ms}$ latency spikes in HFT loops**—so production isolated cores explicitly disable throttling (`sched_rt_runtime_us = -1`) *strictly after* ensuring `isolcpus` confines RT threads away from SSH/housekeeping cores!

### C. `cyclictest` End-to-End Wakeup Latency Decomposition
$$\Delta t_{\text{latency}} = t_{\text{wake\_actual}} - t_{\text{timer\_target}} = \delta_{\text{hw\_timer}} + \delta_{\text{irq\_off\_max}} + \delta_{\text{preempt\_off\_max}} + \delta_{\text{ctx\_switch}} + \delta_{\text{cache\_cold}}$$
Turning off BIOS **System Management Interrupts (SMIs)** and C-States slashes $\delta_{\text{irq\_off\_max}}$ from $> 200\text{ }\mu\text{s}$ down below $3\text{ }\mu\text{s}$.

---

## 4. Compilable Systems C Implementation: `SCHED_FIFO` Latency Loop, `mlockall` & CPU Pinning

The following compilable C program pins itself to CPU 0 via `sched_setaffinity(2)`, locks virtual memory cleanly (`mlockall(MCL_CURRENT | MCL_FUTURE)`), attempts `SCHED_FIFO` promotion via `sched_setscheduler()` (falling back safely if lacking `CAP_SYS_NICE`), and runs a `clock_nanosleep(TIMER_ABSTIME)` precision wakeup jitter benchmark:

```c
/*
 * rt_jitter_probe.c - Compilable SCHED_FIFO + mlockall Real-Time Wakeup Jitter Benchmark
 * Compile: gcc -O2 -Wall -Wextra -pthread rt_jitter_probe.c -o rt_jitter_probe
 * Run:     sudo ./rt_jitter_probe   (runs cleanly non-root too with graceful SCHED_OTHER fallback)
 */

#define _GNU_SOURCE
#include <errno.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#define INTERVAL_NS 500000LL /* 500 microseconds (2 kHz deterministic control tick) */
#define SAMPLES     50

static void pre_fault_stack(void) {
    /* Touch 32 KiB stack pages upfront so zero minor page faults occur on hot loop */
    volatile uint8_t dummy[32 * 1024];
    for (size_t i = 0; i < sizeof(dummy); i += 4096) {
        dummy[i] = 0;
    }
}

int main(void) {
    /* 1. Pin process strictly to CPU core 0 */
    cpu_set_t cpuset;
    CPU_ZERO(&cpuset);
    CPU_SET(0, &cpuset);
    if (sched_setaffinity(0, sizeof(cpuset), &cpuset) != 0) {
        perror("sched_setaffinity");
    }

    /* 2. Lock all current & future RAM pages (eliminates swap/major page faults) */
    if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0) {
        printf("Note: mlockall skipped (%s) - grant CAP_IPC_LOCK for RT lock.\n", strerror(errno));
    }
    pre_fault_stack();

    /* 3. Request SCHED_FIFO priority 80 */
    struct sched_param sp = {.sched_priority = 80};
    if (sched_setscheduler(0, SCHED_FIFO, &sp) != 0) {
        printf("Note: SCHED_FIFO skipped (%s) - running under standard scheduler.\n", strerror(errno));
    } else {
        printf("Active Scheduler: SCHED_FIFO Priority 80 on CPU 0!\n");
    }

    struct timespec next_tick, actual;
    clock_gettime(CLOCK_MONOTONIC, &next_tick);

    int64_t min_ns = 1000000000LL, max_ns = 0, sum_ns = 0;
    for (int i = 0; i < SAMPLES; ++i) {
        next_tick.tv_nsec += INTERVAL_NS;
        while (next_tick.tv_nsec >= 1000000000LL) {
            next_tick.tv_sec += 1;
            next_tick.tv_nsec -= 1000000000LL;
        }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next_tick, NULL);
        clock_gettime(CLOCK_MONOTONIC, &actual);

        int64_t jitter = ((int64_t)actual.tv_sec - (int64_t)next_tick.tv_sec) * 1000000000LL +
                         ((int64_t)actual.tv_nsec - (int64_t)next_tick.tv_nsec);
        if (jitter < 0) jitter = 0;
        if (jitter < min_ns) min_ns = jitter;
        if (jitter > max_ns) max_ns = jitter;
        sum_ns += jitter;
    }

    printf("Real-Time Wakeup Jitter (%d samples @ 500 us):\n", SAMPLES);
    printf("  Min: %.2f us | Avg: %.2f us | Max: %.2f us\n",
           min_ns / 1000.0, (double)sum_ns / (SAMPLES * 1000.0), max_ns / 1000.0);
    return 0;
}
```

---

## 5. Production War Story: The $50\text{ ms}$ HFT Latency Spike (`sched_rt_runtime_us` + SMI + Priority Inversion)

### The Incident
An options market-making trading desk deployed their C++ matching engine onto freshly installed `PREEMPT_RT` Dell PowerEdge servers pinned cleanly with `isolcpus=4-15` and `SCHED_FIFO` priority 90. Yet during intense market opens, telemetry flagged periodic **$50.0\text{ ms}$ tail latency spikes every single second** on one server, plus random $300\text{ }\mu\text{s}$ stalls even while the order loop sat completely idle of syscalls!

### The Investigation & Root Causes
1. **Default `kernel.sched_rt_runtime_us = 950000` Starvation Guard**: A busy-polling `while (!rx_ready())` DPDK/feed loop running under `SCHED_FIFO` consumed 100% of CPU core 4. Every `1,000,000 us` (`1.0 s`), Linux's RT bandwidth throttle forcibly preempted the `SCHED_FIFO` trading thread for **exactly `50,000 us` (`50 ms`)**, handing core 4 over to nothing because `isolcpus` blocked CFS tasks—dropping $50\text{ ms}$ of live market ticks!
2. **BIOS Hardware SMI Interrupts (`300 us`)**: Checking MSR `0x34` (`SMI_COUNT` via `turbostat`) revealed the motherboard BMC polling thermal fan curves via **System Management Interrupts (SMIs)**—ring `-2` firmware interrupts invisible to Linux `/proc/interrupts` that freeze all CPU cores across Ring 0!
3. **Priority Inversion via Unprotected Logger Mutex**: The RT thread accidentally acquired a shared non-PI `pthread_mutex` occasionally held by a low-priority telemetry writer stalled in disk I/O—solved identically to the famous **Mars Pathfinder** watchdog bug by setting `pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT)`!

### The Remediation
- Disabled RT bandwidth throttling strictly after verifying CPU core isolation (`sysctl -w kernel.sched_rt_runtime_us=-1`).
- Disabled C-states (`idle=poll`), tuned BIOS Performance profile disabling periodic SMIs, and replaced shared locks on the hot path with SPSC lock-free ring buffers (`PTHREAD_PRIO_INHERIT` fallback).

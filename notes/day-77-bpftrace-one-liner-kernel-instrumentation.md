# Day 77: bpftrace: One-Liner Kernel Instrumentation

While BCC allows engineers to write sophisticated eBPF programs using Python and C, creating a new BCC tool requires writing dozens of lines of boilerplate code to compile bytecode, initialize maps, and poll ring buffers. When an incident occurs in production, engineers need immediate, ad-hoc answers in seconds. **bpftrace** provides a concise, high-level tracing language inspired by AWK, C, and DTrace. Powered by an LLVM intermediate representation (IR) compilation pipeline, `bpftrace` enables complex multi-probe kernel instrumentation, dynamic histograms, and stack trace profiling through expressive one-liner commands.

---

## 1. The bpftrace Architecture & Compilation Pipeline

`bpftrace` operates as a stand-alone user-space compiler and runtime engine:

```text
[User Space]  bpftrace Program (CLI string or .bt script)
                     |
              Lexer & Parser (Flex & Bison)
                     | Abstract Syntax Tree (AST)
              Semantic Analyzer & Type Checker
                     |
              LLVM IR Code Generator
                     | LLVM Bitcode
              Clang / LLVM Target Machine Backend
                     | eBPF Bytecode
              libbpf / sys_bpf(BPF_PROG_LOAD)
                     |
[Kernel Space]       Verifier & JIT Compiler
                     |
              Attached to Probes (kprobes, tracepoints, uprobes, intervals)
                     |
              Aggregations stored in eBPF Hash / Array Maps
                     |
[User Space]  Signal (Ctrl+C) or interval triggers map print & formatting
```

### Probe Types Supported by bpftrace

`bpftrace` programs use the general syntax:
```text
probe_type:probe_name /filter_predicate/ { actions; }
```

| Probe Type | Mechanism | Description | Example |
| :--- | :--- | :--- | :--- |
| **`kprobe` / `kretprobe`** | Dynamic Kernel Probing | Attach to entry/return of non-inlined kernel functions | `kprobe:vfs_read` |
| **`tracepoint`** | Static Kernel Tracepoint | Stable kernel instrumentation points | `tracepoint:sched:sched_switch` |
| **`uprobe` / `uretprobe`** | User-Space Probing | Attach to entry/return of functions in user ELF binaries/libraries | `uprobe:/lib/x86_64-linux-gnu/libc.so.6:malloc` |
| **`usdt`** | User Statically Defined Tracing | Pre-compiled DTrace-style tracepoints in user applications | `usdt:/usr/sbin/mysqld:query__start` |
| **`profile`** | Timer-Based PMU Sampling | Fires on all CPUs at a fixed frequency (for CPU flamegraphs) | `profile:hz:99` |
| **`interval`** | Periodic Interval Timer | Fires once on a single CPU at periodic intervals (for periodic printing) | `interval:s:1` |

---

## 2. In-Kernel Aggregation & Mathematical Foundations

Unlike traditional logging tools that copy millions of raw events across kernel-user boundaries, `bpftrace` computes statistical summaries **in-kernel** using eBPF maps. Only the final aggregated summary table is copied to user space upon script completion.

### 1. Log2 Power-of-Two Histograms (`hist()`)

The `hist()` aggregation groups values into exponentially increasing power-of-two buckets. For any measurement $x \ge 0$, the bucket index $k$ is calculated as:
$$k = \begin{cases} 
0, & \text{if } x = 0 \\
\lfloor \log_2(x) \rfloor + 1, & \text{if } x > 0 
\end{cases}$$

Each bucket $k$ represents the interval:
$$\text{Bucket } k \iff 2^{k-1} \le x < 2^k \quad (\text{for } k \ge 1)$$

For example:
- Bucket 1: $[1, 2)$
- Bucket 2: $[2, 4)$
- Bucket 3: $[4, 8)$
- $\dots$
- Bucket 16: $[32768, 65536)$

Power-of-two bucketing allows a compact 64-element array in an eBPF map to represent latencies spanning from 1 nanosecond to 500 years with logarithmic resolution, avoiding high-cardinality memory allocation.

### 2. Linear Histograms (`lhist()`)

For values with bounded, predictable ranges (e.g. HTTP status codes 200–599 or packet sizes 0–1500 bytes), `lhist(val, min, max, step)` groups measurements into uniform linear buckets:
$$\text{Bucket Index } i = \left\lfloor \frac{x - \text{min}}{\text{step}} \right\rfloor$$

---

## 3. Kernel C Data Structures & Tracepoint Arguments

When `bpftrace` attaches to static tracepoints, it accesses kernel arguments defined in the tracepoint format files located at `/sys/kernel/tracing/events/<subsystem>/<event>/format`.

For example, the scheduler context switch tracepoint `sched:sched_switch` corresponds to the kernel structure:

```c
#include <linux/types.h>

/*
 * struct sched_switch_args - Tracepoint event format for sched:sched_switch
 * Found in /sys/kernel/tracing/events/sched/sched_switch/format
 */
struct sched_switch_args {
    uint16_t common_type;       /* Offset:  0, Size: 2 bytes - Internal event ID */
    uint8_t  common_flags;      /* Offset:  2, Size: 1 byte  - Preemption / IRQ flags */
    uint8_t  common_preempt_count;/* Offset: 3, Size: 1 byte */
    int32_t  common_pid;        /* Offset:  4, Size: 4 bytes - Current executing PID */

    char     prev_comm[16];     /* Offset:  8, Size: 16 bytes - Previous task command */
    pid_t    prev_pid;          /* Offset: 24, Size: 4 bytes - Previous task PID */
    int32_t  prev_prio;         /* Offset: 28, Size: 4 bytes - Previous task priority */
    int64_t  prev_state;        /* Offset: 32, Size: 8 bytes - Task state (R, S, D, Z) */

    char     next_comm[16];     /* Offset: 40, Size: 16 bytes - Next task command */
    pid_t    next_pid;          /* Offset: 56, Size: 4 bytes - Next task PID */
    int32_t  next_prio;         /* Offset: 60, Size: 4 bytes - Next task priority */
}; /* Total Size: 64 bytes */
```

In `bpftrace`, these arguments are accessed directly using `args->prev_comm`, `args->next_pid`, etc.

---

## 4. Production Runbook: Essential bpftrace One-Liners

### 1. Scheduler Run-Queue Latency (CPU Starvation)
Measure how long runnable threads spend waiting on the CPU run queue before being scheduled:
```bash
sudo bpftrace -e '
  tracepoint:sched:sched_wakeup { @enqueue[args->pid] = nsecs; }
  tracepoint:sched:sched_switch {
    if (@enqueue[args->next_pid]) {
      @runq_lat_us = hist((nsecs - @enqueue[args->next_pid]) / 1000);
      delete(@enqueue[args->next_pid]);
    }
  }'
```
Sample output:
```text
@runq_lat_us: 
[1]                  102 |                                                    |
[2, 4)               412 |@@                                                  |
[4, 8)              1201 |@@@@@@@                                             |
[8, 16)             4821 |@@@@@@@@@@@@@@@@@@@@@@@@@@                          |
[16, 32)            9102 |@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@|
[32, 64)            3102 |@@@@@@@@@@@@@@@@@                                   |
[64, 128)            112 |@                                                   |
[128, 256)             8 |                                                    |
```

### 2. Counting System Calls by Process Name
Find which processes are making the most syscalls across the entire system:
```bash
sudo bpftrace -e 'tracepoint:raw_syscalls:sys_enter { @[comm] = count(); } interval:s:5 { print(@); clear(@); }'
```

### 3. VFS Read Latency Distribution
Profile filesystem read latency across all storage mounts:
```bash
sudo bpftrace -e '
  kprobe:vfs_read { @start[tid] = nsecs; }
  kretprobe:vfs_read /@start[tid]/ {
    @vfs_read_lat_us = hist((nsecs - @start[tid]) / 1000);
    delete(@start[tid]);
  }'
```

### 4. Detecting Kernel Stack Traces for Specific Events
Identify what code paths trigger disk synchronization (`sync(2)`):
```bash
sudo bpftrace -e 'tracepoint:syscalls:sys_enter_sync { @[kstack] = count(); }'
```

---

## 5. Compilable C Implementation: Standalone Log2 Histogram Generator

The following C program implements the exact power-of-two logarithmic histogram bucketing algorithm used by `bpftrace` to aggregate microsecond latency values into ASCII visualization charts.

```c
/*
 * log2_histogram.c - Pure C implementation of bpftrace hist() bucketing
 * Compile with: gcc -O2 -Wall -Wextra -pthread log2_histogram.c -o log2_histogram
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>

#define MAX_BUCKETS 32

struct log2_hist {
    uint64_t buckets[MAX_BUCKETS];
    uint64_t total_samples;
};

/* Calculates bucket index: k = floor(log2(val)) + 1 */
static int get_log2_bucket(uint64_t val) {
    if (val == 0) {
        return 0;
    }
    /* Count leading zeroes using compiler intrinsic to compute floor(log2(val)) */
    int clz = __builtin_clzll(val);
    int log2_val = 63 - clz;
    int bucket = log2_val + 1;
    return (bucket < MAX_BUCKETS) ? bucket : (MAX_BUCKETS - 1);
}

static void hist_add(struct log2_hist *h, uint64_t val) {
    int b = get_log2_bucket(val);
    h->buckets[b]++;
    h->total_samples++;
}

/* Renders ASCII distribution graph matching bpftrace style */
static void hist_print(const struct log2_hist *h, const char *metric_name) {
    printf("\n@%s (Total Samples: %lu):\n", metric_name, h->total_samples);

    uint64_t max_count = 0;
    for (int i = 0; i < MAX_BUCKETS; i++) {
        if (h->buckets[i] > max_count) {
            max_count = h->buckets[i];
        }
    }

    if (max_count == 0) {
        printf("  [Empty Histogram]\n");
        return;
    }

    const int max_bar_width = 40;

    for (int i = 0; i < MAX_BUCKETS; i++) {
        if (h->buckets[i] == 0) {
            continue;
        }

        /* Format bucket range */
        char range_str[32];
        if (i == 0) {
            snprintf(range_str, sizeof(range_str), "[0]");
        } else if (i == 1) {
            snprintf(range_str, sizeof(range_str), "[1]");
        } else {
            uint64_t low = 1ULL << (i - 1);
            uint64_t high = 1ULL << i;
            snprintf(range_str, sizeof(range_str), "[%lu, %lu)", low, high);
        }

        /* Calculate ASCII bar length */
        int bar_len = (int)((h->buckets[i] * max_bar_width) / max_count);
        if (bar_len == 0 && h->buckets[i] > 0) {
            bar_len = 1;
        }

        char bar[64];
        memset(bar, '@', bar_len);
        bar[bar_len] = '\0';

        printf("%-18s %8lu |%-40s|\n", range_str, h->buckets[i], bar);
    }
}

int main(void) {
    printf("[+] Demonstrating bpftrace hist() Log2 Bucketing in C...\n");

    struct log2_hist latency_hist;
    memset(&latency_hist, 0, sizeof(latency_hist));

    /* Populate with simulated microsecond latencies */
    for (int i = 0; i < 50; i++)   hist_add(&latency_hist, 2);
    for (int i = 0; i < 200; i++)  hist_add(&latency_hist, 12);
    for (int i = 0; i < 1500; i++) hist_add(&latency_hist, 25);
    for (int i = 0; i < 3000; i++) hist_add(&latency_hist, 45);
    for (int i = 0; i < 800; i++)  hist_add(&latency_hist, 85);
    for (int i = 0; i < 30; i++)   hist_add(&latency_hist, 350);

    hist_print(&latency_hist, "tcp_rtt_latency_us");

    return 0;
}
```

---

## 6. Production War Story: The CFS Quota Latency Cliff

### The Incident
A payment transaction gateway deployed on Kubernetes was configured with CPU resource limits:
```yaml
resources:
  limits:
    cpu: "2000m" # 2 CPU cores
  requests:
    cpu: "1000m"
```

During moderate traffic, average CPU utilization across the container was only $35\%$. Yet, the service experienced intermittent $150\text{ ms}$ response latency spikes, causing client timeouts. Because the container was nowhere near its $2000\text{m}$ overall CPU capacity, monitoring dashboards reported healthy metrics.

### The Investigation
The SRE team used `bpftrace` to analyze scheduler run-queue latency (`runqlat`) restricted to the container's cgroup:

```bash
sudo bpftrace -e '
  tracepoint:sched:sched_wakeup /args->comm == "payment_gw"/ {
    @ts[args->pid] = nsecs;
  }
  tracepoint:sched:sched_switch {
    if (@ts[args->next_pid]) {
      @runq_us = hist((nsecs - @ts[args->next_pid]) / 1000);
      delete(@ts[args->next_pid]);
    }
  }'
```

The histogram revealed an unexpected bimodal distribution:
```text
@runq_us:
[4, 8)               1200 |@@@@@@@@@@@@@@@@                                   |
[8, 16)              3500 |@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@|
...
[65536, 131072)       420 |@@@@@@                                             |
```
While most threads ran within $15\mu s$, a distinct cluster of 420 requests stalled on the run-queue for **$65\text{ to }130\text{ milliseconds}$** in the `TASK_RUNNING` state without being assigned a CPU core.

### The Root Cause
The team ran a one-liner tracing cgroup throttling events:
```bash
sudo bpftrace -e 'tracepoint:sched:sched_cfs_throttled { @[args->comm] = count(); }'
```
The output exploded: `payment_gw` was being throttled over 800 times per minute.

The Linux Completely Fair Scheduler (CFS) enforces CPU limits across **100 millisecond quota periods** (`cpu.cfs_period_us = 100000`). With a limit of 2 cores, the container was allocated $200\text{ ms}$ of total CPU time per 100 ms wall-clock period.

The application was multi-threaded, running 16 worker threads. When a burst of 16 concurrent requests arrived:
$$16 \text{ threads} \times 12.5\text{ ms of compute} = 200\text{ ms of quota consumed in just } 12.5\text{ ms!}$$

For the remaining **$87.5\text{ milliseconds}$** of the period, the Linux kernel completely throttled the container, refusing to schedule any of its threads. The threads sat in the run queue until the next period began.

### The Remediation
1. The team removed artificial CPU limits (`limits.cpu`) while maintaining generous `requests.cpu`, allowing CFS to schedule threads without periodic hard quota cliffs.
2. After applying the change, run-queue latency dropped to $< 30\mu s$, and the 150 ms tail-latency spikes completely disappeared.

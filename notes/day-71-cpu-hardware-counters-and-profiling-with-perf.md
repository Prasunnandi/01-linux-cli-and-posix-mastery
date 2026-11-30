# Day 71: CPU Hardware Counters & Profiling with perf

Profiling systems-level software requires looking beyond simple wall-clock timers. Understanding why a high-throughput network engine, database storage layer, or microservice exhibits tail latency demands direct introspection into microarchitectural execution: CPU cycles, retired instructions, L1/L2/LLC cache misses, Translation Lookaside Buffer (TLB) stalls, and branch mispredictions. The Linux Performance Monitoring Unit (PMU) subsystem and the `perf` subsystem expose these hardware event registers through a unified, high-performance kernel interface.

---

## 1. Microarchitectural Execution & Hardware Performance Counters

Modern superscalar out-of-order CPUs execute multiple instructions per cycle across pipelined execution units (Arithmetic Logic Units, Vector Registers, Load/Store queues, Branch Execution Units). The CPU core incorporates dedicated on-chip silicon circuitry known as the **Performance Monitoring Unit (PMU)**.

A standard x86-64 CPU core provides:
1. **Architectural / Fixed Counters**: Dedicated Model-Specific Registers (MSRs) hardwired to track invariant events, such as `CPU_CLK_UNHALTED.THREAD`, `CPU_CLK_UNHALTED.REF_TSC`, and `INST_RETIRED.ANY`.
2. **General-Purpose Programmable PMU Counters**: Typically 4 to 8 MSR pairs (`IA32_PERFEVTSELx` and `IA32_PMCx`) that can be dynamically configured to measure microarchitectural events from a catalog of hundreds of hardware event selectors (e.g. cache line allocations, memory ordering stalls, branch unit executions).

When software executes, the processor increments these internal hardware registers with zero software overhead. When a counter overflows its 48-bit or 64-bit hardware register, the PMU triggers a non-maskable interrupt (NMI). The Linux kernel intercepts this NMI, records instruction pointer samples (`RIP`) into a lockless per-CPU circular buffer, and resumes execution.

### Counting vs. Sampling Modes

The `perf` subsystem operates in two fundamental operational modes:

| Mode | Mechanism | Kernel Overhead | Primary Output | Typical Use Case |
| :--- | :--- | :--- | :--- | :--- |
| **Counting Mode** (`perf stat`) | PMU counters are read at process launch and termination | Negligible ($< 0.1\%$) | Macro-level ratios (IPC, Cache Miss %, Branch Miss %) | High-level workload characterization, regression testing |
| **Sampling Mode** (`perf record`) | PMU counter is initialized to overflow every $N$ events (sampling period), triggering an NMI to capture instruction pointer, call-chain, and register state | Tunable ($1\% - 3\%$) | Statistical profile, flamegraphs, annotated assembly hot spots | Pinpointing exact functions, loops, or instructions causing CPU stalls |

---

## 2. Kernel C Data Structures & Binary Interfaces

The Linux kernel interfaces with the hardware PMU via the `perf_event_open(2)` system call. This system call does not use standard file descriptors from filesystem nodes; rather, it creates an anonymous file descriptor representing an active performance counter subscription.

### `struct perf_event_attr` (Binary Configuration Bitfield)

The kernel header `<linux/perf_event.h>` defines `struct perf_event_attr`, which specifies the event type, sampling attributes, and execution domain filters:

```c
#include <linux/perf_event.h>
#include <stdint.h>

/*
 * struct perf_event_attr - PMU hardware event configuration structure
 * Passed to perf_event_open(struct perf_event_attr *attr, pid_t pid, 
 *                           int cpu, int group_fd, unsigned long flags)
 */
struct perf_event_attr {
    /* Major event type: PERF_TYPE_HARDWARE, PERF_TYPE_SOFTWARE, PERF_TYPE_HW_CACHE */
    uint32_t type;              /* Offset:  0, Size: 4 bytes */

    /* Size of this structure for forward/backward kernel compatibility */
    uint32_t size;              /* Offset:  4, Size: 4 bytes */

    /* Type-specific event configuration ID (e.g. PERF_COUNT_HW_CPU_CYCLES) */
    uint64_t config;            /* Offset:  8, Size: 8 bytes */

    /* Sampling period (sample_period) or target frequency in Hz (sample_freq) */
    union {
        uint64_t sample_period; /* Offset: 16, Size: 8 bytes */
        uint64_t sample_freq;   /* Offset: 16, Size: 8 bytes */
    };

    /* Bitmask specifying what data the kernel writes to the ring buffer on sample */
    uint64_t sample_type;       /* Offset: 24, Size: 8 bytes */

    /* Format of the data returned by read() on the counter file descriptor */
    uint64_t read_format;       /* Offset: 32, Size: 8 bytes */

    /* Hardware/Kernel Filtering Bitfields */
    uint64_t disabled       :  1, /* Off: 40, Bit: 0 - Start counter disabled */
             inherit        :  1, /* Off: 40, Bit: 1 - Children processes inherit counter */
             pinned         :  1, /* Off: 40, Bit: 2 - Must always stay on hardware PMU */
             exclusive      :  1, /* Off: 40, Bit: 3 - Only counter scheduled on PMU */
             exclude_user   :  1, /* Off: 40, Bit: 4 - Do not count user-space execution */
             exclude_kernel :  1, /* Off: 40, Bit: 5 - Do not count ring-0 kernel code */
             exclude_hv     :  1, /* Off: 40, Bit: 6 - Do not count hypervisor code */
             exclude_idle   :  1, /* Off: 40, Bit: 7 - Do not count CPU idle loops */
             mmap           :  1, /* Off: 40, Bit: 8 - Include PROT_EXEC mmap events */
             comm           :  1, /* Off: 40, Bit: 9 - Track process exec/comm changes */
             freq           :  1, /* Off: 40, Bit: 10 - sample_freq instead of sample_period */
             inherit_stat   :  1, /* Off: 40, Bit: 11 - Save counts across process trees */
             enable_on_exec :  1, /* Off: 40, Bit: 12 - Enable counter automatically on exec() */
             task           :  1, /* Off: 40, Bit: 13 - Trace fork/exit events */
             watermark      :  1, /* Off: 40, Bit: 14 - Wakeup ring buffer on watermark threshold */
             precise_ip     :  2, /* Off: 40, Bits: 15..16 - PEBS skid suppression */
             mmap_data      :  1, /* Off: 40, Bit: 17 - Include non-executable mmap events */
             sample_id_all  :  1, /* Off: 40, Bit: 18 - Include TID/time in non-sample events */
             exclude_host   :  1, /* Off: 40, Bit: 19 - Exclude KVM host */
             exclude_guest  :  1, /* Off: 40, Bit: 20 - Exclude KVM guest */
             exclude_callchain_kernel : 1, /* Bit: 21 - Exclude kernel callchains */
             exclude_callchain_user   : 1, /* Bit: 22 - Exclude user-space callchains */
             reserved       : 41; /* Align to 64-bit boundary */

    uint32_t wakeup_events;     /* Offset: 48, Size: 4 bytes - Events before user wakeup */
    uint32_t bp_type;           /* Offset: 52, Size: 4 bytes - Breakpoint type */
    
    union {
        uint64_t bp_addr;       /* Offset: 56, Size: 8 bytes - Breakpoint address */
        uint64_t config1;
    };
    union {
        uint64_t bp_len;        /* Offset: 64, Size: 8 bytes - Breakpoint length */
        uint64_t config2;
    };
    uint64_t branch_sample_type;/* Offset: 72, Size: 8 bytes - LBR branch sampling filter */
    uint64_t sample_regs_user;  /* Offset: 80, Size: 8 bytes - Register mask to dump */
    uint32_t sample_stack_user; /* Offset: 88, Size: 4 bytes - User stack dump size */
    int32_t  clockid;           /* Offset: 92, Size: 4 bytes - POSIX clock for timestamps */
    uint64_t sample_regs_intr;  /* Offset: 96, Size: 8 bytes - Interrupt register mask */
    uint32_t aux_watermark;     /* Offset: 104, Size: 4 bytes - AUX ring buffer watermark */
    uint16_t sample_max_stack;  /* Offset: 108, Size: 2 bytes - Max stack frames */
    uint16_t __reserved_2;      /* Offset: 110, Size: 2 bytes - Padding */
};
```

### `struct perf_event_mmap_page` (User-Space Lockless Ring Buffer)

When sampling via `mmap()` on the perf file descriptor, the kernel exposes a shared control page containing memory barriers and head/tail pointers:

```c
struct perf_event_mmap_page {
    uint32_t version;           /* Structure version number */
    uint32_t compat_version;    /* Minimum compatible version */
    uint32_t lock;              /* Seqlock for SMP synchronization */
    uint32_t index;             /* Hardware PMU counter index */
    int64_t  offset;            /* Value to add to hardware counter */
    uint64_t time_enabled;      /* Total time counter was active */
    uint64_t time_running;      /* Total time counter was scheduled on hardware */
    
    union {
        uint64_t capabilities;  /* Architecture capabilities (e.g. RDPMC support) */
        struct {
            uint64_t cap_bit0_rdpmc        : 1, /* Can read counter via rdpmc asm */
                     cap_bit0_time_zero    : 1, /* Supports time_zero TSC conversion */
                     cap_user_time         : 1,
                     cap_user_time_short   : 1,
                     cap_user_rdpmc        : 1,
                     cap_reserved          : 59;
        };
    };

    uint32_t pmc_width;         /* Counter bit width */
    uint16_t time_shift;
    uint32_t time_mult;
    uint64_t time_offset;
    uint64_t time_zero;
    uint32_t size;              /* Control page size (usually 4096) */

    /* Data ring buffer head and tail offsets */
    uint64_t data_head;         /* Written by kernel NMI handler */
    uint64_t data_tail;         /* Written by user-space consumer process */
    uint64_t data_offset;       /* Start offset of data buffer (4096) */
    uint64_t data_size;         /* Size of circular buffer (power of 2) */
};
```

---

## 3. Mathematical Foundations of PMU Telemetry

Evaluating software performance using raw hardware counts requires calculating derived microarchitectural ratios.

### 1. Instructions Per Cycle (IPC) & Cycles Per Instruction (CPI)

The fundamental metric of CPU efficiency is Instructions Per Cycle ($IPC$):
$$IPC = \frac{\text{Instructions Retired}}{\text{CPU Clock Cycles}}$$
$$\text{CPI} = \frac{1}{\text{IPC}} = \frac{\text{CPU Clock Cycles}}{\text{Instructions Retired}}$$

- **High IPC ($> 2.0$)**: The code is CPU-bound and executing efficiently across multiple superscalar execution pipelines. Optimizations should target algorithmic efficiency.
- **Low IPC ($< 0.8$)**: The processor is stalled waiting for memory access, pipeline flushes from branch mispredictions, or execution resource contention. Optimizations must focus on memory access patterns, cache alignment, or branch reduction.

### 2. Cache Miss Rate & Memory Stall Penalty

The Last-Level Cache (LLC) miss rate measures the fraction of memory references that miss on-chip SRAM and access off-chip DRAM:
$$\text{LLC Miss Rate} = \frac{\text{LLC Cache Misses}}{\text{LLC Cache References}}$$

Let $t_{\text{L1}}$, $t_{\text{LLC}}$, and $t_{\text{DRAM}}$ represent memory access latencies in clock cycles:
- $t_{\text{L1}} \approx 4 \text{ cycles}$
- $t_{\text{LLC}} \approx 40 \text{ cycles}$
- $t_{\text{DRAM}} \approx 200 \text{ cycles}$

The Average Memory Access Time ($AMAT$) is modeled as:
$$AMAT = t_{\text{L1}} + (P_{\text{L1\_miss}} \times t_{\text{L2}}) + (P_{\text{L2\_miss}} \times t_{\text{LLC}}) + (P_{\text{LLC\_miss}} \times t_{\text{DRAM}})$$

Because $t_{\text{DRAM}} \gg t_{\text{L1}}$, an increase of just $1\%$ in LLC misses stalls the execution core for hundreds of cycles, collapsing $IPC$.

### 3. Branch Misprediction Penalty

Modern deep execution pipelines (e.g. 14–20 stages on x86-64) predict conditional jump paths before evaluation. When a branch is mispredicted, the entire pipeline must be flushed, discarding in-flight speculative instructions:
$$\text{Branch Misprediction Rate} = \frac{\text{Branch Misses}}{\text{Branch Instructions}}$$
$$\text{Lost Cycles per Misprediction} \approx L_{\text{pipeline}} \approx 15 \text{ to } 20 \text{ cycles}$$

If a tight loop with $10^9$ iterations has a $10\%$ branch miss rate, the CPU wastes:
$$10^9 \times 0.10 \times 18 = 1.8 \times 10^9 \text{ wasted cycles}$$

---

## 4. Production Runbook: Profiling with the perf CLI

### Step 1: System-Wide Macro-Level Health Check
Measure top-level hardware metrics for a specific PID or command:
```bash
perf stat -e cycles,instructions,cache-references,cache-misses,branches,branch-misses ./payment_engine
```

Sample output:
```text
 Performance counter stats for './payment_engine':

     4,215,830,119      cycles                    #    3.412 GHz
     2,107,915,059      instructions              #    0.50  insn per cycle
       182,401,920      cache-references          #  147.621 M/sec
        68,400,720      cache-misses              #   37.50% of all L1D hits
       412,019,200      branches                  #  333.456 M/sec
         4,120,192      branch-misses             #    1.00% of all branches

       1.235612140 seconds time elapsed
```
*Analysis*: An IPC of $0.50$ combined with a high cache-miss rate ($37.50\%$) identifies that the workload is memory-bound.

### Step 2: Sampling and Generating Flamegraphs
Capture high-frequency instruction samples with kernel and user-space call chains:
```bash
# Record call-graph samples at 997 Hz (avoid harmonic resonance with 1000 Hz OS timer)
perf record -F 997 -g -p $(pgrep payment_engine) -- sleep 30

# Inspect hot functions in interactive ncurses interface
perf report --stdio --sort=comm,dso,symbol
```

### Step 3: Annotating Disassembled Machine Code
Drill into exact assembly instructions to identify which memory load or branch causes pipeline stalls:
```bash
perf annotate --stdio -M intel function_name_here
```

---

## 5. Compilable C Implementation: Programmatic Hardware Counter Profiler

The following compilable C program uses `perf_event_open` directly to measure CPU cycles, retired instructions, and cache misses around an unrolled matrix transformation without external libraries.

```c
/*
 * perf_pmu_monitor.c - Minimal C implementation of hardware counter measurement
 * Compile with: gcc -O2 -Wall -Wextra -pthread perf_pmu_monitor.c -o perf_pmu_monitor
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdint.h>
#include <sys/syscall.h>
#include <sys/ioctl.h>
#include <linux/perf_event.h>

/* Wrapper for the raw perf_event_open system call */
static long sys_perf_event_open(struct perf_event_attr *hw_event, pid_t pid,
                                int cpu, int group_fd, unsigned long flags) {
    return syscall(__NR_perf_event_open, hw_event, pid, cpu, group_fd, flags);
}

/* Helper to configure and open a hardware performance counter */
static int open_hardware_counter(uint64_t config_id, int group_fd) {
    struct perf_event_attr pe;
    memset(&pe, 0, sizeof(struct perf_event_attr));
    pe.type = PERF_TYPE_HARDWARE;
    pe.size = sizeof(struct perf_event_attr);
    pe.config = config_id;
    pe.disabled = (group_fd == -1) ? 1 : 0; /* Leader counter starts disabled */
    pe.exclude_kernel = 1;                 /* Focus on user-space execution */
    pe.exclude_hv = 1;
    pe.inherit = 1;

    int fd = (int)sys_perf_event_open(&pe, 0, -1, group_fd, 0);
    if (fd == -1) {
        perror("[-] Failed to open perf hardware counter");
    }
    return fd;
}

int main(void) {
    printf("[+] Initializing Linux PMU Hardware Counters via perf_event_open...\n");

    /* Create leader counter: CPU Cycles */
    int fd_cycles = open_hardware_counter(PERF_COUNT_HW_CPU_CYCLES, -1);
    if (fd_cycles == -1) {
        fprintf(stderr, "[-] Note: Hardware PMU counters may be restricted in virtualization.\n");
        return 1;
    }

    /* Create sibling counters in the same event group */
    int fd_instructions = open_hardware_counter(PERF_COUNT_HW_INSTRUCTIONS, fd_cycles);
    int fd_cache_misses = open_hardware_counter(PERF_COUNT_HW_CACHE_MISSES, fd_cycles);

    /* Reset and enable the counter group */
    ioctl(fd_cycles, PERF_EVENT_IOC_RESET, PERF_IOC_FLAG_GROUP);
    ioctl(fd_cycles, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP);

    /* Workload: Intensive matrix computation */
    const size_t N = 2048;
    int *array = malloc(N * N * sizeof(int));
    if (!array) {
        perror("malloc");
        return 1;
    }

    /* Strided access pattern designed to trigger cache misses */
    long sum = 0;
    for (size_t col = 0; col < N; col++) {
        for (size_t row = 0; row < N; row++) {
            array[row * N + col] = (int)(row + col);
            sum += array[row * N + col];
        }
    }

    /* Disable counter group */
    ioctl(fd_cycles, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP);

    /* Read final counts */
    uint64_t count_cycles = 0;
    uint64_t count_instructions = 0;
    uint64_t count_cache_misses = 0;

    read(fd_cycles, &count_cycles, sizeof(uint64_t));
    read(fd_instructions, &count_instructions, sizeof(uint64_t));
    read(fd_cache_misses, &count_cache_misses, sizeof(uint64_t));

    close(fd_cycles);
    close(fd_instructions);
    close(fd_cache_misses);
    free(array);

    /* Compute derived architectural metrics */
    double ipc = (count_cycles > 0) ? ((double)count_instructions / (double)count_cycles) : 0.0;
    printf("\n=== PMU Telemetry Results ===\n");
    printf("Result checksum    : %ld\n", sum);
    printf("CPU Cycles         : %lu\n", count_cycles);
    printf("Instructions       : %lu\n", count_instructions);
    printf("Cache Misses       : %lu\n", count_cache_misses);
    printf("Instructions / Cyc : %.3f IPC\n", ipc);

    return 0;
}
```

---

## 6. Production War Story: The False Sharing Thrashing Outage

### The Incident
An enterprise stock order-matching engine deployed on a dual-socket 64-core AMD EPYC server suffered an unexpected performance collapse during peak morning trading. The engineering team observed aggregate server CPU utilization spike to $100\%$, yet trading transaction throughput dropped from $450,000\text{ orders/sec}$ to under $18,000\text{ orders/sec}$. Average order latency degraded from $12\mu s$ to over $8,500\mu s$.

### The Investigation
Initial investigation with traditional tools (`top`, `vmstat`, `iostat`) provided no clues: context switches were minimal, disk I/O was zero, and network packet queues were completely clear.

The team ran `perf stat` across the application threads:
```bash
perf stat -e cycles,instructions,L1-dcache-load-misses -p $(pgrep order_engine) -- sleep 5
```

The output exposed an immediate red flag:
- Instructions Per Cycle ($IPC$) had dropped from normal values ($2.1$) to an abysmal **$0.07$**.
- More than $95\%$ of CPU cycles were spent stalled on memory loads.

The team followed up with `perf c2c` (Cache-to-Cache coherency analyzer):
```bash
perf c2c record -p $(pgrep order_engine) -- sleep 10
perf c2c report --stdio
```

`perf c2c` revealed massive **HITM (Hit in Modified Cache)** events concentrated on a single 64-byte cache line:
```text
Trace: Node 0 Core 4 wrote to 0x7fff89012a40 (Cache Line [64 Bytes])
State: MESI Invalidated in Node 1 Core 32 ... 14,200,000 remote HITM stalls
```

### The Root Cause
A recent commit had refactored the thread worker metrics tracking into a contiguous array of C structs:
```c
struct thread_worker_metrics {
    uint64_t processed_orders;   /* 8 bytes */
    uint64_t rejected_orders;    /* 8 bytes */
}; /* Total struct size: 16 bytes */

struct thread_worker_metrics worker_stats[64];
```
Because each `struct thread_worker_metrics` occupied only 16 bytes, **four different CPU cores** were concurrently updating counters located within the exact same 64-byte L1 cache line ($4 \times 16 = 64$).

Whenever Core 0 incremented `worker_stats[0].processed_orders`, the hardware cache coherency controller (MESI protocol) broadcast an **Invalidate** signal across the CPU interconnect bus. This invalidated the cache line in the L1/L2 caches of Cores 1, 2, and 3. When Core 1 subsequently updated its counter, it stalled for hundreds of cycles waiting for the cache line to bounce across sockets (**false sharing**). The CPU cores spent $93\%$ of their time waiting for cache line ownership transfers.

### The Remediation
The developers aligned each per-thread struct to a 64-byte cache line boundary using GCC's `aligned` attribute:
```c
struct thread_worker_metrics {
    uint64_t processed_orders;
    uint64_t rejected_orders;
} __attribute__((aligned(64))); /* Pad to full 64-byte cache line */
```

After deploying the fix, false sharing evaporated, IPC restored from $0.07$ to $2.2$, and order-matching throughput surged back to $480,000\text{ orders/sec}$.

# Day 76: BCC Tools: execsnoop, opensnoop, biosnoop

While raw eBPF programming involves writing C bytecode, configuring verifier constraints, and managing system call interfaces, the **BPF Compiler Collection (BCC)** provides a high-level toolkit and SDK that makes kernel observability accessible for production operations. Created by Brendan Gregg and the Linux kernel community, BCC bundles dozens of purpose-built diagnostic tools that trace short-lived process lifecycles, filesystem latency, block I/O bottlenecks, and network flows with near-zero runtime overhead. Among these, the triad of `execsnoop`, `opensnoop`, and `biosnoop` forms the foundation of modern Linux systems forensics.

---

## 1. The BCC Architecture: Dual-Language Tracing Pipeline

BCC combines a user-space Python or C++ driver frontend with an in-kernel Clang/LLVM C backend:

```text
[User Space]  Python Controller Script
                     |
              Embedded C Source Code String
                     |
              Clang / LLVM JIT Compiler (via libbcc)
                     | Compiles C string to eBPF bytecode at runtime
                     V
[Kernel Space]       sys_bpf(BPF_PROG_LOAD)
                     |
              In-Kernel Verifier & JIT
                     |
              Attach to Probe: kprobe, kretprobe, tracepoint
                     |
              Capture Kernel Events
                     |
              BPF_PERF_OUTPUT / BPF_MAP_TYPE_RINGBUF
                     | Lockless ring buffer push
                     V
[User Space]  Python script reads struct from ring buffer & formats table
```

### Tracepoints vs. Kprobes

BCC tools hook into kernel execution using two primary instrumentation technologies:

| Feature | Kernel Tracepoints | Kernel Probes (Kprobes) |
| :--- | :--- | :--- |
| **Stability** | Highly Stable ABI (guaranteed across kernel versions) | Fragile (depends on internal function names and signatures) |
| **Location** | Pre-defined static instrumentation points in kernel C code | Dynamic: can attach to virtually any instruction in kernel memory |
| **Performance** | Extremely fast: conditional branch if disabled | Fast, but uses breakpoint or ftrace dynamic NOP patching |
| **Examples** | `sched:sched_process_exec`, `syscalls:sys_enter_openat` | `kprobe:do_sys_openat2`, `kretprobe:vfs_read` |

---

## 2. In-Depth Analysis of Core BCC Tools

### 1. `execsnoop` (Tracing Short-Lived Process Storms)

Traditional process monitors (`top`, `ps`, `htop`) sample the `/proc` filesystem at periodic intervals (e.g. every 1 to 3 seconds). If an application, cron job, or build script spawns thousands of short-lived child processes (e.g. `sh`, `grep`, `sed`, `awk`) that execute in 5 milliseconds and terminate, traditional monitoring tools will **completely miss them**.

`execsnoop` hooks into the kernel's `sched:sched_process_exec` tracepoint (or `sys_enter_execve`). Every time `execve(2)` is invoked, the kernel eBPF program:
1. Records the process ID (`pid`), parent process ID (`ppid`), user ID (`uid`), and process name (`comm`).
2. Iterates over the command-line argument vector (`argv`).
3. Emits an event struct to user space via the perf ring buffer.

### 2. `opensnoop` (File Access & Latency Telemetry)

When an application fails to start due to missing configuration files, or exhibits unexplained I/O stalls during file discovery, `opensnoop` traces every call to `open(2)` and `openat(2)`.

It hooks:
- **`sys_enter_openat`**: Captures the target filename string, directory file descriptor (`dfd`), open flags (`O_RDONLY`, `O_CREAT`, `O_DIRECT`), and file mode. It stores an entry timestamp in a BPF hash map keyed by thread ID (`tid`).
- **`sys_exit_openat`**: Retrieves the start timestamp from the hash map, calculates the elapsed time in microseconds, records the return file descriptor (or negative error code, such as `-ENOENT`), and deletes the hash map entry.

### 3. `biosnoop` (Block Device I/O Latency Breakdown)

Standard metrics tools like `iostat` report aggregate averages across a sampling window (e.g. 5 seconds). They cannot isolate individual I/O requests that suffer tail-latency stalls.

`biosnoop` hooks the kernel's block layer tracepoints:
1. `block:block_rq_issue`: When a block I/O request is dispatched to the storage driver queue, it records the sector number, byte length, read/write flags, and timestamp in a hash map.
2. `block:block_rq_complete`: When the disk controller generates an interrupt signaling completion, it retrieves the issue timestamp, calculates the total hardware service time, logs the disk device name, and prints the latency.

---

## 3. Kernel C Data Structures & Event Structs

The kernel represents block storage requests using `struct request` and `struct bio`, defined in `<linux/blkdev.h>`:

```c
#include <linux/blkdev.h>
#include <linux/bio.h>
#include <stdint.h>

/*
 * struct bio - Block I/O unit representing an in-flight I/O transfer
 */
struct bio {
    struct bio          *bi_next;       /* Offset:  0, Size: 8 bytes - Request queue list */
    struct block_device *bi_bdev;       /* Offset:  8, Size: 8 bytes - Target disk device */
    uint8_t             bi_opf;         /* Offset: 16, Size: 1 byte  - Operation flags (REQ_OP_READ/WRITE) */
    uint16_t            bi_flags;       /* Offset: 18, Size: 2 bytes - Status flags */
    uint16_t            bi_ioprio;      /* Offset: 20, Size: 2 bytes - I/O priority */
    struct bvec_iter    bi_iter;        /* Offset: 24, Size: 32 bytes - Sector and size iterator */
};

/*
 * struct biosnoop_event - Event transmitted from eBPF ring buffer to user space
 */
struct biosnoop_event {
    uint64_t sector;            /* Starting disk sector */
    uint32_t bytes;             /* Total transfer length in bytes */
    uint32_t pid;               /* Originating process ID */
    char     comm[16];          /* Process command name */
    char     disk_name[32];     /* Target block device (e.g. nvme0n1, sda) */
    uint64_t queue_time_ns;     /* Duration spent in device queue */
    uint64_t io_time_ns;        /* Duration spent executing on hardware disk controller */
    uint8_t  rwflag;            /* 0 = Read, 1 = Write */
};
```

---

## 4. Mathematical Foundations of Block I/O Queuing

Evaluating storage performance with `biosnoop` requires distinguishing between **Queue Wait Time** and **Disk Service Time**.

### Latency Decomposition

Let $t_{\text{insert}}$ be the timestamp when a filesystem submits a block request to the I/O scheduler. Let $t_{\text{issue}}$ be the timestamp when the request is sent to the physical device controller. Let $t_{\text{complete}}$ be the completion interrupt timestamp:
$$t_{\text{wait}} = t_{\text{issue}} - t_{\text{insert}} \quad (\text{Queue Wait Time in Software Scheduler})$$
$$t_{\text{service}} = t_{\text{complete}} - t_{\text{issue}} \quad (\text{Hardware Disk Service Time})$$
$$t_{\text{total}} = t_{\text{wait}} + t_{\text{service}}$$

- If $t_{\text{wait}}$ is large and $t_{\text{service}}$ is small: The storage device driver or kernel scheduler is bottlenecked (queue saturation or lock contention).
- If $t_{\text{service}}$ is large: The physical storage media (NAND flash or spinning platter) is saturated or experiencing garbage collection stalls.

### Little's Law in Storage Subsystems

By Little's Law, the average number of requests in the storage subsystem ($L$) equals the arrival rate of I/O requests ($\lambda$) multiplied by the average total latency ($W = t_{\text{total}}$):
$$L = \lambda \times W$$

If an NVMe SSD sustains $\lambda = 80,000 \text{ IOPS}$ with an average latency of $W = 250\mu s$ ($0.00025\text{ s}$):
$$L = 80,000 \times 0.00025 = 20 \text{ concurrent in-flight requests}$$

If hardware controller stalls increase latency to $W = 5\text{ ms}$ ($0.005\text{ s}$), maintaining the same throughput requires a queue depth of:
$$L = 80,000 \times 0.005 = 400 \text{ requests}$$

Once the queue depth exceeds the hardware device's maximum queue limit (typically 64 or 128 for SATA, 1024 for NVMe), subsequent I/O requests block synchronously in the kernel, freezing applications.

---

## 5. Production Runbook: Using BCC Tools for Root Cause Analysis

### 1. Catching Fleeting Processes with execsnoop
Identify processes spawning and dying rapidly:
```bash
# Display process executions with timestamps, PID, PPID, and full arguments
sudo execsnoop -T
```
Sample output:
```text
TIME(s)     PCOMM            PID    PPID   RET ARGS
07:15:02    check_health.sh  41201  1200     0 /bin/bash /opt/scripts/check_health.sh
07:15:02    curl             41202  41201    0 curl -s proto-clear://127.0.0.1:8080/health
07:15:02    grep             41203  41201    0 grep UP
```

### 2. Diagnosing Failed Configuration Lookups with opensnoop
Track file access errors (`-x` logs only failed open calls):
```bash
# Log only failed open attempts with latency
sudo opensnoop -x -T
```
Sample output:
```text
TIME(s)     PID    COMM               FD ERR PATH
07:15:10    8812   nginx              -1   2 /etc/nginx/conf.d/upstream_ssl.conf
07:15:10    8812   nginx              -1  13 /var/log/nginx/audit.log
```
*Analysis*: Error `2` corresponds to `ENOENT` (No such file or directory); error `13` corresponds to `EACCES` (Permission denied).

### 3. Pinpointing Disk Outliers with biosnoop
Identify which files and processes cause disk latency spikes:
```bash
sudo biosnoop -Q
```
Sample output:
```text
TIME(s)     COMM           PID    DISK    T  SECTOR     BYTES  QUE(ms) LAT(ms)
07:15:20    kcompactd0     110    nvme0n1 W  12489120   65536     0.02    0.15
07:15:21    postgres       4810   nvme0n1 W  48102944    4096     0.05   42.10
```
*Analysis*: A write of 4096 bytes from `postgres` took $42.10\text{ ms}$, indicating an SSD write buffer flush or NAND flash garbage collection freeze.

---

## 6. Compilable C Implementation: Standalone Event Consumer

The following C program simulates reading block I/O completion telemetry events from a binary ring buffer, calculating queue wait versus service latency and flagging disk performance outliers.

```c
/*
 * biosnoop_consumer.c - Standalone Block I/O Event Reader and Latency Analyzer
 * Compile with: gcc -O2 -Wall -Wextra -pthread biosnoop_consumer.c -o biosnoop_consumer
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>

/* Binary event structure matching BCC kernel output */
struct biosnoop_event {
    uint64_t sector;
    uint32_t bytes;
    uint32_t pid;
    char     comm[16];
    char     disk_name[16];
    uint64_t queue_time_us;
    uint64_t service_time_us;
    uint8_t  is_write;
};

/* Processes and evaluates individual block I/O telemetry records */
static void process_bio_event(const struct biosnoop_event *ev) {
    uint64_t total_latency_us = ev->queue_time_us + ev->service_time_us;
    const char *flag = "   ";

    /* Flag latency anomalies exceeding 10 ms (10,000 us) */
    if (total_latency_us >= 10000) {
        flag = "[!]";
    }

    printf("%s %-12s PID=%-6u DISK=%-8s %s %8u B | Q=%4lu us | Svc=%5lu us | Total=%6lu us\n",
           flag,
           ev->comm,
           ev->pid,
           ev->disk_name,
           ev->is_write ? "WRITE" : "READ ",
           ev->bytes,
           ev->queue_time_us,
           ev->service_time_us,
           total_latency_us);
}

int main(void) {
    printf("[+] Initializing Block I/O Latency Analyzer...\n\n");
    printf("%-3s %-12s %-10s %-12s %-5s %10s   %-11s %-13s %-15s\n",
           "FLG", "COMM", "PID", "DISK", "TYPE", "BYTES", "QUEUE", "SERVICE", "TOTAL");
    printf("----------------------------------------------------------------------------------------\n");

    /* Simulated stream of block I/O events */
    struct biosnoop_event events[] = {
        { 102400, 4096,  1201, "redis-server", "nvme0n1", 12,   85,    1 },
        { 204800, 16384, 1201, "redis-server", "nvme0n1", 15,   110,   1 },
        { 509200, 8192,  3400, "postgres",     "sda",     40,   2200,  0 },
        { 819200, 4096,  3400, "postgres",     "sda",     55,   48500, 1 }, /* Latency outlier! */
        { 900100, 65536, 880,  "jbd2/dm-0-8",  "nvme0n1", 20,   180,   1 }
    };

    size_t num_events = sizeof(events) / sizeof(events[0]);
    for (size_t i = 0; i < num_events; i++) {
        process_bio_event(&events[i]);
    }

    printf("\n[*] Block I/O telemetry processing complete.\n");
    return 0;
}
```

---

## 7. Production War Story: The 100% CPU Cron Thrashing Outage

### The Incident
A high-volume Kubernetes worker node running 40 microservices suddenly began alerting on $100\%$ CPU utilization. System load average spiked from a healthy $4.5$ to over **$240$**. Pods running on the node missed liveness probes and were terminated by the kubelet.

Curiously, running `top` or `ps aux` showed no single process consuming more than $1\%$ CPU. The aggregate CPU was mysteriously consumed by system CPU time (`%sy`), yet no process stood out.

### The Investigation
Traditional sampling tools (`top`) refresh every 1 or 2 seconds. The site reliability team suspected that processes were being created and destroyed between `top` refresh cycles.

An engineer executed `execsnoop`:
```bash
sudo execsnoop -T
```

Instantly, the terminal flooded with thousands of lines per second:
```text
TIME(s)     PCOMM            PID    PPID   RET ARGS
08:20:01    monitor.sh       91001  1120     0 /bin/sh /usr/local/bin/monitor.sh
08:20:01    date             91002  91001    0 date +%s
08:20:01    awk              91003  91001    0 awk {print $1}
08:20:01    cut              91004  91001    0 cut -d: -f2
08:20:01    grep             91005  91001    0 grep -i error
08:20:01    sed              91006  91001    0 sed s/foo/bar/
... (4,200 process executions per second!)
```

### The Root Cause
A legacy diagnostic bash script (`monitor.sh`) deployed via cron had an infinite `while true` loop without a `sleep` statement:
```bash
while true; do
    DATE=$(date +%s)
    STATUS=$(cat /proc/loadavg | awk '{print $1}' | cut -d. -f1)
    # Missing sleep 1!
done
```
The script was executing in a tight loop, spawning a subshell (`fork`) and calling `execve()` for `date`, `cat`, `awk`, and `cut` over **4,000 times per second**.

Each execution forced the Linux kernel to:
1. Allocate new `task_struct` and `mm_struct` data structures.
2. Duplicate page tables (`copy_page_range`).
3. Teardown the memory mappings on `exit()`.
4. Contend on the kernel process table locks (`tasklist_lock`).

Because each utility executed in under 2 milliseconds, `top` never caught them in its sampling window. The kernel spent all its CPU cycles in page table allocation and process destruction.

### The Remediation
The SRE team immediately killed the runaway parent script (`kill -9 1120`). Within 1 second, load average plunged from 240 back to 4.2, and CPU utilization returned to normal. The team replaced the shell script with an in-process Go daemon that reads `/proc/loadavg` natively without spawning subprocesses.

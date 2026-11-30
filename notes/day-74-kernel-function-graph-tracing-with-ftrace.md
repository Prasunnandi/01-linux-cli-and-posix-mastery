# Day 74: Kernel Function Graph Tracing with ftrace

While user-space tools like `strace` and `ltrace` reveal how an application requests operating system services, they cannot show what occurs *inside* the Linux kernel once a system call begins execution. When an application stalls inside `sys_read()`, `sys_epoll_wait()`, or during a TCP network packet transmit, the internal kernel execution graph remains a black box. The Linux kernel's built-in tracer, **ftrace** (Function Tracer), provides in-depth visibility into kernel function execution, call graphs, interrupt latencies, and scheduling events with minimal runtime overhead.

---

## 1. The Architecture of ftrace & tracefs

`ftrace` is integrated directly into the Linux kernel core. It does not require external kernel modules or user-space daemons. All interactions occur through a pseudo-filesystem mounted at `/sys/kernel/tracing` (or historically `/sys/kernel/debug/tracing`), known as **tracefs**.

### Dynamic ftrace & 5-Byte NOP Patching

Historically, instrumenting C programs required compiling with `-pg`, causing the compiler to insert a call to `mcount()` or `__fentry__()` at the very beginning of every single function. In a kernel with 50,000+ functions, calling a tracer function on every execution would decimate system performance by $25\% - 30\%$.

Modern Linux kernels utilize **Dynamic ftrace** (`CONFIG_DYNAMIC_FTRACE`):
1. **Compile Time**: The kernel is built with `-fpatchable-function-entry=5` (or `-pg -mfentry` on x86-64), which places a 5-byte instruction slot at the start of every function prologue.
2. **Boot Time / Post-Link**: The kernel scanning script (`recordmcount`) records the memory addresses of all function prologues into a lookup table. During early boot, the kernel overwrites every 5-byte call instruction with a 5-byte **NOP** (`nop` / `0x0f 0x1f 0x44 0x00 0x00`).
3. **Runtime Zero Overhead**: When ftrace is inactive, every kernel function executes normal NOP instructions, consuming less than $0.1\%$ CPU overhead.
4. **Activation**: When an engineer enables tracing for specific functions (via `set_ftrace_filter`), the kernel uses text-patching (`stop_machine` or int3 breakpoint patching) to replace the 5-byte NOPs of those specific functions with a direct call to `ftrace_caller`.

### The Function Graph Tracer (`function_graph`)

While the basic `function` tracer records only when a function is entered, the **`function_graph`** tracer captures both entry and exit:
- **On Entry**: ftrace intercepts the function call and pushes the original return address onto a per-task shadow return stack (`task_struct->ret_stack`), replacing the real return address on the CPU stack with a hook function (`return_to_handler`).
- **On Return**: When the function executes `ret`, it jumps to `return_to_handler`. This hook logs the exit timestamp, calculates the exact execution duration ($\Delta t$), restores the original return address, and jumps back to the true caller.

This produces an indented call tree with microsecond timing:
```text
 1)               |  sys_read() {
 1)               |    vfs_read() {
 1)               |      ext4_file_read_iter() {
 1)   0.210 us    |        generic_file_read_iter();
 1)   1.450 us    |      }
 1)   2.100 us    |    }
 1)   3.820 us    |  }
```

---

## 2. Kernel C Data Structures & Binary Interfaces

The kernel defines ftrace registration and function graph structures in `<linux/ftrace.h>`:

```c
#include <linux/ftrace.h>
#include <stdint.h>

/*
 * struct ftrace_graph_ent - Entry event in function graph tracer
 * Passed to graph entry callback on function invocation
 */
struct ftrace_graph_ent {
    unsigned long func;         /* Function memory address being called */
    int depth;                  /* Current call nesting depth (for indentation) */
};

/*
 * struct ftrace_graph_ret - Return event in function graph tracer
 * Passed to graph return callback on function return
 */
struct ftrace_graph_ret {
    unsigned long func;         /* Function memory address returning */
    int depth;                  /* Current call nesting depth */
    uint64_t calltime;          /* Timestamp at entry (nanoseconds) */
    uint64_t rettime;           /* Timestamp at return (nanoseconds) */
    unsigned long overrun;      /* Number of dropped frames due to stack overflow */
};

/*
 * struct ftrace_ops - Function tracer configuration structure
 * Registered via register_ftrace_function(struct ftrace_ops *ops)
 */
struct ftrace_ops {
    void (*func)(unsigned long ip, unsigned long parent_ip,
                 struct ftrace_ops *op, struct ftrace_regs *fregs);
    struct ftrace_ops *next;
    unsigned long flags;        /* FTRACE_OPS_FL_* flags */
    void *private;
    int __percpu *disabled;
    size_t size;
};
```

### The Ret-Stack (Shadow Call Stack)

In `struct task_struct`, the kernel maintains a dynamically allocated array of `struct ftrace_ret_stack`:

```c
struct ftrace_ret_stack {
    unsigned long ret;          /* Original return address on CPU stack */
    unsigned long func;         /* Function address being traced */
    uint64_t calltime;          /* Entry timestamp */
    unsigned long fp;           /* Frame pointer */
};
```
By default, the shadow stack supports a call depth of 32 or 64 nested functions (`FTRACE_RETFUNC_DEPTH`).

---

## 3. Mathematical Foundations: Overhead & Latency Filtering

Understanding ftrace measurement precision requires modeling instrumented execution duration.

### Function Duration & Self-Time Calculation

Let $t_{\text{entry}}$ and $t_{\text{ret}}$ denote the timestamps recorded by the function graph tracer:
$$\Delta t_{\text{cumulative}} = t_{\text{ret}} - t_{\text{entry}}$$

If function $A$ calls child functions $B_1, B_2, \dots, B_k$, the **self-time** (time spent exclusively executing instructions in function $A$) is derived by subtracting the cumulative durations of all child functions:
$$\Delta t_{\text{self}}(A) = \Delta t_{\text{cumulative}}(A) - \sum_{i=1}^{k} \Delta t_{\text{cumulative}}(B_i)$$

### Latency Threshold Filtering

In production latency troubleshooting, logging every single function call floods the tracefs ring buffer within seconds. To isolate bottlenecks, ftrace provides the `tracing_thresh` register.

The kernel applies an in-line condition:
$$\text{Record Event} \iff \Delta t_{\text{cumulative}} \ge \text{threshold}$$

If `tracing_thresh` is set to $10,000$ (representing $10\text{ milliseconds}$), any function executing faster than $10\text{ ms}$ is discarded in kernel space without being written to the ring buffer, reducing tracing I/O overhead to zero for fast-path executions.

---

## 4. Production Runbook: Using tracefs for Kernel Profiling

All ftrace controls are accessed by reading and writing pseudo-files in `/sys/kernel/tracing`:

### Step 1: Clear and Reset Tracer State
```bash
cd /sys/kernel/tracing

# Disable tracing during configuration
echo 0 > tracing_on
echo nop > current_tracer
echo > trace
```

### Step 2: Configure Function Graph Tracing for a Specific Subsystem
Trace only networking packet reception functions:
```bash
# Set filter to network receive path
echo 'netif_receive_skb*' > set_ftrace_filter

# Set tracer to function graph
echo function_graph > current_tracer

# Limit graph depth to avoid excessive nesting
echo 4 > max_graph_depth

# Log only calls taking longer than 50 microseconds
echo 50 > tracing_thresh
```

### Step 3: Filter by Process ID (PID)
To trace kernel execution triggered by a specific process:
```bash
echo $(pgrep my_service) > set_ftrace_pid
```

### Step 4: Capture and View Trace Output
```bash
echo 1 > tracing_on
sleep 5
echo 0 > tracing_on

# Display recorded call tree
cat trace | head -n 40
```

---

## 5. Compilable C Implementation: Automated tracefs Controller

The following C program programmatically interacts with `/sys/kernel/tracing` via standard POSIX file I/O, configuring function graph tracing around a kernel system call.

```c
/*
 * ftrace_controller.c - Programmatic tracefs controller
 * Compile with: gcc -O2 -Wall -Wextra -pthread ftrace_controller.c -o ftrace_controller
 * Execute with: sudo ./ftrace_controller
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>

#define TRACEFS_PATH "/sys/kernel/tracing"

/* Helper to write string into a tracefs control file */
static int write_tracefs(const char *file, const char *val) {
    char path[256];
    snprintf(path, sizeof(path), "%s/%s", TRACEFS_PATH, file);

    int fd = open(path, O_WRONLY | O_TRUNC);
    if (fd < 0) {
        /* Fallback for systems mounting tracefs under /sys/kernel/debug/tracing */
        snprintf(path, sizeof(path), "/sys/kernel/debug/tracing/%s", file);
        fd = open(path, O_WRONLY | O_TRUNC);
        if (fd < 0) {
            fprintf(stderr, "[-] Failed to open %s: %s\n", path, strerror(errno));
            return -1;
        }
    }

    size_t len = strlen(val);
    if (write(fd, val, len) != (ssize_t)len) {
        fprintf(stderr, "[-] Failed to write to %s\n", path);
        close(fd);
        return -1;
    }

    close(fd);
    return 0;
}

int main(void) {
    if (geteuid() != 0) {
        fprintf(stderr, "[-] Note: Controlling ftrace tracefs requires root privileges (CAP_SYS_ADMIN).\n");
        return 1;
    }

    printf("[+] Configuring ftrace function_graph tracer via tracefs...\n");

    /* 1. Reset state */
    write_tracefs("tracing_on", "0");
    write_tracefs("current_tracer", "nop");
    write_tracefs("trace", "");

    /* 2. Configure function graph tracer for VFS read operations */
    if (write_tracefs("set_ftrace_filter", "vfs_read*") < 0) {
        return 1;
    }
    if (write_tracefs("current_tracer", "function_graph") < 0) {
        return 1;
    }

    /* 3. Enable tracing */
    printf("[+] Enabling tracer for 2 seconds...\n");
    write_tracefs("tracing_on", "1");

    /* Trigger target kernel activity */
    int dummy_fd = open("/etc/hosts", O_RDONLY);
    if (dummy_fd >= 0) {
        char buf[64];
        read(dummy_fd, buf, sizeof(buf));
        close(dummy_fd);
    }

    sleep(1);
    write_tracefs("tracing_on", "0");
    printf("[+] Tracing disabled. Trace data captured successfully in /sys/kernel/tracing/trace.\n");

    return 0;
}
```

---

## 6. Production War Story: The 50ms FIB Route Lookup Contention

### The Incident
A tier-1 content delivery network (CDN) edge proxy handling over $1.2\text{ million packets/second}$ experienced periodic tail latency spikes. Every 15 minutes, the $99.9\text{th}$ percentile response latency spiked from $1.5\text{ ms}$ to over **$55\text{ ms}$**, causing video playback buffering for tens of thousands of concurrent viewers.

Application profiling showed that the user-space proxy threads were completely idle, waiting inside `sendmsg(2)`.

### The Investigation
Traditional metrics showed no CPU starvation and no packet drops. The engineering team deployed `ftrace` with the `function_graph` tracer to profile the kernel network transmission path:

```bash
cd /sys/kernel/tracing
echo 0 > tracing_on
echo 'ip_finish_output*' > set_ftrace_filter
echo function_graph > current_tracer
echo 10000 > tracing_thresh   # Flag any call lasting longer than 10 ms (10,000 us)
echo 1 > tracing_on
```

Within minutes, the threshold filter captured an event:

```text
 4)               |  ip_finish_output2() {
 4)               |    __ip_finish_output() {
 4)               |      ip_route_output_flow() {
 4)               |        fib_lookup() {
 4)               |          fib_table_lookup() {
 4) * 48210.4 us  |            _raw_read_lock();
 4) * 48225.1 us  |          }
 4) * 48230.8 us  |        }
 4) * 48245.2 us  |      }
 4) * 48255.0 us  |    }
 4) * 48260.1 us  |  }
```

The trace pinpointed the exact bottleneck: **`_raw_read_lock()` inside `fib_table_lookup()` was taking 48.2 milliseconds!**

### The Root Cause
A background routing daemon was refreshing the Linux kernel's routing table (Forwarding Information Base, or FIB) every 15 minutes via Netlink (`RTM_NEWROUTE` / `RTM_DELROUTE`).

The route update acquired an exclusive **write lock** (`_raw_write_lock`) on the FIB trie. Under an intense packet processing load across 64 CPU cores, all 64 cores simultaneously called `fib_table_lookup()` to route outgoing packets, spinning on the read lock while the routing table update was in progress. The lock contention stalled the entire kernel network stack for 48 milliseconds.

### The Remediation
1. The CDN team enabled **RCU-based route lookups** (`CONFIG_IP_ROUTE_CLASSID`), ensuring lockless read-side traversal of the routing trie via Read-Copy Update.
2. They batched BGP Netlink route updates using `ip route restore` instead of inserting routes one-by-one in a tight loop.

Following these changes, the 48 ms lock stall vanished completely, and $p99.9$ latency flattened to $1.8\text{ ms}$.

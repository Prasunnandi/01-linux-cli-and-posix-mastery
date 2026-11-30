# Day 72: System Call Interception with strace

When debugging production anomalies—such as an unexplained process hang, missing configuration files, connection resets, or unexpected permissions errors—`strace` is often the first diagnostic tool an engineer turns to. Operating at the boundary between user space and the Linux kernel, `strace` intercepts, decodes, and logs every system call made by a process. To wield `strace` effectively in mission-critical environments without triggering cascading service outages, an engineer must master its underlying mechanism: the `ptrace(2)` kernel subsystem.

---

## 1. The Mechanics of `ptrace(2)` & System Call Interception

The `ptrace` (process trace) system call allows one process (the *tracer*) to observe, control, and inspect the execution, memory space, and hardware registers of another process (the *tracee*).

### The Two Interception Stops per System Call

When tracing system calls via `PTRACE_SYSCALL`, the Linux kernel stops the tracee **twice** for every individual system call:

```text
[User Space]  --->  sys_enter (syscall instruction / int 0x80)
                         |
                   [Kernel Space]
                         |
                     Stop 1: Syscall-Enter-Stop
                     (Tracer reads orig_rax, rdi, rsi, rdx...)
                         |
                     Kernel executes syscall implementation
                         |
                     Stop 2: Syscall-Exit-Stop
                     (Tracer reads return value in rax)
                         |
[User Space]  <---  sys_exit (sysret / iret)
```

1. **Syscall-Enter-Stop**: The tracee is trapped immediately after executing the CPU architecture's system call instruction (e.g. `syscall` on x86-64). At this point, arguments reside in registers, but the kernel has not yet performed any work. The tracer inspects registers to determine the syscall number and arguments, and can even rewrite registers to redirect the call.
2. **Kernel Execution**: The kernel carries out the system call logic (e.g. reading from a socket buffer or writing to disk).
3. **Syscall-Exit-Stop**: Once the kernel function completes, execution pauses again right before returning to user space. The tracer inspects the return code or error number stored in the return register (`rax`).

### The Context Switch Penalty

Every ptrace stop triggers a full context switch:
1. Tracee saves architectural registers, transitions to `TASK_TRACED` state, and sleeps.
2. The kernel signals the tracer via `SIGCHLD`, waking up the tracer.
3. Tracer calls `waitpid(2)` to unblock, and calls `ptrace(PTRACE_GETREGS)` to copy registers across kernel boundaries.
4. Tracer processes the event and calls `ptrace(PTRACE_SYSCALL)` to wake up the tracee.
5. Tracee is scheduled back onto a CPU core and resumes execution.

Because each system call requires two stops, a single system call under `strace` forces **four context switches**.

---

## 2. Kernel C Data Structures & Binary Registers

On x86-64, the kernel stores architectural CPU register states in `struct user_regs_struct`, defined in `<sys/user.h>`:

```c
#include <sys/user.h>
#include <stdint.h>

/*
 * struct user_regs_struct - x86-64 hardware CPU register image
 * Retrieved via ptrace(PTRACE_GETREGS, pid, NULL, &regs)
 */
struct user_regs_struct {
    uint64_t r15;               /* Offset:   0, Size: 8 bytes */
    uint64_t r14;               /* Offset:   8, Size: 8 bytes */
    uint64_t r13;               /* Offset:  16, Size: 8 bytes */
    uint64_t r12;               /* Offset:  24, Size: 8 bytes */
    uint64_t rbp;               /* Offset:  32, Size: 8 bytes - Base pointer */
    uint64_t rbx;               /* Offset:  40, Size: 8 bytes */
    uint64_t r11;               /* Offset:  48, Size: 8 bytes */
    uint64_t r10;               /* Offset:  56, Size: 8 bytes - Syscall Arg 4 */
    uint64_t r9;                /* Offset:  64, Size: 8 bytes - Syscall Arg 6 */
    uint64_t r8;                /* Offset:  72, Size: 8 bytes - Syscall Arg 5 */
    uint64_t rax;               /* Offset:  80, Size: 8 bytes - Return value / Syscall Nr */
    uint64_t rcx;               /* Offset:  88, Size: 8 bytes */
    uint64_t rdx;               /* Offset:  96, Size: 8 bytes - Syscall Arg 3 */
    uint64_t rsi;               /* Offset: 104, Size: 8 bytes - Syscall Arg 2 */
    uint64_t rdi;               /* Offset: 112, Size: 8 bytes - Syscall Arg 1 */
    uint64_t orig_rax;          /* Offset: 120, Size: 8 bytes - Invariant Syscall Number */
    uint64_t rip;               /* Offset: 128, Size: 8 bytes - Instruction pointer */
    uint64_t cs;                /* Offset: 136, Size: 8 bytes - Code segment */
    uint64_t eflags;            /* Offset: 144, Size: 8 bytes - CPU status flags */
    uint64_t rsp;               /* Offset: 152, Size: 8 bytes - Stack pointer */
    uint64_t ss;                /* Offset: 160, Size: 8 bytes - Stack segment */
    uint64_t fs_base;           /* Offset: 168, Size: 8 bytes - TLS base pointer */
    uint64_t gs_base;           /* Offset: 176, Size: 8 bytes */
    uint64_t ds;                /* Offset: 184, Size: 8 bytes */
    uint64_t es;                /* Offset: 192, Size: 8 bytes */
    uint64_t fs;                /* Offset: 200, Size: 8 bytes */
    uint64_t gs;                /* Offset: 208, Size: 8 bytes */
}; /* Total Size: 216 bytes */
```

### The Role of `orig_rax`

When the CPU executes `syscall`, the kernel preserves the original syscall ID in `orig_rax`. During execution, the kernel overwrites `rax` with the system call's return value (e.g. `0` for success or `-EFAULT`). Without `orig_rax`, a tracer inspecting the process at `syscall-exit-stop` would have no way of knowing which system call had just concluded.

The System V AMD64 ABI assigns syscall arguments as follows:
- **Syscall Number**: `orig_rax` / `rax`
- **Argument 1**: `rdi`
- **Argument 2**: `rsi`
- **Argument 3**: `rdx`
- **Argument 4**: `r10` (Note: user-space function calls use `rcx`, but the `syscall` instruction destroys `rcx` to save `rip`, so kernel entry maps Arg 4 to `r10`)
- **Argument 5**: `r8`
- **Argument 6**: `r9`

---

## 3. Mathematical Foundations: The Latency Amplification Factor

Understanding the performance impact of `strace` requires calculating the system call latency amplification factor.

### Context Switch Latency Overhead

Let $t_{\text{native}}$ represent the execution duration of a fast, in-memory system call (e.g. `getpid` or `clock_gettime`), typically:
$$t_{\text{native}} \approx 50 \text{ to } 100 \text{ nanoseconds}$$

Let $t_{\text{cs}}$ represent the time required for a Linux context switch between two user-space processes (saving register state, updating MMU page tables, invalidating CPU pipeline, and cache warm-up):
$$t_{\text{cs}} \approx 1,200 \text{ to } 2,500 \text{ nanoseconds } (1.2 - 2.5\mu s)$$

Because each intercepted system call incurs **four context switches** plus tracer processing time ($t_{\text{tracer}}$):
$$t_{\text{overhead}} = (4 \times t_{\text{cs}}) + t_{\text{tracer}}$$
$$t_{\text{overhead}} \approx (4 \times 1,500\text{ ns}) + 1,000\text{ ns} = 7,000\text{ nanoseconds } (7\mu s)$$

### The Slowdown Ratio

The slowdown ratio $S$ is defined as:
$$S = \frac{t_{\text{intercepted}}}{t_{\text{native}}} = \frac{t_{\text{native}} + t_{\text{overhead}}}{t_{\text{native}}} = 1 + \frac{t_{\text{overhead}}}{t_{\text{native}}}$$

For a lightweight system call with $t_{\text{native}} = 70\text{ ns}$:
$$S = 1 + \frac{7,000\text{ ns}}{70\text{ ns}} = 1 + 100 = 101\times \text{ slowdown}$$

If an application performs $200,000\text{ syscalls/second}$ (typical for an HTTP reverse proxy or in-memory key-value cache), the overhead per second is:
$$\text{Total Overhead} = 200,000 \times 7\mu s = 1.4\text{ seconds of CPU wait per elapsed second}$$

This guarantees queue saturation, connection timeouts, and cascading production failure.

---

## 4. Production Runbook: Safe Usage of strace in Production

To minimize overhead and avoid crashing live production services, always adhere to strict filtering:

### 1. Filter by Specific System Calls (`-e trace=...`)
Never run an unconstrained `strace -p <PID>` on a production process. Always isolate the specific syscall domain:
```bash
# Trace only network socket operations
strace -e trace=network -p $(pgrep nginx)

# Trace only file descriptor opens and closes
strace -e trace=openat,close -p $(pgrep postgres)
```

### 2. Collect Summary Statistics with In-Kernel Filtering (`-c`)
The `-c` flag aggregates call counts, total time, and errors without printing individual syscall lines to the terminal:
```bash
strace -c -p $(pgrep redis-server)
```
Sample output:
```text
% time     seconds  usecs/call     calls    errors syscall
------ ----------- ----------- --------- --------- ----------------
 54.12    0.042100           3     12400           epoll_wait
 32.10    0.024960           2     10210           read
 13.78    0.010720           1     10200           write
------ ----------- ----------- --------- --------- ----------------
100.00    0.077780                 32810           total
```

### 3. Truncate String Dumps (`-s <size>`)
By default, `strace` captures only 32 bytes of buffer strings. Avoid expanding `-s` beyond 128 bytes on high-throughput workloads to prevent tracer I/O bottlenecks.

---

## 5. Compilable C Implementation: Minimalist strace Clone

The following C program implements an autonomous system call tracer using `fork()`, `PTRACE_TRACEME`, `PTRACE_SYSCALL`, and `PTRACE_GETREGS`.

```c
/*
 * mini_strace.c - Minimal Linux System Call Interceptor
 * Compile with: gcc -O2 -Wall -Wextra -pthread mini_strace.c -o mini_strace
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/ptrace.h>
#include <sys/wait.h>
#include <sys/user.h>
#include <sys/syscall.h>

/* Tracee process workload */
static void run_tracee_workload(void) {
    /* Allow parent to trace this child */
    if (ptrace(PTRACE_TRACEME, 0, NULL, NULL) < 0) {
        perror("[-] ptrace(TRACEME) failed");
        exit(1);
    }

    /* Stop self to give parent tracer time to attach */
    raise(SIGSTOP);

    /* Execute system calls */
    pid_t my_pid = getpid();
    write(STDOUT_FILENO, "[Child] Hello from tracee process!\n", 35);
    (void)my_pid;
    exit(0);
}

/* Tracer process event loop */
static void run_tracer(pid_t child_pid) {
    int status;
    int in_syscall = 0;
    struct user_regs_struct regs;

    /* Wait for child to raise SIGSTOP */
    waitpid(child_pid, &status, 0);

    /* Set ptrace options: kill tracee if tracer dies */
    ptrace(PTRACE_SETOPTIONS, child_pid, 0, PTRACE_O_EXITKILL);

    printf("[+] Tracer attached to PID %d. Monitoring system calls...\n", child_pid);

    while (1) {
        /* Resume child until next system call enter or exit */
        if (ptrace(PTRACE_SYSCALL, child_pid, 0, 0) < 0) {
            break;
        }

        if (waitpid(child_pid, &status, 0) < 0) {
            break;
        }

        /* Check if child exited */
        if (WIFEXITED(status)) {
            printf("[+] Child process terminated normally with status %d.\n", WEXITSTATUS(status));
            break;
        }

        /* Fetch current CPU register image */
        if (ptrace(PTRACE_GETREGS, child_pid, 0, &regs) < 0) {
            break;
        }

        if (in_syscall == 0) {
            /* Syscall Enter Stop */
            in_syscall = 1;
            printf("[Syscall Enter] ID=%3llu | Arg1(rdi)=0x%llx, Arg2(rsi)=0x%llx, Arg3(rdx)=0x%llx\n",
                   regs.orig_rax, regs.rdi, regs.rsi, regs.rdx);
        } else {
            /* Syscall Exit Stop */
            in_syscall = 0;
            printf("[Syscall Exit ] ID=%3llu | Return(rax)=%lld\n",
                   regs.orig_rax, (long long)regs.rax);
        }
    }
}

int main(void) {
    printf("[+] Launching minimalist strace demo...\n");

    pid_t child = fork();
    if (child < 0) {
        perror("fork");
        return 1;
    }

    if (child == 0) {
        run_tracee_workload();
    } else {
        run_tracer(child);
    }

    return 0;
}
```

---

## 6. Production War Story: The 30-Second API Gateway Freeze

### The Incident
During a major flash-sale event, an e-commerce platform's core API gateway (running a multi-threaded Go proxy) experienced intermittent $502\text{ Bad Gateway}$ responses. A junior reliability engineer logged into the production host and decided to inspect what the gateway process was doing by attaching `strace`:

```bash
# The fatal command:
strace -f -p $(pgrep api_gateway)
```

Within 5 seconds of executing this command:
1. API gateway throughput dropped from $45,000\text{ req/sec}$ to **zero**.
2. Upstream health-check probes failed across all 32 application load balancers.
3. The load balancers declared the entire cluster unhealthy, triggering cascading traffic redirection to backup regions, which promptly browned out under the traffic wave.

### The Root Cause
The command included the `-f` flag, instructing `strace` to trace all child threads. The Go runtime manages hundreds of OS threads with thousands of active goroutines, performing hundreds of thousands of non-blocking `futex`, `epoll_wait`, `read`, and `write` system calls per second.

Attaching `strace` forced the Linux kernel to freeze every thread twice per system call. Because `strace` is single-threaded, it serialized the execution of all 128 Go runtime threads through a single user-space process. Context switch overhead skyrocketed from $2\%$ of CPU time to **$98\%$**. Go's work-stealing scheduler locked up, network connection queues overflowed their socket backlogs, and TCP resets were sent to every connected client.

### The Remediation & Lessons Learned
1. **Never use unconstrained `strace` on high-QPS multi-threaded servers**: If `strace` is mandatory, strictly filter by thread (`-p <specific_tid>`), filter by syscall (`-e trace=connect,openat`), and collect summaries with `-c`.
2. **Prefer Zero-Overhead Dynamic Tracing**: For live production systems, modern observability tools (such as eBPF or `perf trace`) should always be preferred over `ptrace`-based utilities. eBPF executes in-kernel filter programs without context switches, incurring less than $1\%$ overhead.

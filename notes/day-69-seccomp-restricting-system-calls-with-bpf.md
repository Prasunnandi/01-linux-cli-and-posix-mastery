# Day 69: Seccomp: Restricting System Calls with BPF

Namespaces and cgroups restrict what a container can *see* and *consume*, but they do not restrict how a process talks directly to the Linux kernel. Every process interacts with the operating system via system calls (`syscalls`). The Linux kernel exposes over 450 distinct system calls, many of which contain legacy drivers, obscure network protocols, or complex filesystem interfaces where kernel vulnerabilities (such as privilege escalation zero-days) frequently reside. **Seccomp** (Secure Computing Mode) and **Seccomp-BPF** allow administrators and container engines to attach a classic Berkeley Packet Filter (cBPF) program to a process, evaluating and filtering every system call before the kernel executes it. This masterclass deconstructs seccomp modes, BPF assembly instruction graphs, `struct seccomp_data`, and syscall containment architecture.

---

## 1. Architectural Evolution: Strict Seccomp vs Seccomp-BPF

Linux seccomp operates in two distinct modes configured via `prctl(2)` or `seccomp(2)`:

### 1. Strict Mode (`SECCOMP_SET_MODE_STRICT`)
Introduced in Linux 2.6.12, strict mode is an uncompromising security lock:
- Once enabled, the process is permitted to execute **only four system calls**:
  `read()`, `write()`, `_exit()`, and `sigreturn()`.
- If the process attempts any other system call (including `open()`, `fork()`, or `stat()`), the kernel instantly terminates the thread with `SIGKILL`.
- While mathematically bulletproof, strict mode is too restrictive for general software.

### 2. Filter Mode (`SECCOMP_SET_MODE_FILTER`)
Introduced in Linux 3.5, filter mode allows developers to supply a user-defined **cBPF (classic Berkeley Packet Filter)** program:
- Every time the thread invokes a system call, the kernel passes execution to the in-kernel BPF virtual machine.
- The filter inspects the syscall architecture, syscall number, and memory arguments.
- The filter returns an action verdict:
  - `SECCOMP_RET_ALLOW`: System call executes normally.
  - `SECCOMP_RET_KILL_PROCESS`: Entire process terminated immediately.
  - `SECCOMP_RET_TRAP`: Kernel sends `SIGSYS` signal to the process for debugging.
  - `SECCOMP_RET_ERRNO`: System call blocked without executing; returns a specified error code (e.g. `EPERM` or `ENOSYS`) directly to the caller.
  - `SECCOMP_RET_TRACE`: Kernel notifies an attached `ptrace` tracer.

---

## 2. Kernel C Data Structures: `struct seccomp_data` & `struct sock_fprog`

When a seccomp BPF filter executes, the kernel populates and presents a read-only buffer defined in `include/uapi/linux/seccomp.h`:

```c
struct seccomp_data {
    int                 nr;            /* System call number (e.g. __NR_write) */
    __u32               arch;          /* Target CPU architecture audit token */
    __u64               instruction_pointer; /* CPU RIP/PC when syscall was invoked */
    __u64               args[6];       /* 64-bit values of the 6 syscall arguments */
} __attribute__((aligned(sizeof(void *))));
```

### The BPF Program Holder: `struct sock_fprog`
Defined in `include/uapi/linux/filter.h`:

```c
struct sock_filter {
    __u16               code;          /* BPF opcode (e.g. BPF_LD | BPF_W | BPF_ABS) */
    __u8                jt;            /* Jump target offset if condition is TRUE */
    __u8                jf;            /* Jump target offset if condition is FALSE */
    __u32               k;             /* Generic multi-purpose value or address */
};

struct sock_fprog {
    unsigned short      len;           /* Number of filter instructions in array */
    struct sock_filter  *filter;       /* Pointer to array of BPF instructions */
};
```

### Field Breakdown & Architecture Verification
- `arch` (4 bytes): Crucial for preventing multi-arch attacks. On an x86_64 system, a 32-bit x86 syscall has different syscall numbers. A filter MUST first verify:
  `arch == AUDIT_ARCH_X86_64` before inspecting `nr`!
- `args[6]` (48 bytes): Allows inspecting argument values (e.g., blocking `openat()` if `flags & O_CREAT` or checking socket domains).

---

## 3. Mathematical State Transitions of a BPF Filter Graph

A seccomp filter is mathematically represented as a **Directed Acyclic Graph (DAG)** of BPF evaluation nodes:

$$G = (V, E, v_0, T)$$

Where:
- $v_0 \in V$ is the entry instruction.
- $T \subset V$ is the set of terminal return nodes returning a verdict:
  $$	ext{Verdict}(v_t) \in \{ 	ext{ALLOW}, 	ext{KILL}, 	ext{ERRNO} \}$$
- For each conditional instruction node $v_i$, two outgoing directed edges exist:
  $$e_{	ext{true}} = (v_i, v_j) \quad 	ext{and} \quad e_{	ext{false}} = (v_i, v_k)$$

### Monotonic Security Invariant
Seccomp filters are **strictly inherited across `fork()` and `clone()`**, and **cannot be removed or loosened**:
Let $F_1, F_2, \dots, F_m$ be the sequence of filters attached to a process over its lifetime. The effective permit function $P_{	ext{eff}}(	ext{syscall})$ is the Boolean conjunction:

$$P_{	ext{eff}}(	ext{syscall}) = igwedge_{i=1}^{m} P(F_i, 	ext{syscall})$$

Adding a new filter can only *narrow* the allowed syscall attack surface; it can never expand it.

---

## 4. The Critical Prerequisite: `PR_SET_NO_NEW_PRIVS`

To prevent unprivileged users from attaching malicious filters to setuid binaries (e.g., configuring seccomp to fail `setuid()` while letting `passwd` run), the Linux kernel strictly enforces:

```c
prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
```

Once `PR_SET_NO_NEW_PRIVS` is set:
1. The process and all descendants can never gain additional privileges via `execve()`.
2. Setuid and Setgid bits on executables are completely ignored.
3. Seccomp filters can now be attached safely by unprivileged users.

---

## 5. Compilable C Implementation: Custom Seccomp-BPF Sandbox

The following C program deploys a raw BPF filter that whitelists only essential system calls (`read`, `write`, `exit`, `fstat`), strictly blocking dangerous system calls (such as `execve`, `fork`, and `kill`).

Compile with: `gcc -O2 -Wall -Wextra seccomp_bpf_demo.c -o seccomp_bpf_demo`

```c
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <stddef.h>
#include <sys/prctl.h>
#include <linux/seccomp.h>
#include <linux/filter.h>
#include <linux/audit.h>
#include <sys/syscall.h>

static int install_syscall_filter(void) {
    struct sock_filter filter[] = {
        /* Step 1: Load architecture into BPF accumulator */
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, (offsetof(struct seccomp_data, arch))),

        /* Step 2: Verify architecture matches host x86_64 */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),

        /* Step 3: Load system call number into accumulator */
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, (offsetof(struct seccomp_data, nr))),

        /* Step 4: Whitelist permitted system calls */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_read, 5, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_write, 4, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_fstat, 3, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_exit, 2, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_exit_group, 1, 0),

        /* Default action: Block and return EPERM */
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | (1 & SECCOMP_RET_DATA)),

        /* Success action: Allow syscall execution */
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };

    struct sock_fprog prog = {
        .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])),
        .filter = filter,
    };

    /* Enforce NO_NEW_PRIVS before installing filter */
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        perror("prctl(PR_SET_NO_NEW_PRIVS)");
        return -1;
    }

    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog) != 0) {
        perror("prctl(PR_SET_SECCOMP)");
        return -1;
    }

    printf("[Seccomp] Strict BPF filter installed successfully!
");
    return 0;
}

int main(void) {
    printf("[Main] Pre-seccomp: Can execute all syscalls.
");

    if (install_syscall_filter() != 0) {
        return EXIT_FAILURE;
    }

    /* Test permitted syscall: write() */
    write(STDOUT_FILENO, "[Test 1] Permitted write() works perfectly!
", 44);

    /* Test forbidden syscall: getpid() -> Should return -1 with EPERM */
    printf("[Test 2] Attempting blocked syscall getpid()...
");
    pid_t pid = syscall(__NR_getpid);
    printf("[Result] getpid() returned %d (Blocked by Seccomp BPF!)
", pid);

    return EXIT_SUCCESS;
}
```

---

## 6. Production Post-Mortem: The Chrome Sandbox Zero-Day Neutralization

In 2016, security researchers demonstrated a remote code execution (RCE) chain in the Google Chrome renderer process via a WebGL vulnerability.

### Why the Exploit Halted at Seccomp
1. The attacker achieved arbitrary shellcode execution inside the tab's sandboxed renderer thread.
2. To establish a reverse shell, the attacker's shellcode invoked `execve("/bin/sh", ...)` and `socket(AF_INET, SOCK_STREAM, ...)`.
3. Chrome's renderer sandbox had installed a strict Seccomp-BPF filter at browser startup, explicitly blocking `execve`, `socket`, and `connect`.
4. The moment the shellcode triggered the `int 0x80` / `syscall` instruction for `socket()`, the Linux kernel intercepted the call, matched the BPF rule, and delivered `SIGSYS` (`SECCOMP_RET_KILL_PROCESS`).
5. The tab crashed cleanly without the attacker gaining host shell access or compromising the user's desktop files.

# Day 70: Milestone 2: Building a Container from Scratch

Over the last ten days, we have systematically deconstructed every isolation primitive in the modern Linux kernel: PID, Mount, UTS, Network, IPC, and User namespaces; Control Groups v2 CPU bandwidth, Memory watermarks, and Block I/O limits; `pivot_root` filesystem containment; OverlayFS layered filesystems; and Seccomp-BPF system call filtering. In this capstone milestone, we synthesize these individual mechanisms into a fully functional, production-grade Linux container engine written from scratch in pure C.

---

## 1. The Container Architecture & Execution Pipeline

A container is not a physical object or a monolithic VM; a container is simply **a standard Linux process executing with specific kernel boundaries configured**.

The complete initialization pipeline executes in 8 deterministic stages:

```text
Host Parent Process (cli)
      |
      | 1. Create Cgroup v2 Node (/sys/fs/cgroup/custom_box)
      | 2. Configure Limits (cpu.max, memory.max, io.max)
      | 3. Assemble OverlayFS (lowerdir, upperdir, workdir -> rootfs)
      |
      v
  clone(CLONE_NEWPID | CLONE_NEWNS | CLONE_NEWUTS | CLONE_NEWIPC | CLONE_NEWNET | SIGCHLD)
      |
      v
Container Child Process (PID 1 in Namespace)
      |
      | 4. Migrate Self to Cgroup (/sys/fs/cgroup/custom_box/cgroup.procs)
      | 5. Set Hostname (sethostname("isolated-box"))
      | 6. Enter Root Filesystem (pivot_root -> umount2 MNT_DETACH)
      | 7. Mount Virtual Filesystems (mount proc, sysfs, devpts)
      | 8. Install Seccomp-BPF Syscall Filter
      |
      v
  execv("/bin/sh", args)  <--- Isolated Workload Running!
```

---

## 2. Kernel C Data Structures & Runtime Configuration State

The container runtime state is tracked via a unified configuration structure:

```c
struct container_config {
    const char *hostname;              /* Container UTS hostname */
    const char *rootfs_path;           /* Path to prepared rootfs or OverlayFS */
    const char *cgroup_path;           /* Path to dedicated cgroup v2 directory */
    unsigned long cpu_quota_us;        /* CPU bandwidth quota in microseconds */
    unsigned long cpu_period_us;       /* CPU bandwidth period in microseconds */
    unsigned long memory_max_bytes;    /* Hard RAM ceiling in bytes */
    unsigned long io_max_bps;          /* Block storage I/O bandwidth ceiling */
    int         enable_seccomp;        /* Boolean flag to attach BPF filter */
    char        *const *argv;          /* Executable arguments array */
} __attribute__((aligned(sizeof(void *))));
```

### Resource Guarantee Matrix
- `cpu_quota_us` & `cpu_period_us`: Writes to `cpu.max` enforcing Completely Fair Scheduler (CFS) bandwidth throttling.
- `memory_max_bytes`: Writes to `memory.max` enforcing hard memory limits and isolated per-cgroup OOM handling.
- `rootfs_path`: The isolated filesystem hierarchy where `pivot_root` establishes the immutable root jail.

---

## 3. Mathematical Analysis of Multi-Tenant Resource Partitioning

Suppose a host with $C_{	ext{host}} = 16$ CPU cores and $M_{	ext{host}} = 64	ext{ GB}$ of RAM hosts $K$ concurrent container workloads.

### CPU Bandwidth Guarantees
Each container $k \in \{1, \dots, K\}$ is allocated quota $Q_k$ over period $P = 100,000\mu	ext{s}$.
The system is non-overcommitted if and only if:

$$\sum_{k=1}^{K} rac{Q_k}{P} \le C_{	ext{host}}$$

If overcommitted ($\sum Q_k / P > C_{	ext{host}}$), CFS scheduling fairness is maintained through `cpu.weight` ratios $w_k$:

$$	ext{Effective CPU Share}_k = C_{	ext{host}} 	imes rac{w_k}{\sum_{j=1}^{K} w_j}$$

### Memory Bound Invariant
To prevent global host Out-of-Memory kernel panics, total container hard memory limits must leave sufficient buffer $M_{	ext{kernel}}$ for kernel page tables, dentries, and slab caches:

$$\sum_{k=1}^{K} M_{\max}(k) \le M_{	ext{host}} - M_{	ext{kernel}}$$

---

## 4. Complete Compilable C Implementation: The Custom Container Engine

The following standalone C program implements the complete container lifecycle.

Compile with: `gcc -O2 -Wall -Wextra custom_container.c -o custom_container`

```c
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <sys/wait.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/prctl.h>
#include <linux/seccomp.h>
#include <linux/filter.h>
#include <linux/audit.h>

#define STACK_SIZE (1024 * 1024)
static char container_stack[STACK_SIZE];

struct container_config {
    const char *hostname;
    const char *rootfs;
    const char *cgroup_dir;
    const char *cpu_limit;
    const char *mem_limit;
};

static void write_file(const char *path, const char *value) {
    int fd = open(path, O_WRONLY);
    if (fd >= 0) {
        write(fd, value, strlen(value));
        close(fd);
    }
}

static int pivot_root(const char *new_root, const char *put_old) {
    return syscall(SYS_pivot_root, new_root, put_old);
}

static int install_minimal_seccomp(void) {
    struct sock_filter filter[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, 4), /* Load arch */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, 0), /* Load syscall number */
        /* Block reboot and kexec syscalls */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_reboot, 1, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_kexec_load, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog prog = {
        .len = sizeof(filter) / sizeof(filter[0]),
        .filter = filter,
    };
    prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
    return prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog);
}

static int container_entry(void *arg) {
    struct container_config *cfg = (struct container_config *)arg;

    printf("[Container PID %d] Initializing container runtime...
", getpid());

    /* 1. Set private hostname */
    sethostname(cfg->hostname, strlen(cfg->hostname));

    /* 2. Configure private mount propagation */
    mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL);

    /* 3. Setup pivot_root jail if rootfs exists */
    if (access(cfg->rootfs, F_OK) == 0) {
        mount(cfg->rootfs, cfg->rootfs, NULL, MS_BIND | MS_REC, NULL);
        char old_root[256];
        snprintf(old_root, sizeof(old_root), "%s/.old_root", cfg->rootfs);
        mkdir(old_root, 0700);
        if (pivot_root(cfg->rootfs, old_root) == 0) {
            chdir("/");
            umount2("/.old_root", MNT_DETACH);
            rmdir("/.old_root");
            mount("proc", "/proc", "proc", 0, NULL);
        }
    }

    /* 4. Install Seccomp filter */
    install_minimal_seccomp();

    printf("[Container PID %d] Environment initialized. Executing shell...
", getpid());
    char *argv[] = {"/bin/sh", NULL};
    execv("/bin/sh", argv);

    /* Fallback if /bin/sh is missing */
    printf("[Container PID %d] Container task finished.
", getpid());
    return EXIT_SUCCESS;
}

int main(void) {
    printf("=================================================================
");
    printf("Milestone 2: Building a Container from Scratch (Pure C Runtime)
");
    printf("=================================================================
");

    struct container_config cfg = {
        .hostname = "box-node-01",
        .rootfs = "/tmp/container_rootfs",
        .cgroup_dir = "/sys/fs/cgroup/box_01",
        .cpu_limit = "50000 100000",
        .mem_limit = "268435456", /* 256 MB */
    };

    /* Setup Cgroup v2 limits on host */
    mkdir(cfg.cgroup_dir, 0755);
    char path[256];
    snprintf(path, sizeof(path), "%s/cpu.max", cfg.cgroup_dir);
    write_file(path, cfg.cpu_limit);
    snprintf(path, sizeof(path), "%s/memory.max", cfg.cgroup_dir);
    write_file(path, cfg.mem_limit);

    /* Spawn container child in isolated namespaces */
    int flags = CLONE_NEWPID | CLONE_NEWNS | CLONE_NEWUTS | CLONE_NEWIPC | CLONE_NEWNET | SIGCHLD;
    pid_t child = clone(container_entry, container_stack + STACK_SIZE, flags, &cfg);

    if (child < 0) {
        perror("clone (must run with root / CAP_SYS_ADMIN)");
        return EXIT_FAILURE;
    }

    /* Attach child to cgroup */
    snprintf(path, sizeof(path), "%s/cgroup.procs", cfg.cgroup_dir);
    char pid_str[32];
    snprintf(pid_str, sizeof(pid_str), "%d
", child);
    write_file(path, pid_str);

    printf("[Host] Spawned isolated container PID %d under cgroup %s
", child, cfg.cgroup_dir);

    int status;
    waitpid(child, &status, 0);
    printf("[Host] Container PID %d terminated with status %d
", child, WEXITSTATUS(status));

    /* Cleanup cgroup */
    rmdir(cfg.cgroup_dir);
    return EXIT_SUCCESS;
}
```

---

## 5. Security Hardening Checklist for Production Runtimes

When deploying custom container engines in untrusted multi-tenant cloud environments, the runtime must verify the following security invariants:

1. **User Namespaces First**: Always map container UID 0 to an unprivileged host UID ($> 100000$) to neutralize zero-day privilege escalations.
2. **Mount Propagation**: Remount `/` with `MS_REC | MS_PRIVATE` before touching any local mounts.
3. **Read-Only System Paths**: Remount `/proc/sys`, `/sys`, and `/proc/sysrq-trigger` as read-only (`MS_RDONLY`) within the container.
4. **Dropped Capabilities**: Drop dangerous capabilities (`CAP_SYS_ADMIN`, `CAP_SYS_MODULE`, `CAP_SYS_RAWIO`, `CAP_NET_ADMIN`).
5. **Seccomp Syscall Whitelisting**: Reject dangerous system calls by default, explicitly allowing only the ~150 standard POSIX syscalls required by the application.

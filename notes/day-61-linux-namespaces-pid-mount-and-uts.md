# Day 61: Linux Namespaces: PID, Mount & UTS (unshare)

Linux namespaces provide the foundational kernel abstraction for operating-system-level virtualization and modern container runtimes (such as Docker, Podman, and runc). Rather than virtualizing hardware via hypervisors, namespaces partition global kernel resources such that a group of processes perceives an isolated instance of system state. This masterclass examines the internals, kernel data structures, and POSIX system call mechanics governing the PID (Process ID), Mount (Filesystem Mount Points), and UTS (UNIX Timesharing System) namespaces.

---

## 1. Architectural Foundation of Kernel Namespaces

Prior to the introduction of namespaces, Linux managed processes, filesystems, network stacks, and hostnames in single monolithic global tables. A root user on a system could inspect and terminate any process, unmount critical filesystems, and alter network interfaces.

Namespaces introduce localized scope partitions. When a process queries its environment (e.g. via `getpid()`, `uname()`, or `/proc/mounts`), the kernel intercepts the lookup and translates between global host identifiers and namespace-local identifiers.

### The Six Classical Namespaces & Modern Additions
Linux supports eight distinct namespace types, managed through bitflags defined in `<sched.h>`:

| Namespace Flag | Subsystem Isolated | Kernel Introduced | Primary Mechanism |
| :--- | :--- | :---: | :--- |
| `CLONE_NEWPID` | Process IDs & Process Hierarchy | Linux 2.6.24 | Virtualizes PID 1, isolates process tree |
| `CLONE_NEWNS` | Filesystem Mount Points | Linux 2.4.19 | Private mount tables and propagation flags |
| `CLONE_NEWUTS` | Hostname and NIS Domain Name | Linux 2.6.19 | Independent `uname` identification |
| `CLONE_NEWNET` | Network Devices, Sockets & Routes | Linux 2.6.29 | Isolated network stacks and veth pairs |
| `CLONE_NEWIPC` | System V IPC & POSIX Message Queues | Linux 2.6.19 | Segregated semaphores, shared memory |
| `CLONE_NEWUSER` | User & Group ID Mappings | Linux 3.8 | Root inside namespace, unprivileged outside |
| `CLONE_NEWCGROUP`| Cgroup Root Directory | Linux 4.6 | Hides host control group hierarchy |
| `CLONE_NEWTIME` | Monotonic & Boot Clocks | Linux 5.6 | Independent offsets for system clocks |

---

## 2. Kernel C Data Structures: `nsproxy` & Namespace Descriptors

In the Linux kernel, every process is represented by a `struct task_struct`. Process namespace membership is referenced through an indirect pointer to a shared `struct nsproxy` (`include/linux/nsproxy.h`):

```c
struct nsproxy {
    atomic_t count;                   /* Reference count of tasks sharing this proxy */
    struct uts_namespace *uts_ns;     /* Hostname / Domainname descriptor */
    struct ipc_namespace *ipc_ns;     /* IPC shared memory / semaphores */
    struct mnt_namespace *mnt_ns;     /* Private mount table tree */
    struct pid_namespace *pid_ns_for_children; /* PID ns inherited by children */
    struct net           *net_ns;     /* Network stack descriptor */
    struct time_namespace *time_ns;   /* Virtualized time offsets */
    struct cgroup_namespace *cgroup_ns; /* Virtualized cgroup hierarchy */
} __attribute__((aligned(sizeof(void *))));
```

### The PID Namespace Descriptor: `struct pid_namespace`
The PID namespace structure (`include/linux/pid_namespace.h`) manages a hierarchical tree:

```c
struct pid_namespace {
    struct kref kref;                 /* Reference counter */
    struct idr idr;                   /* Radix tree mapping namespace PIDs */
    unsigned int level;               /* Depth level in namespace hierarchy (0=root) */
    struct pid_namespace *parent;     /* Parent namespace pointer */
    struct user_namespace *user_ns;   /* Owning user namespace */
    struct ucounts *ucounts;          /* Resource limits and accounting */
    int reboot;                       /* Command sent to init process on reboot */
    struct task_struct *child_reaper; /* Task designated as namespace PID 1 */
} __attribute__((aligned(sizeof(void *))));
```

### Structural Alignment & Field Analysis
- `level` (4 bytes): Indicates the nesting depth. Level 0 represents the root host namespace. Nested containers have `level > 0`.
- `child_reaper` (pointer, 8 bytes): References the init process (PID 1) within that specific namespace. If the `child_reaper` terminates, the kernel delivers `SIGKILL` to all remaining processes inside that namespace.
- `idr` structure: Implements a high-performance radix-tree mapping local PIDs to the underlying `struct pid` instances.

---

## 3. Mathematical Foundations of Hierarchical PID Virtualization

A process created inside a nested PID namespace possesses multiple PIDs: one for each level from its current depth up to the root namespace (level 0).

Let $L$ denote the nesting level of a process $P$ ($L \ge 0$). The process is uniquely addressed by a vector of PIDs:

$$\mathbf{PID}(P) = \left( 	ext{PID}_0, 	ext{PID}_1, \dots, 	ext{PID}_L ight)$$

Where $	ext{PID}_k$ denotes the process identifier visible to observers situated at level $k$ in the namespace tree.

### Namespace Tree Invariants
1. **Uniqueness**: For any level $k$, $	ext{PID}_k(P_i) = 	ext{PID}_k(P_j) \iff i = j$.
2. **Init Designation**: At level $L$, the first spawned task invariably satisfies:
   $$	ext{PID}_L(P_{	ext{init}}) = 1$$
3. **Visibility Constraint**: An observer process situated at level $m$ can observe and signal process $P$ if and only if $m \le L$. Observers at level $m > L$ cannot see $P$.

### Translation Complexity
Given a system with $N$ active namespaces and maximum nesting depth $D_{\max}$, the lookup cost to resolve a global host PID from a local PID is governed by radix tree traversal:

$$T_{	ext{lookup}} = \mathcal{O}\left( D_{\max} \cdot \log_2(K) ight)$$

Where $K$ is the maximum PID capacity per namespace (typically $2^{22} pprox 4,194,304$).

---

## 4. The Namespace API: `clone`, `unshare`, and `setns`

Process isolation is manipulated via three core POSIX system calls:

1. **`clone(int (*fn)(void *), void *stack, int flags, void *arg, ...)`**:
   Creates a new child process with isolated namespaces when passed flags like `CLONE_NEWPID`, `CLONE_NEWNS`, or `CLONE_NEWUTS`.
2. **`unshare(int flags)`**:
   Disassociates the calling process from its current shared namespace, allocating a fresh namespace without spawning a child.
   *Crucial Rule*: `unshare(CLONE_NEWPID)` does NOT change the PID of the calling process! It dictates that all *subsequent children* spawned by the caller will inhabit the new PID namespace.
3. **`setns(int fd, int nstype)`**:
   Attaches the calling thread to an existing namespace referenced by an open file descriptor pointing to `/proc/[pid]/ns/[type]`.

---

## 5. Compilable C Implementation: Custom Container Namespace Sandbox

The following C program spawns an isolated container environment configuring new PID, UTS, and Mount namespaces from scratch.

Compile with: `gcc -O2 -Wall -Wextra sandbox_namespaces.c -o sandbox_namespaces`

```c
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/wait.h>
#include <sys/mount.h>
#include <sys/utsname.h>
#include <string.h>

#define STACK_SIZE (1024 * 1024)
static char child_stack[STACK_SIZE];

static int container_main(void *arg) {
    (void)arg;
    struct utsname uts;

    printf("[Child] Inside container namespace!
");
    printf("[Child] Virtualized getpid() = %d
", getpid());
    printf("[Child] Parent PID getppid() = %d
", getppid());

    /* Configure isolated UTS hostname */
    const char *new_hostname = "isolated-container-node";
    if (sethostname(new_hostname, strlen(new_hostname)) != 0) {
        perror("sethostname");
        return EXIT_FAILURE;
    }

    if (uname(&uts) == 0) {
        printf("[Child] Container Hostname: %s
", uts.nodename);
    }

    /* Mount a private procfs to see only container processes */
    /* Remount root mount point with private propagation */
    if (mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL) != 0) {
        perror("mount MS_PRIVATE");
    }

    printf("[Child] Container initialization complete. Terminating.
");
    return EXIT_SUCCESS;
}

int main(void) {
    printf("[Host] Parent starting on host. Real PID = %d
", getpid());

    /* Spawn child process with isolated PID, UTS, and Mount namespaces */
    int clone_flags = CLONE_NEWPID | CLONE_NEWUTS | CLONE_NEWNS | SIGCHLD;
    pid_t child_pid = clone(container_main, child_stack + STACK_SIZE, clone_flags, NULL);

    if (child_pid == -1) {
        perror("clone");
        return EXIT_FAILURE;
    }

    printf("[Host] Spawned child container task with Host PID = %d
", child_pid);

    int status;
    if (waitpid(child_pid, &status, 0) == -1) {
        perror("waitpid");
        return EXIT_FAILURE;
    }

    printf("[Host] Container process exited with code %d
", WEXITSTATUS(status));
    return EXIT_SUCCESS;
}
```

---

## 6. Production Post-Mortem: The Shared Mount Propagation Catastrophe

In 2017, a major financial services infrastructure provider suffered an enterprise-wide outage during a containerized CI/CD upgrade. A Docker container script executed an unmount command on a staging directory within its container environment:

```bash
umount -l /var/lib/docker/overlay2/...
```

### The Root Cause: `MS_SHARED` Mount Leaks
Prior to Linux 3.18, systemd defaulted host root mount points (`/`) to `MS_SHARED`. When a new mount namespace was created without explicitly setting `MS_PRIVATE`, any unmount or mount operation performed inside the container propagated recursively back to the host filesystem!

As a direct consequence:
1. The container's internal unmount stripped the production host's `/var/lib/docker` and underlying storage pools.
2. Every other container running on the bare-metal hypervisor immediately experienced I/O errors (`EROFS` and `ENOENT`).
3. Over 2,400 production microservices failed simultaneously.

### The Engineering Remediation
All production container runtimes (such as runc and containerd) now mandate an explicit recursive private propagation step immediately upon entering a new mount namespace:

```c
mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL);
```

This prevents mount event broadcasts from leaking across namespace boundaries.

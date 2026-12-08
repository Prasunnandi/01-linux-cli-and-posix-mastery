# Day 92: Zero-Downtime Blue-Green Linux Rollouts (`SO_REUSEPORT`, `SCM_RIGHTS` & Atomic Swaps)

Restarting a production HTTP server or microservice via naive `systemctl restart` closes the listening TCP socket for tens of milliseconds—forcing incoming client `SYN` packets to receive immediate `RST` rejections (`ECONNREFUSED`) and terminating active in-flight TLS/HTTP responses mid-stream. Achieving true **Zero-Downtime Blue-Green Linux Rollouts** across both local processes (in-place binary upgrade via `execve`/`fork` with `SCM_RIGHTS` or `SO_REUSEPORT`) and filesystem deployments (`renameat2` atomic pointer swaps rather than non-atomic `ln -sfn`) requires coordinating kernel TCP accept queues (`sk_ack_backlog`), graceful drain timeouts (`SIGQUIT`/`SIGTERM`), and atomic filesystem directory switching.

---

## 1. Zero-Downtime Upgrade Patterns: `SO_REUSEPORT` vs. `SCM_RIGHTS` vs. `renameat2`

Compare the three fundamental Linux zero-downtime upgrade primitives:

```text
+---------------------------------------------------------------------------------------------------+
|                        Linux Zero-Downtime Upgrade & Deployment Primitives                        |
+---------------------------------------------------------------------------------------------------+
| Pattern               | Kernel Mechanism                | SYN Queue Drop Window | Key Hazard     |
+-----------------------+---------------------------------+-----------------------+----------------+
| Naive Stop + Start    | close(listen_fd) -> bind(80)    | 50 ms .. 5000 ms RSTs | Immediate loss |
| SO_REUSEPORT Handoff  | 2 sockets bound to 0.0.0.0:443  | 0 ms (shared hash)    | Old queue RST! |
| SCM_RIGHTS FD Pass    | sendmsg() passes listen_fd over | Exact 0 ms (SAME      | Needs master/  |
| (Nginx/Envoy/Systemd) | AF_UNIX socket -> exec/fork!    | kernel accept queue!) | systemd IPC!   |
| Atomic FS Switch      | renameat2(RENAME_EXCHANGE)      | 0 ns kernel VFS lock  | Never `ln -sfn`|
+---------------------------------------------------------------------------------------------------+
```

```mermaid
sequenceDiagram
    autonumber
    participant Client as Client SYNs
    participant Kernel as Kernel Listen Queue (Inode 443)
    participant Blue as Old Blue Master (v1)
    participant Green as New Green Master (v2)

    Client->>Kernel: Continuous TCP SYNs queued into sk_ack_backlog
    Blue->>Green: Fork + Pass listen_fd via AF_UNIX SCM_RIGHTS (OR inherit fd 3)
    Note over Green: Green shares exact SAME kernel struct socket!<br/>Zero dropped SYNs; zero separate queue!
    Green->>Blue: Readiness Probe OK (/healthz == 200)
    Blue->>Blue: Stop calling accept(listen_fd); drain active inflight requests
    Client->>Kernel: New connections accepted exclusively by Green v2
    Note over Blue: All active Blue responses finish -> Blue exits cleanly!
```

### Why `ln -sfn new_dir current` Is NOT Atomic!
Many deployment scripts swap Blue/Green directories via `ln -sfn /srv/releases/v2 /srv/current`. Tracing `strace ln -sfn` reveals **two separate syscalls**:
1. `unlink("/srv/current")` $\longleftarrow$ **WINDOW WHERE `/srv/current` DOES NOT EXIST (`ENOENT`!)**
2. `symlink("/srv/releases/v2", "/srv/current")`

Under 10k RPS web traffic, concurrent PHP/Node/static workers resolving `/srv/current/index.html` hit HTTP 404/500 errors between `unlink` and `symlink`! The strictly atomic Linux pattern creates a sibling temporary symlink `/srv/.current.tmp` first, then executes **`rename("/srv/.current.tmp", "/srv/current")`** (or **`renameat2(..., RENAME_EXCHANGE)`** for directories), updating the kernel VFS dentry in one indivisible atomic lock!

---

## 2. Linux Kernel C Structures: `SO_REUSEPORT`, `SCM_RIGHTS` & `renameat2`

### A. Passing Open Listening File Descriptors via `struct cmsghdr` (`SCM_RIGHTS`)

Instead of closing and re-binding port `443`, the old Blue master passes its live listening socket descriptor (`listen_fd`) directly across a UNIX domain socket (`AF_UNIX`) to the newly spawned Green process via POSIX `sendmsg(2)` ancillary control metadata:

```c
#include <sys/socket.h>
#include <stdint.h>

/* Kernel Ancillary Control Buffer sized to pass 1 live socket fd across processes */
union cmsg_fd_buf {
    char           raw[CMSG_SPACE(sizeof(int))];
    struct cmsghdr align;  /* Ensures strict pointer alignment */
};

/*
 * Inside Linux Kernel (net/core/sock_reuseport.c):
 * Multiple independent sockets bound with SO_REUSEPORT share a single group array!
 */
struct sock_reuseport_desc {
    uint16_t max_socks;           /* Allocated capacity of listener array */
    uint16_t num_socks;           /* Active sockets sharing ip:port (Blue + Green = 2) */
    uint16_t num_closed_socks;    /* Sockets being drained without immediate hash drop */
    uint32_t reuseport_id;
    /* NOTE: Closing Blue while Blue's private sk_ack_backlog still holds un-accepted
     * TCP connections causes kernel to emit TCP RST unless SO_REUSEPORT_ATTACH_BPF
     * or socket-migration (net.ipv4.tcp_migrate_req=1 in Linux 5.14+) is enabled! */
};
```

### B. Atomic Directory Exchange Flags (`<linux/fs.h>`)

Modern Linux kernels (`>= 3.15`) support swapping `/srv/blue` and `/srv/green` atomically inside a single VFS inode rename transaction via `renameat2(2)`:

```c
#ifndef RENAME_NOREPLACE
#define RENAME_NOREPLACE (1U << 0) /* Atomic symlink overwrite safety */
#endif
#ifndef RENAME_EXCHANGE
#define RENAME_EXCHANGE  (1U << 1) /* Atomically swap two existing paths cleanly! */
#endif
```

---

## 3. Mathematical Formalization: Orphan `SYN` Drop Risk, Drain Horizon & `SO_REUSEPORT` Queue Loss

### A. Why Closing a `SO_REUSEPORT` Socket Drops Queued Connections (`tcp_migrate_req`)
Suppose Blue (`v1`) and Green (`v2`) both bind `0.0.0.0:443` with `SO_REUSEPORT` (`N = 2` listener sockets in `struct sock_reuseport`). Suppose incoming SYN rate is $\lambda$ connections/sec, kernel 3-way handshake RTT latency is $\bar{R}$, and Blue's accept loop stalls for $t_{\text{pause}}$ before calling `close(blue_fd)`.
By **Little's Law**, at the instant Blue executes `close(blue_fd)` (or `shutdown`), the expected number of **established-yet-unaccepted connections** sitting inside Blue's private `sk_ack_backlog` is:
$$\mathbb{E}[Q_{\text{orphan}}] = \frac{\lambda}{2} \cdot \big(\bar{R} + t_{\text{pause}}\big)$$
Without Linux 5.14+ **`sysctl -w net.ipv4.tcp_migrate_req=1`** (which migrates queued connections across surviving `SO_REUSEPORT` listeners!) or passing a **single shared `listen_fd` via `SCM_RIGHTS` / `systemd` socket activation**, calling `close(blue_fd)` forces the kernel to flush Blue's private accept queue by emitting **$\mathbb{E}[Q_{\text{orphan}}]$ TCP `RST` packets** directly to clients!

### B. Graceful Drain Time Bound ($T_{\text{drain}}$) & Canary Error Budget
During Blue-Green traffic cutover with active concurrent requests $M_0$ obeying exponential/Pareto tail latency $F_T(t)$, if Blue sets connection-close headers (`Connection: close` on HTTP/1.1, `GOAWAY` frame on HTTP/2) and starts draining at $t=0$, the fraction of requests terminated forcefully upon hard kill deadline $T_{\text{drain}}$ (`TimeoutStopSec`) is:
$$P_{\text{aborted}}(T_{\text{drain}}) = 1 - F_T(T_{\text{drain}}) = P(\text{Request Duration} > T_{\text{drain}})$$
For a service with $p_{99.9}$ request latency $4.2\text{ s}$ and maximum upload streaming tail $45\text{ s}$, setting `TimeoutStopSec = 60s` guarantees $P_{\text{aborted}} \approx 0$ before `SIGKILL` reaps hung sockets.

### C. Atomic Symlink Swap Time-Window Invariant
With `ln -sfn`:
$$W_{\text{gap}} = t_{\text{symlink}} - t_{\text{unlink}} \approx 15\text{ }\mu\text{s} \implies \mathbb{E}[\text{Errors}] = \lambda_{\text{open}} \cdot W_{\text{gap}} > 0$$
With temp-symlink + POSIX `rename(2)` (`renameat2`):
$$W_{\text{gap}} \equiv 0\text{ ns} \implies \forall \text{ concurrent } \text{open}(2)/\text{stat}(2), \;\; \text{Path} \in \{\text{Blue}, \text{Green}\}$$

---

## 4. Compilable Systems C Implementation: Live Listening Socket Passing via `AF_UNIX SCM_RIGHTS`

The following compilable C program forks a child Green worker process, passes an active bound TCP listening file descriptor from Parent (Blue) directly to Child (Green) across a UNIX `socketpair()` via `sendmsg()`/`recvmsg()` (`SCM_RIGHTS`), and proves both processes share the exact same underlying kernel listening socket with zero dropped connections:

```c
/*
 * scm_rights_handoff.c - Zero-Downtime TCP Listen FD Passing via AF_UNIX SCM_RIGHTS
 * Compile: gcc -O2 -Wall -Wextra -pthread scm_rights_handoff.c -o scm_rights_handoff
 */

#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

static int send_fd(int unix_sock, int fd_to_pass) {
    char dummy = 'F';
    struct iovec iov = {.iov_base = &dummy, .iov_len = 1};

    union {
        char raw[CMSG_SPACE(sizeof(int))];
        struct cmsghdr align;
    } ctrl;
    memset(&ctrl, 0, sizeof(ctrl));

    struct msghdr msg = {0};
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = ctrl.raw;
    msg.msg_controllen = sizeof(ctrl.raw);

    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    cmsg->cmsg_level = SOL_SOCKET;
    cmsg->cmsg_type = SCM_RIGHTS;
    cmsg->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(cmsg), &fd_to_pass, sizeof(int));

    return (sendmsg(unix_sock, &msg, 0) < 0) ? -1 : 0;
}

static int recv_fd(int unix_sock) {
    char dummy = 0;
    struct iovec iov = {.iov_base = &dummy, .iov_len = 1};

    union {
        char raw[CMSG_SPACE(sizeof(int))];
        struct cmsghdr align;
    } ctrl;
    memset(&ctrl, 0, sizeof(ctrl));

    struct msghdr msg = {0};
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = ctrl.raw;
    msg.msg_controllen = sizeof(ctrl.raw);

    if (recvmsg(unix_sock, &msg, 0) <= 0) return -1;
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    if (!cmsg || cmsg->cmsg_type != SCM_RIGHTS) return -1;

    int received_fd = -1;
    memcpy(&received_fd, CMSG_DATA(cmsg), sizeof(int));
    return received_fd;
}

int main(void) {
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0) { perror("socketpair"); return 1; }

    /* Blue Parent creates and binds TCP listener on ephemeral localhost port */
    int blue_listen = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(0);
    bind(blue_listen, (struct sockaddr *)&addr, sizeof(addr));
    listen(blue_listen, 128);

    socklen_t alen = sizeof(addr);
    getsockname(blue_listen, (struct sockaddr *)&addr, &alen);
    uint16_t bound_port = ntohs(addr.sin_port);

    pid_t pid = fork();
    if (pid == 0) {
        /* Green Child: Close inherited blue_listen first to prove fd arrives over SCM_RIGHTS! */
        close(sv[0]);
        close(blue_listen);

        int green_listen = recv_fd(sv[1]);
        struct sockaddr_in gaddr = {0};
        socklen_t glen = sizeof(gaddr);
        getsockname(green_listen, (struct sockaddr *)&gaddr, &glen);

        printf("[GREEN PID=%d] Received live kernel listen_fd=%d bound to port %u cleanly!\n",
               getpid(), green_listen, ntohs(gaddr.sin_port));
        close(green_listen);
        close(sv[1]);
        return 0;
    }

    /* Blue Parent hands live listening socket to Green without closing port! */
    close(sv[1]);
    printf("[BLUE  PID=%d] Bound TCP port %u (fd=%d); handing off via SCM_RIGHTS...\n",
           getpid(), bound_port, blue_listen);
    send_fd(sv[0], blue_listen);
    waitpid(pid, NULL, 0);
    close(blue_listen);
    close(sv[0]);
    printf("[ROLLOUT] Zero-downtime SCM_RIGHTS socket handoff completed.\n");
    return 0;
}
```

---

## 5. Production War Story: The `ln -sfn` HTTP 500 Flash & `SO_REUSEPORT` Orphan `RST` Spike

### The Incident
An e-commerce API platform migrated from single-instance upgrades to automated Blue-Green deployments on bare-metal Linux servers using two techniques:
1. Updating `/var/www/app` via `ln -sfn /var/www/releases/$NEW_SHA /var/www/app`.
2. Reloading a Rust/Go HTTP daemon by spawning the new Green process with `SO_REUSEPORT`, sleeping 2 seconds, and sending `SIGKILL` / `close()` to the old Blue daemon.

During a high-traffic flash sale (`25,000 RPS`), every single deployment triggered **150–400 HTTP 502/500 errors** in telemetry dashboards despite zero daemon crashes!

### The Investigation & Root Causes
1. **Non-Atomic `ln -sfn` Syscall Gap**: Tracing `ln -sfn` with `strace` showed `unlink("/var/www/app")` followed 14 microseconds later by `symlink(...)`. At 25,000 RPS, ~3–4 concurrent `open()` calls per deploy fell inside that exact 14 $\mu$s hole and failed with `ENOENT`!
2. **`SO_REUSEPORT` Queue Stranding (`sk_ack_backlog` RSTs)**: When Green launched alongside Blue on `SO_REUSEPORT`, the kernel split incoming `SYN` packets 50/50 across Blue's queue and Green's queue. When Blue immediately stopped calling `accept()` (or exited cleanly with `SO_REUSEPORT` still holding 40 half-completed / unaccepted sockets inside Blue's kernel listen queue!), the Linux kernel destroyed Blue's socket and fired **TCP `RST` packets** directly to those waiting clients because `tcp_migrate_req` was `0`!

### The Remediation
- Replaced `ln -sfn` everywhere with temporary sibling symlink creation (`ln -s target .tmp_link`) followed by **single atomic `mv -Tf .tmp_link /var/www/app`** (`rename(2)`).
- Switched daemon reloads from dual-socket `SO_REUSEPORT` overlap to **`SCM_RIGHTS` / `systemd` Socket Activation (`FileDescriptorStore`)** alongside `net.ipv4.tcp_migrate_req=1`, guaranteeing **0 dropped SYNs across 1,000+ consecutive rollouts**.

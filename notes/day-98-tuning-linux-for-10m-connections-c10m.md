# Day 98: Tuning Linux for 10M Connections (C10M)

> **Executive Summary**: Scaling a Linux host from C10K (10,000 concurrent sockets) to **C10M (10,000,000 concurrent connections)** cannot be achieved merely by bumping `ulimit -n`. At 10M active TCP flows, naive `O(N)` kernel lookups, default `sk_buff` socket memory ceilings, single-listener accept-queue spinlocks, and wake-all `epoll` thundering herds exhaust physical RAM and CPU L3 cache within seconds. True C10M architecture aligns kernel file-descriptor slab tables, multi-queue `SO_REUSEPORT` sharding, `EPOLLEXCLUSIVE` wakeup routing, and tight TCP memory pressure limits (`tcp_mem` / `rmem_max`) per NUMA node.

---

## 1. Kernel Architecture: `struct files_struct`, `struct fdtable`, and `struct eventpoll`

Every open socket on Linux consumes three distinct kernel-space object chains in `slab`/`slub` caches:
1. **Per-Process Descriptor Table (`struct files_struct` / `struct fdtable`)**: Maps integer file descriptors (`int fd`) to `struct file *` pointers using RCU-protected two-level bitmaps (`open_fds`, `full_fds_bits`, `close_on_exec`).
2. **VFS & Socket Inode Pairs (`struct file`, `struct socket`, `struct inet_sock`, `struct tcp_sock`)**: Each established IPv4/IPv6 TCP socket occupies roughly **2.2 KB to 3.4 KB** of non-pageable `kmalloc` / slab memory even with *zero* buffered application payload.
3. **Epoll Red-Black Tree & Ready List (`struct eventpoll` / `struct epitem`)**: Wait-queue callbacks register `struct epitem` nodes (~128 bytes each) inside a per-epoll RB-tree (`rbr`) so event readiness notification runs in $O(1)$ per ready descriptor (`rdllist`) rather than scanning $10^7$ descriptors.

```c
#include <linux/types.h>
#include <linux/spinlock_types.h>
#include <linux/rbtree.h>
#include <linux/list.h>
#include <linux/wait.h>

/* Per-process open file table layout (simplified from include/linux/fdtable.h) */
struct fdtable {
    unsigned int max_fds;           /* Current capacity allocated (powers of 2) */
    struct file __rcu **fd;         /* Array of pointers to kernel struct file */
    unsigned long *close_on_exec;   /* Bitmask: FD_CLOEXEC flags (1 bit/fd) */
    unsigned long *open_fds;        /* Bitmask: allocated FDs (1 bit/fd) */
    unsigned long *full_fds_bits;   /* Hierarchical bitmap: tracks full 64-fd words */
    struct rcu_head rcu;            /* Deferred free after RCU grace period */
};

struct files_struct {
    atomic_t count;                 /* Reference count across CLONE_FILES threads */
    bool resize_in_progress;
    wait_queue_head_t resize_wait;
    struct fdtable __rcu *fdt;      /* RCU-dereferenced active table */
    struct fdtable fdtab;           /* Embedded fast-path table for NR_OPEN_DEFAULT=64 */
    spinlock_t file_lock ____cacheline_aligned_in_smp;
    unsigned int next_fd;           /* Hint for O(1) lowest-free-fd bit scan */
};

/* Epoll kernel instance (simplified from fs/eventpoll.c) */
struct eventpoll {
    struct mutex mtx;               /* Serializes epoll_ctl modifications */
    wait_queue_head_t wq;           /* Tasks sleeping in epoll_wait() */
    struct list_head rdllist;       /* Ready epitem list returned to userspace */
    rwlock_t lock;                  /* Protects rdllist & ovflist from SoftIRQ */
    struct rb_root_cached rbr;      /* Red-Black tree root storing registered FDs */
    struct epitem *ovflist;         /* Lockless overflow list during copy_to_user */
    struct user_struct *user;       /* Accounted against fs.epoll.max_user_watches */
};
```

### Cache-Line Alignment & `full_fds_bits`
When searching for a free descriptor above `next_fd`, scanning $10^7$ linear bits on every `accept4()` would burn L1 cache. Linux adds `full_fds_bits`, where **1 bit summarizes an entire 64-bit word** of `open_fds`, enabling nested `find_next_zero_bit()` lookups across 64×64 = 4,096 descriptors per CPU word comparison.

---

## 2. Mathematical Model: C10M Memory Budget & Queueing Contention

Before pushing a single packet, a systems engineer must prove mathematically that kernel socket slabs + buffers fit inside physical DRAM alongside user-space heaps.

### 2.1 Total Physical RAM Footprint Derivation
Let $N = 10{,}000{,}000$ concurrent idle/lightly active TCP connections, $S_{\text{meta}}$ be the per-connection kernel metadata (`struct file` + `struct dentry` + `struct inode` + `struct tcp_sock` + `struct epitem`), and $B_{\text{rx}}, B_{\text{tx}}$ be average steady-state kernel receive/send page allocations per connection:

$$M_{\text{kernel}}(N) = N \cdot \left( S_{\text{meta}} + B_{\text{rx}} + B_{\text{tx}} \right) + 3 \cdot \frac{N}{8}$$

Wait — where does $3 \cdot \frac{N}{8}$ come from? From the three `fdtable` bitmaps (`open_fds`, `close_on_exec`, and pointer array alignment overhead plus `8 bytes * N` for `struct file **`):

$$M_{\text{fdt}}(N) = N \cdot 8\text{ B} + \frac{2N}{8}\text{ B} + \frac{N}{512}\text{ B} \approx 8.25\,N\text{ bytes} \approx 82.5\text{ MB}$$

Now plug in realistic 64-bit Linux kernel object sizes (`S_meta` $\approx 2{,}800\text{ B}$):
- **Default Un-tuned (`tcp_rmem` idle 16 KB + `tcp_wmem` 16 KB)**:
  $$M_{\text{untuned}} = 10^7 \times (2{,}800 + 16{,}384 + 16{,}384)\text{ B} \approx 355.7\text{ GB DRAM!}$$
- **C10M Tuned (`tcp_rmem = "4096 8192 65536"`, `tcp_wmem = "4096 8192 65536"`, mostly idle push/WS connections with 0 buffered pages except active 1%)**:
  With $99\%$ idle sockets holding $0$ `sk_buff` pages ($B_{\text{rx}} = B_{\text{tx}} = 0$) and $1\%$ active holding $16\text{ KB}$ total:
  $$M_{\text{tuned}} = 10^7 \times 2{,}800\text{ B} + 10^5 \times 16{,}384\text{ B} + 82.5\text{ MB} \approx 28.0\text{ GB} + 1.64\text{ GB} + 0.08\text{ GB} \approx 29.72\text{ GB DRAM}$$

Thus, reducing initial/minimum buffers from default 87 KB/16 KB down to **4 KB (`PAGE_SIZE`)** and enabling **`tcp_moderate_rcvbuf = 1`** cuts peak steady-state C10M RAM usage by over **$10\times$**, making 10M connections feasible on a 64 GB or 128 GB server!

### 2.2 `SO_REUSEPORT` Accept-Queue Lock Contention Scaling
With a single shared listening socket across $C$ worker threads, all $C$ workers contend on a single `sk->sk_receive_queue.lock` spinlock inside `inet_csk_accept()`. Under Little's Law and lock serialization delay $t_{\text{hold}}$, throughput saturates when $C \cdot \lambda_{\text{conn}} \cdot t_{\text{hold}} \to 1$.

By binding $C$ independent listening sockets to the identical IP:Port tuple using **`SO_REUSEPORT`**, the kernel hashes the incoming 4-tuple `(src_ip, src_port, dst_ip, dst_port)` in $O(1)$ before `accept()`:

$$\text{worker\_idx} = \text{reciprocal\_scale}\left(\text{jhash\_3words}(\text{saddr}, \text{daddr}, (\text{sport} \ll 16) \mid \text{dport}),\; C\right)$$

This eliminates cross-core accept spinlock contention completely, giving linear scalability across $C$ NUMA-pinned event loops and preserving L1/L2 cache affinity between NIC RSS SoftIRQ (`ksoftirqd/N`) and user-space worker thread `N`.

---

## 3. Essential `sysctl` & `ulimit` Hardening Matrix for C10M

| Kernel Parameter | Default (Typical) | C10M Target | Engineering Rationale |
| :--- | :--- | :--- | :--- |
| `fs.nr_open` | `1048576` (1M) | `12000000` (12M) | Hard ceiling above which `setrlimit(RLIMIT_NOFILE)` fails with `EPERM`. |
| `fs.file-max` | RAM-scaled (~1.6M) | `12500000` | System-wide `struct file` slab allocation quota across all UIDs. |
| `fs.epoll.max_user_watches` | ~3M | `12000000` | Permits 10M+ `epitem` entries per service UID without `ENOSPC`. |
| `net.core.somaxconn` | `4096` (or `128` legacy) | `65535` | Prevents silent SYN+ACK / accept queue overflows during burst reconnects. |
| `net.ipv4.tcp_max_syn_backlog` | `1024`–`4096` | `262144` | Expands half-open SYN request hash table (`request_sock`) depth. |
| `net.ipv4.ip_local_port_range` | `32768 60999` | `1024 65535` | Doubles ephemeral ports for outbound proxy hops (combine with multiple VIPs). |
| `net.ipv4.tcp_rmem` | `4096 131072 6291456` | `4096 8192 262144` | Shrinks idle/initial socket receive window DRAM overhead by $16\times$. |
| `net.ipv4.tcp_wmem` | `4096 16384 4194304` | `4096 8192 262144` | Caps write buffer bloat while preserving high-BDP auto-tuning headroom. |
| `net.core.netdev_max_backlog` | `1000` | `250000` | Absorbs NIC RX NAPI ring bursts before SoftIRQ drains packets to IP stack. |

---

## 4. Compilable C Implementation: Multi-Worker `SO_REUSEPORT` + `EPOLLEXCLUSIVE` Engine

The C program below demonstrates proper **non-blocking `EPOLLET` + `EPOLLEXCLUSIVE` registration**, **`SO_REUSEPORT` socket sharding**, and explicit **`RLIMIT_NOFILE`** elevation with clean POSIX compilation:

```c
/* Compile: gcc -O2 -Wall -Wextra -pthread -o c10m_worker c10m_worker.c */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <unistd.h>

#ifndef EPOLLEXCLUSIVE
#define EPOLLEXCLUSIVE (1U << 28)
#endif

static int set_nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0) return -1;
    return fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

static int create_reuseport_listener(uint16_t port) {
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;

    int opt = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &opt, sizeof(opt));
    setsockopt(fd, IPPROTO_TCP, TCP_DEFER_ACCEPT, &opt, sizeof(opt));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(port);

    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0 || listen(fd, 65535) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

typedef struct {
    int worker_id;
    uint16_t port;
} worker_cfg_t;

static void *worker_loop(void *arg) {
    worker_cfg_t *cfg = (worker_cfg_t *)arg;
    int listen_fd = create_reuseport_listener(cfg->port);
    if (listen_fd < 0) {
        perror("create_reuseport_listener");
        return NULL;
    }

    int epfd = epoll_create1(EPOLL_CLOEXEC);
    struct epoll_event ev = {
        .events = EPOLLIN | EPOLLET | EPOLLEXCLUSIVE,
        .data.fd = listen_fd
    };
    if (epoll_ctl(epfd, EPOLL_CTL_ADD, listen_fd, &ev) < 0) {
        perror("epoll_ctl(ADD)");
        close(listen_fd);
        close(epfd);
        return NULL;
    }

    printf("[Worker %d] Bound SO_REUSEPORT listener fd=%d epfd=%d (EPOLLEXCLUSIVE)\n",
           cfg->worker_id, listen_fd, epfd);

    /* Non-blocking drain loop template for EPOLLET readiness */
    struct epoll_event events[1024];
    int nready = epoll_wait(epfd, events, 1024, 50);
    for (int i = 0; i < nready; ++i) {
        if (events[i].data.fd == listen_fd) {
            while (1) {
                int cfd = accept(listen_fd, NULL, NULL);
                if (cfd < 0) {
                    if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                    break;
                }
                set_nonblocking(cfd);
                close(cfd);
            }
        }
    }

    close(listen_fd);
    close(epfd);
    return NULL;
}

int main(void) {
    struct rlimit rl;
    if (getrlimit(RLIMIT_NOFILE, &rl) == 0) {
        printf("Current RLIMIT_NOFILE soft=%llu hard=%llu\n",
               (unsigned long long)rl.rlim_cur, (unsigned long long)rl.rlim_max);
    }

    worker_cfg_t cfgs[2] = {{0, 18080}, {1, 18080}};
    pthread_t tids[2];
    for (int i = 0; i < 2; ++i) pthread_create(&tids[i], NULL, worker_loop, &cfgs[i]);
    for (int i = 0; i < 2; ++i) pthread_join(tids[i], NULL);
    return 0;
}
```

---

## 5. Production War Story: The Thundering Herd & Conntrack Hash Collapse

### The Incident
A global real-time messaging gateway scaled horizontally to handle **4.5M persistent TLS WebSocket connections per bare-metal edge node** (2×AMD EPYC, 128 GB RAM). During a routine regional fiber flap, 600,000 mobile clients reconnected within a 10-second storm. Almost immediately, `ksoftirqd` utilization spiked to **100% across all 64 cores**, packet drops surged past 40%, and existing healthy connections timed out even though aggregate NIC bandwidth was under 15%.

### Root Cause Investigation
1. **Conntrack Table Exhaustion**: Default `nf_conntrack_max` (`262144`) overflowed silently (`dmesg`: `nf_conntrack: table full, dropping packet`), dropping incoming SYNs **before** `epoll` ever saw them. Worse, `nf_conntrack_buckets` defaulted to 65,536, turning hash chain lookups into long linked-list walks under spinlocks.
2. **Legacy Single-Socket Epoll Thundering Herd**: All 64 user-space worker threads shared a single listening FD without `SO_REUSEPORT` or `EPOLLEXCLUSIVE`. Every single incoming SYN+ACK completion woke **all 64 sleeping workers**, causing 63 futile `accept()` calls returning `-EAGAIN` per connection!
3. **Un-bounded `ep_poll` & `tcp_mem` OOM Spill**: `net.ipv4.tcp_mem` high watermark pushed TCP into aggressive memory-pressure pruning (`sk_stream_kill_queues`) while `fs.epoll.max_user_watches` choked on newly spawned worker pools.

### The Remediation
- Bypassed stateful connection tracking completely on stateless L4/L7 edge ports using raw `iptables -t raw -A PREROUTING -p tcp --dport 443 -j NOTRACK` (`CT --notrack` in `nftables`), eliminating `nf_conntrack` slab locks entirely.
- Refactored ingress to **1 listening socket per core with `SO_REUSEPORT` + `EPOLLEXCLUSIVE`** pinned 1:1 to NIC RSS hardware queues (`ethtool -X`), cutting `accept()` syscall CPU waste by **94%**.
- Tuned `tcp_rmem`/`tcp_wmem` floors to `4096`, raised `fs.nr_open` and `fs.epoll.max_user_watches` to `12000000`, and verified zero drops under synthetic 1M-SYN/sec replay bursts.

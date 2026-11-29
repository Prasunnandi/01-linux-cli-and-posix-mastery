# Day 62: Linux Namespaces: Network & IPC (ip netns)

Network (`CLONE_NEWNET`) and Inter-Process Communication (`CLONE_NEWIPC`) namespaces form the boundary security layer for Linux multi-tenancy. Network namespaces virtualize entire network protocol stacks—including network interfaces, routing tables, firewall rules (`iptables`/`nftables`), socket listeners, and neighbor tables. IPC namespaces isolate System V IPC objects and POSIX message queues. This masterclass deconstructs the architecture, kernel C structures, mathematical queuing dynamics, and operational mechanics of network and IPC isolation.

---

## 1. Architecture of Network & IPC Isolation

When a process is assigned to a private network namespace, it no longer sees the host's `eth0` or loopback `lo` interfaces. Instead, it enters an empty network universe possessing only a down-state `lo` interface. To connect the isolated namespace to the external world or other containers, the kernel utilizes Virtual Ethernet (`veth`) pairs: bidirectional software tunnels acting like virtual patch cables.

### Structural Isolation Scope
1. **Network Namespace Scope**:
   - Private network interfaces (`eth0`, `veth*`, `tun*`, `tap*`).
   - Independent IPv4 and IPv6 routing tables (`fib4`, `fib6`).
   - Distinct socket lookup tables (ports 80 and 443 can be bound simultaneously by different processes in different network namespaces on the same physical host).
   - Dedicated netfilter chains (`iptables`, `nftables`, conntrack tables).
   - `/proc/net` filesystem views.
2. **IPC Namespace Scope**:
   - System V message queues (`msgget`, `msgsnd`, `msgrcv`).
   - System V shared memory segments (`shmget`, `shmat`).
   - System V semaphore sets (`semget`, `semop`).
   - POSIX message queues (`mq_open`, `mq_send`, `mq_receive`).

---

## 2. Kernel C Data Structures: `struct net` & `struct ipc_namespace`

In the Linux kernel, the network namespace is encapsulated in `struct net` (`include/net/net_namespace.h`):

```c
struct net {
    refcount_t          passive_count;   /* Structural reference counter */
    refcount_t          count;           /* Active task reference counter */
    spinlock_t          rules_mod_lock;  /* Routing rule lock */
    struct list_head    list;            /* Global list of active net namespaces */
    struct net_device   *loopback_dev;   /* Pointer to private lo device */
    struct list_head    dev_base_head;   /* Linked list of devices in this ns */
    struct netns_ipv4   ipv4;            /* IPv4 routing tables, sysctls */
    struct netns_ipv6   ipv6;            /* IPv6 routing tables, sysctls */
#if defined(CONFIG_NF_TABLES)
    struct netns_nftables nft;           /* Private nftables chains */
#endif
    struct user_namespace *user_ns;      /* Owning user namespace */
    struct idr          net_generic_idr; /* Subsystem module context index */
} __attribute__((aligned(sizeof(void *))));
```

### The IPC Namespace Descriptor: `struct ipc_namespace`
Defined in `include/linux/ipc_namespace.h`:

```c
struct ipc_namespace {
    refcount_t          count;           /* Reference counter */
    struct ipc_ids      ids[3];          /* 0=SEM, 1=MSG, 2=SHM identifiers */
    int                 sem_ctls[4];     /* Semaphore limits */
    unsigned int        msg_ctlmax;      /* Max message size in bytes */
    unsigned int        msg_ctlmnb;      /* Max queue size in bytes */
    size_t              shm_ctlmax;      /* Max shared memory segment size */
    size_t              shm_ctlall;      /* Total shared memory system limit */
    struct user_namespace *user_ns;      /* Owning user namespace */
} __attribute__((aligned(sizeof(void *))));
```

### Field Breakdown & Architectural Significance
- `loopback_dev` (pointer, 8 bytes): Every network namespace initializes its own loopback device. Inter-process socket communication over `127.0.0.1` inside a container never crosses to the host loopback device.
- `ids[3]` in `ipc_namespace`: Radix trees mapping integer IPC IDs to memory descriptors. Because keys and identifiers are localized, Container A cannot attach to or inspect Shared Memory Segment `0x1234` created by Container B.

---

## 3. Mathematical Packet Queuing & Virtual Interface Latency

When packets cross a Virtual Ethernet pair (`veth0` $\leftrightarrow$ `veth1`), they bypass physical hardware serialization and NIC rings. However, they incur software interrupt overhead through the kernel networking core (`netif_rx`).

Let $T_{	ext{wire}}$ be the transit latency of a packet across a physical link, and let $T_{	ext{veth}}$ be the latency through the Linux networking stack across a namespace boundary:

$$T_{	ext{veth}} = T_{	ext{alloc}} + T_{	ext{copy}} + T_{	ext{lookup}} + T_{	ext{qdisc}}$$

Where:
- $T_{	ext{alloc}}$: Skbuff allocation and initialization overhead.
- $T_{	ext{copy}}$: Direct memory bandwidth cost for zero-copy socket buffer handoff.
- $T_{	ext{lookup}}$: Forwarding Information Base (FIB) routing and conntrack hash evaluation:
  $$T_{	ext{lookup}} = \mathcal{O}(1) \quad (	ext{FIB trie and conntrack bucket lookup})$$
- $T_{	ext{qdisc}}$: Queuing discipline processing time (e.g., `fq_codel` or `prio`).

### Packet Forwarding Throughput Limit
Under a single CPU core operating at frequency $f_{	ext{cpu}}$ cycles per second, where each packet consumes an average of $C_{	ext{pkt}}$ kernel cycles:

$$	ext{Throughput}_{\max} = rac{f_{	ext{cpu}}}{C_{	ext{pkt}}} \quad 	ext{(Packets Per Second / PPS)}$$

For a typical $3.0	ext{ GHz}$ core where $C_{	ext{pkt}} pprox 1,200	ext{ cycles}$:
$$	ext{Throughput}_{\max} pprox rac{3.0 	imes 10^9}{1,200} = 2.50 	imes 10^6	ext{ PPS } (2.5	ext{ Mpps})$$

---

## 4. Operational Network Isolation with `ip netns`

The Linux `ip` utility interacts with `/var/run/netns` bind mounts to manage network namespaces.

### Step-by-Step Network Plumbing
1. **Create Isolated Namespaces**:
   ```bash
   ip netns add net-red
   ip netns add net-blue
   ```
2. **Fabricate a Virtual Cable (`veth` pair)**:
   ```bash
   ip link add veth-red type veth peer name veth-blue
   ```
3. **Migrate Cable Ends into Namespaces**:
   ```bash
   ip link set veth-red netns net-red
   ip link set veth-blue netns net-blue
   ```
4. **Configure IP Addresses & Bring Up Interfaces**:
   ```bash
   ip netns exec net-red ip addr add 10.0.0.1/24 dev veth-red
   ip netns exec net-red ip link set veth-red up
   ip netns exec net-red ip link set lo up

   ip netns exec net-blue ip addr add 10.0.0.2/24 dev veth-blue
   ip netns exec net-blue ip link set veth-blue up
   ip netns exec net-blue ip link set lo up
   ```
5. **Verify Connectivity**:
   ```bash
   ip netns exec net-red ping -c 2 10.0.0.2
   ```

---

## 5. Compilable C Implementation: Automated Network Namespace & Veth Setup

Compile with: `gcc -O2 -Wall -Wextra netns_setup.c -o netns_setup`

```c
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/socket.h>
#include <linux/if.h>
#include <linux/if_link.h>
#include <linux/rtnetlink.h>
#include <string.h>

/* Demonstrates programmatic creation of an isolated network namespace */
int main(void) {
    printf("[Setup] Initializing isolated Network and IPC namespaces...
");

    /* Unshare Network and IPC namespaces */
    if (unshare(CLONE_NEWNET | CLONE_NEWIPC) != 0) {
        perror("unshare(CLONE_NEWNET | CLONE_NEWIPC)");
        return EXIT_FAILURE;
    }

    printf("[Success] Process %d is now in a private Network & IPC realm.
", getpid());

    /* Open a socket inside the new network namespace */
    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    if (sock < 0) {
        perror("socket");
        return EXIT_FAILURE;
    }

    struct ifreq ifr;
    memset(&ifr, 0, sizeof(ifr));
    strncpy(ifr.ifr_name, "lo", IFNAMSIZ - 1);

    /* Check loopback interface status: initially DOWN in a new namespace */
    if (ioctl(sock, SIOCGIFFLAGS, &ifr) == 0) {
        int is_up = (ifr.ifr_flags & IFF_UP) != 0;
        printf("[Netns] Private 'lo' interface status: %s
", is_up ? "UP" : "DOWN (Unconfigured)");
    }

    close(sock);
    printf("[Setup] Network isolation verified. Exiting.
");
    return EXIT_SUCCESS;
}
```

---

## 6. Production Post-Mortem: IPC Shared Memory Information Leak

In 2019, a high-frequency trading firm experienced cross-tenant data leakage between two microservices deployed on the same physical host.

### Incident Dynamics
- Microservice A (Market Data Feed) utilized System V Shared Memory (`shmget(0x4D4B54, ...)`) to distribute order-book snapshots at sub-microsecond latency.
- Microservice B (Third-Party Analytics Engine) was deployed in a container that had `CLONE_NEWPID` and `CLONE_NEWNET` enabled, but **omitted `CLONE_NEWIPC`**.
- Because both processes shared the host IPC namespace, the analytics container discovered and attached to the Market Data shared memory segment (`0x4D4B54`), gaining unrestricted read access to proprietary market position data.

### Root Cause & Hardening
The container orchestrator manifest had set `ipc: host` instead of `ipc: private`. Modern container runtimes now enforce `CLONE_NEWIPC` by default. Production hardening checklists verify that `/proc/[pid]/ns/ipc` points to an isolated inode distinct from host PID 1:

```bash
readlink /proc/1/ns/ipc
readlink /proc/$CONTAINER_PID/ns/ipc
# Must yield different inode IDs!
```

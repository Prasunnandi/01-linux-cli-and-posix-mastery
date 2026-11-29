# Day 66: Control Groups v2: Block I/O Weight & Limits

Disk I/O is notoriously prone to "noisy neighbor" interference. While CPU is scheduled in nanoseconds and RAM is addressed at bus speeds, non-volatile storage relies on physical queues, flash translation layers (FTLs), and NVMe command rings. A single process executing unbuffered writes or bulk streaming reads can saturate drive controller bandwidth and exhaust I/O request queues, starving critical latency-sensitive databases. Control Groups v2 introduces a unified I/O controller (`io`) designed from the ground up for modern asynchronous block devices and Multi-Queue Block Layer (`blk-mq`) subsystems. This masterclass deconstructs the `io.weight`, `io.max`, and `io.latency` interfaces, kernel block I/O data structures, token bucket rate-limiting algorithms, and enterprise storage isolation.

---

## 1. Architectural Foundation of the cgroups v2 I/O Controller

In legacy cgroups v1, the `blkio` controller had a fatal architectural limitation: **it could only throttle synchronous direct I/O**. Buffered writes (which make up over $90\%$ of standard filesystem operations) were handed off to the kernel page cache (`write()`). When the kernel dirty page writeback subsystem (`flusher` threads) flushed those pages to disk asynchronously, the original task context was lost, causing all buffered I/O to be charged to the root cgroup!

Cgroups v2 fixes this completely through **Cross-Controller Writeback Tracking**:
- The memory controller and the I/O controller are tightly unified.
- Dirty memory pages in the page cache maintain an explicit pointer to the `mem_cgroup` that generated them.
- When writeback flush threads issue block I/O requests (`struct bio`), the I/O controller charges the I/O operations directly to the originating cgroup, regardless of which kernel thread executes the write.

---

## 2. Kernel C Data Structures: `struct io_group` & `struct blkg_policy_data`

Block I/O limits are tracked per block device within each cgroup. The kernel links cgroups to block devices via Block Cgroup Policy data structures (`block/blk-cgroup.h` and `block/blk-throttle.h`):

```c
struct throtl_grp {
    struct blkg_policy_data pd;        /* Generic block cgroup policy binding */
    struct throtl_service_queue service_queue; /* Token bucket queuing tree */
    uint64_t            bps[2];        /* Bytes per second limit [0=READ, 1=WRITE] */
    unsigned int        iops[2];       /* IOPS limit [0=READ, 1=WRITE] */
    uint64_t            bytes_disp[2]; /* Bytes dispatched in current slice */
    unsigned int        io_disp[2];    /* I/O operations dispatched in current slice */
    unsigned long       slice_start[2];/* Timestamp of current quantum window */
    unsigned long       slice_end[2];  /* Timestamp when quantum window expires */
    struct bio_list     queued[2];     /* Bios queued waiting for token replenishment */
    struct timer_list   dispatch_timer;/* High-resolution timer for token refill */
} __attribute__((aligned(sizeof(void *))));
```

### The Block Request Descriptor: `struct bio`
Every filesystem read or write eventually decomposes into a `struct bio` (`include/linux/blk_types.h`):

```c
struct bio {
    struct bio          *bi_next;      /* Request queue linked list */
    struct block_device *bi_bdev;      /* Target physical disk partition */
    blk_opf_t           bi_opf;        /* Operation flags (REQ_OP_READ, REQ_OP_WRITE) */
    unsigned short      bi_flags;      /* BIO state flags */
    unsigned short      bi_ioprio;     /* I/O priority level */
    struct blkcg_gq     *bi_blkg;      /* Association with originating cgroup */
    struct bvec_iter    bi_iter;       /* Current sector and byte offset */
    atomic_t            __bi_remaining;/* Outstanding sub-request counter */
} __attribute__((aligned(sizeof(void *))));
```

### Alignment Analysis
- `bps[2]` (16 bytes): Holds 64-bit byte bandwidth ceilings for read and write channels.
- `bi_blkg` (pointer, 8 bytes): Direct association between individual I/O requests and the originating cgroup, ensuring full writeback attribution across page cache flushes.

---

## 3. Mathematical Token Bucket Algorithm for Block Bandwidth

The `io.max` controller enforces rate limits using a dual **Token Bucket** algorithm operating on both byte bandwidth (BPS) and operation frequency (IOPS).

### Continuous Token Bucket Formulation
Let $R$ be the configured maximum rate in bytes per second (`bps`).
Let $B_{\max}$ be the maximum allowable burst capacity.
Let $T(t)$ represent the available token balance at time $t$.

Between any two discrete I/O request events arriving at $t_{k-1}$ and $t_k$ with interval $\Delta t = t_k - t_{k-1}$, tokens accumulate linearly:

$$T(t_k) = \min\left( B_{\max}, \; T(t_{k-1}) + R \cdot \Delta t 
ight)$$

When an I/O request $k$ of size $S_k$ bytes arrives:
1. **Admit Condition**: If $T(t_k) \ge S_k$, the request is dispatched immediately to the block device driver queue, and tokens are deducted:
   $$T(t_k) \leftarrow T(t_k) - S_k$$
2. **Throttle Condition**: If $T(t_k) < S_k$, the deficit $\Delta D = S_k - T(t_k)$ determines the mandatory delay $	au_{	ext{wait}}$:
   $$	au_{	ext{wait}} = rac{\Delta D}{R}$$
   The `struct bio` is inserted into `queued[op]`, and the kernel arms `dispatch_timer` to wake the request at $t_k + 	au_{	ext{wait}}$.

### Proportional Weight Distribution (`io.weight`)
When storage is not throttled by hard maximums, available device bandwidth is partitioned proportionally among active leaf cgroups. If $N$ cgroups compete for disk I/O, the share of total bandwidth $W_i$ granted to cgroup $i$ with configured weight $w_i \in [1, 10000]$ is:

$$W_i = rac{w_i}{\sum_{j=1}^{N} w_j}$$

---

## 4. Cgroups v2 I/O Interface Files

The `io` controller uses device major and minor numbers (`MAJ:MIN`) to target specific block devices (e.g., `8:0` for `/dev/sda` or `259:0` for `/dev/nvme0n1`):

| File | Read/Write | Syntax & Purpose |
| :--- | :---: | :--- |
| `io.max` | R/W | `MAJ:MIN rbps=N wbps=N riops=N wiops=N` (Hard ceiling limits) |
| `io.weight` | R/W | `default WEIGHT` or `MAJ:MIN WEIGHT` (Range $[1, 10000]$, default 100) |
| `io.latency` | R/W | `MAJ:MIN target=USEC` (Protects latency targets by throttling other groups) |
| `io.stat` | Read-only | `rbytes`, `wbytes`, `rios`, `wios`, `dbytes`, `dios` accumulated metrics |
| `io.pressure` | Read-only | PSI stall percentages for I/O (`some` and `full`) |

---

## 5. Compilable C Implementation: Automated Cgroup v2 I/O Throttle Engine

The following C program identifies the major and minor numbers of the root filesystem device and applies an automated $10	ext{ MB/s}$ read/write throttle using cgroups v2.

Compile with: `gcc -O2 -Wall -Wextra cgroup_io_throttle.c -o cgroup_io_throttle`

```c
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>

static void apply_io_limit(const char *cgroup_dir, const char *dev_path, unsigned long max_bps) {
    struct stat st;
    if (stat(dev_path, &st) != 0) {
        perror("stat device");
        return;
    }

    int major_num = major(st.st_rdev);
    int minor_num = minor(st.st_rdev);
    printf("[I/O Setup] Target device %s -> Major:Minor = %d:%d
", dev_path, major_num, minor_num);

    char io_max_path[256];
    snprintf(io_max_path, sizeof(io_max_path), "%s/io.max", cgroup_dir);

    char limit_rule[128];
    snprintf(limit_rule, sizeof(limit_rule), "%d:%d rbps=%lu wbps=%lu
",
             major_num, minor_num, max_bps, max_bps);

    int fd = open(io_max_path, O_WRONLY);
    if (fd < 0) {
        perror("open io.max (requires root and cgroup2 io controller)");
        return;
    }

    if (write(fd, limit_rule, strlen(limit_rule)) != (ssize_t)strlen(limit_rule)) {
        perror("write io.max rule");
    } else {
        printf("[Success] Configured %lu B/s limit on %d:%d via %s
", max_bps, major_num, minor_num, io_max_path);
    }
    close(fd);
}

int main(void) {
    const char *cg_node = "/sys/fs/cgroup/sandbox_io_demo";
    const char *target_device = "/dev/sda"; /* Adjust to local block device e.g. /dev/nvme0n1 */

    printf("[Cgroup v2] Initializing I/O throttling demo...
");
    if (mkdir(cg_node, 0755) != 0) {
        printf("[Notice] Run as root to create cgroup node %s
", cg_node);
    }

    /* Apply a 10MB/s (10485760 bytes/sec) bandwidth ceiling */
    apply_io_limit(cg_node, target_device, 10485760UL);
    return EXIT_SUCCESS;
}
```

---

## 6. Production Post-Mortem: The Cloud Database Nightly Backup Outage

In 2020, an e-commerce platform experienced severe database timeouts every night at 02:00 AM. Production MySQL queries that normally executed in $2	ext{ms}$ suddenly took $4,500	ext{ms}$, triggering automated health check failures and cascading restarts.

### The Forensic Discovery
- An automated database backup job executed `tar -czf /backup/db.tar.gz /var/lib/mysql`.
- The backup script was deployed in an unconstrained container on the same NVMe storage pool as the database.
- `tar` streamed data from disk at $1.8	ext{ GB/s}$, exhausting NVMe hardware submission queues and filling the controller's write-cache buffers.
- When MySQL attempted to commit transactions by flushing its write-ahead log (`WAL / ib_logfile0`) via `fsync()`, the disk controller blocked the database thread for over $4$ seconds.

### The Engineering Solution
The infrastructure team applied a two-pronged cgroups v2 I/O policy:
1. The backup cgroup was assigned an explicit read ceiling in `io.max`:
   ```bash
   echo "259:0 rbps=104857600" > /sys/fs/cgroup/backup/io.max  # 100 MB/s limit
   ```
2. The MySQL cgroup was protected using `io.latency`:
   ```bash
   echo "259:0 target=5000" > /sys/fs/cgroup/mysql/io.latency  # 5ms target
   ```
The kernel's block throttling subsystem automatically choked the backup process whenever MySQL I/O latency rose above $5	ext{ms}$, completely eliminating the nightly query degradation.
---

## 7. Block I/O Schedulers: BFQ vs Kyber vs mq-deadline

The underlying Multi-Queue Block Layer (`blk-mq`) operates in conjunction with an I/O elevator scheduler selected via `/sys/block/<dev>/queue/scheduler`:

1. **`none` (Direct Pass-Through)**:
   Dispatches requests directly into NVMe hardware submission rings. Ideal for ultra-low latency drives where software queueing adds unnecessary CPU overhead.
2. **`mq-deadline`**:
   Imposes hard deadlines on read and write requests ($500	ext{ms}$ write, $100	ext{ms}$ read) to prevent starvation. Provides basic fairness without proportional weight support.
3. **`bfq` (Budget Fair Queueing)**:
   The only scheduler fully supporting hierarchical `io.weight` proportional bandwidth distribution down the cgroup tree.

### BFQ Mathematical Budget Allocation
BFQ assigns each cgroup an active sector budget $B_i$ proportional to its configured weight $w_i$:

$$B_i = B_{	ext{base}} 	imes rac{w_i}{w_{	ext{default}}}$$

Where $B_{	ext{base}}$ is dynamically tuned based on disk throughput. During each scheduling round, cgroup $i$ is granted the physical disk until either:
1. It consumes its full sector budget $B_i$.
2. Its maximum time slice $	au_{\max}$ (default $100	ext{ms}$) expires:
   $$	au_{	ext{slice}} = \min\left( 	au_{\max}, \; rac{B_i}{	ext{Throughput}(t)} ight)$$

This mathematical fairness guarantees that batch processing jobs cannot starve interactive desktop or database applications, even during peak load.

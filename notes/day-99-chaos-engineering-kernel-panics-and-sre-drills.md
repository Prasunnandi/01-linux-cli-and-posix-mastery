# Day 99: Chaos Engineering: Kernel Panics & SRE Drills

> **Executive Summary**: High-availability clusters fail catastrophically not when every component works, but when engineers experience kernel panics, split-brain network partitions, I/O stalls, and OOM storms **for the first time in production during a 3 AM outage**. Chaos Engineering treats failure recovery as deterministic software engineering: define a measurable Steady-State Hypothesis, bound blast radius below an explicit Error Budget circuit breaker, inject low-level Linux faults (`SysRq`, `kdump`, `tc netem`, `cgroup` OOM, NMI watchdogs), and verify unattended recovery within target RTO/RPO.

---

## 1. Kernel Architecture: `panic()`, `sysrq_key_op`, and `kexec`/`kdump`

When an unrecoverable fault strikes kernel space (BUG_ON assertion, unhandled page fault in interrupt context, soft-lockup watchdog timeout), the Linux kernel executes `panic()` (`kernel/panic.c`):
1. Disables local CPU interrupts and acquires `panic_lock` so only **one CPU wins the panic race** (secondary CPUs are halted via NMI `smp_send_stop()`).
2. Invokes registered `atomic_notifier_call_chain(&panic_notifier_list, ...)` handlers (for hypervisor alerts, hardware IPMI watchdog petting/reset, or IPMI SEL logging).
3. Executes **`__crash_kexec(NULL)`** if a crash-kernel image was pre-loaded into reserved low memory (`crashkernel=256M`), jumping directly into a secondary clean capture kernel **without resetting BIOS/UEFI firmware**, preserving the failed kernel's `/proc/vmcore` RAM intact for post-mortem analysis.

```c
#include <linux/types.h>
#include <linux/notifier.h>

/* Simplified kernel/panic.c & include/linux/sysrq.h structures */
struct sysrq_key_op {
    void (*handler)(u8 key);        /* Invoked immediately in hard IRQ context! */
    const char *help_msg;           /* Printed to console on SysRq-h */
    const char *action_msg;         /* Console diagnostic banner */
    int enable_mask;                /* Controlled by /proc/sys/kernel/sysrq bitmask */
};

/* Kernel soft/hard lockup detector configuration (kernel/watchdog.c) */
struct watchdog_control_state {
    unsigned int watchdog_thresh;   /* Default 10s; hardlockup = thresh, softlockup = 2*thresh */
    int softlockup_panic;           /* sysctl kernel.softlockup_panic: 1 forces crash/kdump */
    int hardlockup_panic;           /* sysctl kernel.nmi_watchdog & hardlockup_panic */
    int panic_on_oops;              /* sysctl kernel.panic_on_oops: prevents corrupted continuation */
    int panic_timeout;              /* sysctl kernel.panic: seconds before auto-reboot (e.g. 5) */
};

/* Reserved crash memory window passed on kernel cmdline: crashkernel=512M */
struct crash_resv_window {
    unsigned long long start_phys;  /* Isolated physical base address (e.g. 0x01000000) */
    unsigned long long end_phys;    /* Never touched by primary kernel page allocator! */
    int vmcore_elf_ready;           /* Flag indicating kexec_load() populated ELF core headers */
};
```

### Why `kernel.panic_on_oops = 1` Is Mandatory in Production
Continuing execution after a kernel `Oops` leaves spinlocks held, `slab` freelists corrupted, and filesystem metadata half-flushed. Setting `kernel.panic_on_oops = 1` + `kernel.panic = 5` converts a poisoned "zombie node" holding distributed locks into a clean deterministic crash, crash-dump (`vmcore`), and fence/reboot within seconds.

---

## 2. Mathematical Model: Error Budgets, Burn Rate & Blast-Radius Abort Gates

Chaos experiments must never turn controlled fire drills into customer-visible Sev-1 outages. Every automated fault injection runner enforces continuous **Multi-Window Burn Rate** guardrails.

### 2.1 Service Level Objective (SLO) & Error Budget Formula
Given target availability $\text{SLO} \in (0, 1)$ (for example, $99.95\% = 0.9995$) over compliance window $W$ (e.g., $30\text{ days} = 43{,}200\text{ minutes}$):

$$\text{Error Budget Minutes} = W \cdot (1 - \text{SLO})$$

For $\text{SLO} = 99.95\%$ over 30 days:
$$43{,}200 \times 0.0005 = 21.6\text{ minutes of allowed downtime per month}$$

### 2.2 Chaos Burn Rate ($B$) & Immediate Abort Condition
If a fault injection experiment causes observed SLI error ratio $e_{\text{obs}} = 1 - \text{SLI}_{\text{window}}$ across blast-radius fraction $r \in (0, 1]$ of the fleet, the instantaneous **Error Budget Burn Rate** is:

$$B = \frac{r \cdot e_{\text{obs}}}{1 - \text{SLO}}, \qquad T_{\text{exhaust}} = \frac{W}{B}$$

- At **$B = 1$**, the monthly error budget burns steadily across exactly 30 days.
- At **$B = 14.4$**, $2\%$ of the entire monthly budget is consumed in just **1 hour** ($T_{\text{exhaust}} = 50\text{ hours}$).
- **Mandatory Chaos Abort Invariant**: A drill immediately pulls its kill-switch (`tc qdisc del`, restore iptables, or resume paused unit) whenever either:
  1. $B_{\text{short}}(5\text{m}) > 14.4$ **AND** $B_{\text{long}}(1\text{h}) > 14.4$, or
  2. Active healthy quorum drops to $\lfloor N/2 \rfloor + 1$ (zero redundancy margin remaining).

---

## 3. Linux SRE Chaos Fault Injection Primitives

| Fault Category | Exact Kernel / CLI Injection Mechanism | Target Validation Invariant | Cleanup / Rollback |
| :--- | :--- | :--- | :--- |
| **Network Packet Loss / Jitter** | `tc qdisc add dev eth0 root netem delay 150ms 30ms loss 5%` | Client retries w/ jittered exponential backoff; zero connection leaks. | `tc qdisc del dev eth0 root` |
| **Hard Partition / Blackhole** | `nft add rule inet filter input ip saddr <peer> drop` | Raft/etcd leader re-elects within $T_{\text{election}} < 2\text{ s}$; old leader steps down. | `nft flush table inet filter` |
| **Memory Exhaustion (OOM)** | `systemd-run --scope -p MemoryMax=512M stress-ng --vm 2` | `oomd` / kernel OOM killer reaps sacrificial worker (`oom_score_adj=+500`), protecting `sshd`/`kubelet` (`-1000`). | Stop transient unit cleanly |
| **Disk / Block I/O Freeze** | `dmsetup suspend /dev/mapper/data_vg-lv0` (or `blkdiscard`/`fio` stall) | Health-checks fail readiness before TCP connect queues pile up to deadlock. | `dmsetup resume /dev/mapper/data_vg-lv0` |
| **Simulated Kernel Panic** | `echo 1 > /proc/sys/kernel/sysrq && echo c > /proc/sysrq-trigger` | `kdump` saves `/var/crash/*/vmcore` within `< 45s` and IPMI/watchdog reboots node into cluster. | Automated `kexec` reboot |

---

## 4. Compilable C Implementation: SysRq Guard, Lockup Heartbeat & `crashkernel` Validator

The C program below models a kernel health-drill watchdog supervisor that validates `/proc/sys/kernel/panic` & `crashkernel` sizing before arming a lockup circuit breaker:

```c
/* Compile: gcc -O2 -Wall -Wextra -pthread -o chaos_watchdog chaos_watchdog.c */
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    int panic_timeout_sec;
    int panic_on_oops;
    int sysrq_mask;
    unsigned long crashkernel_mb;
    double slo_target;
} chaos_safety_policy_t;

static atomic_int g_heartbeat_missed = 0;
static atomic_int g_drill_aborted = 0;

static int validate_crashkernel_safety(const chaos_safety_policy_t *p, unsigned long total_ram_mb) {
    /* Linux rule of thumb: >= 256MB for <=16GB RAM, >= 512MB for large enterprise hosts */
    unsigned long required_mb = (total_ram_mb >= 65536) ? 512 : 256;
    if (p->crashkernel_mb < required_mb) {
        fprintf(stderr, "[BLOCKED] crashkernel=%luMB insufficient for %luMB RAM (need >=%luMB)\n",
                p->crashkernel_mb, total_ram_mb, required_mb);
        return -1;
    }
    if (p->panic_timeout_sec <= 0 || p->panic_on_oops != 1) {
        fprintf(stderr, "[BLOCKED] kernel.panic (%d) and panic_on_oops (%d) unsafe for unattended drill\n",
                p->panic_timeout_sec, p->panic_on_oops);
        return -1;
    }
    return 0;
}

static void *watchdog_monitor(void *arg) {
    int max_miss = *(int *)arg;
    for (int tick = 0; tick < 5; ++tick) {
        usleep(20000); /* 20 ms drill probe interval */
        int misses = atomic_fetch_add(&g_heartbeat_missed, 1) + 1;
        if (misses >= max_miss) {
            printf("[WATCHDOG TRIP] Missed %d heartbeats -> Aborting Chaos Injection & Fencing!\n", misses);
            atomic_store(&g_drill_aborted, 1);
            break;
        }
    }
    return NULL;
}

int main(void) {
    chaos_safety_policy_t policy = {
        .panic_timeout_sec = 5,
        .panic_on_oops = 1,
        .sysrq_mask = 176,
        .crashkernel_mb = 512,
        .slo_target = 0.9995
    };

    if (validate_crashkernel_safety(&policy, 131072) != 0) {
        return EXIT_FAILURE;
    }
    printf("[SAFE] Pre-flight kdump & sysctl guardrails validated (crashkernel=%luMB).\n",
           policy.crashkernel_mb);

    int max_misses = 3;
    pthread_t wd;
    pthread_create(&wd, NULL, watchdog_monitor, &max_misses);
    pthread_join(wd, NULL);

    printf("[RESULT] Watchdog drill completed (aborted=%d).\n", atomic_load(&g_drill_aborted));
    return 0;
}
```

---

## 5. Production War Story: The Asymmetric Partition & Silent `kdump` OOM Hang

### The Incident
During a scheduled GameDay chaos drill on a 9-node Ceph/Kubernetes bare-metal storage cluster, SREs triggered a simulated kernel crash on Node 4 (`echo c > /proc/sysrq-trigger`) expecting `kdump` to collect a crash dump in 20 seconds and reboot cleanly in under 60 seconds. Instead, Node 4 remained permanently offline on IPMI serial console, frozen inside an **`Out of memory: Kill process (makedumpfile)`** loop inside the initramfs capture kernel, while another storage node simultaneously entered recovery scrub!

### Root Cause Investigation
1. **Undersized `crashkernel=128M`**: When the cluster was upgraded from 32 GB to 256 GB DRAM per host, nobody increased the GRUB `crashkernel=` reservation. The capture kernel needed `~160 MB` just to initialize dual 25 GbE Mellanox NIC drivers (`mlx5_core`), DMA bounce buffers, and the `makedumpfile` bitmap structures for 256 GB of physical pages.
2. **Missing Rollback Watchdog**: Hardware IPMI watchdog timer was disabled (`nowayout=0`), so a hung initramfs in `kdump` could never auto-power-cycle the machine back into service.

### The Remediation
- Standardized GRUB `crashkernel=512M` across all nodes $\ge 64\text{ GB}$ RAM and disabled unnecessary storage/NIC drivers inside `/etc/kdump.conf` (`dracut_args --omit-drivers "mlx5_ib nvme_tcp"` when dumping locally to root NVMe).
- Enabled **hardware IPMI `ipmi_watchdog` (`timeout=60 action=reset`)** and instituted **quorum-aware Chaos Abort gates** that block fault injection unless all peer storage PGs are `active+clean`.

---

## 6. Post-Mortem Forensic Inspection & Blameless SRE GameDay Runbook

When a Chaos GameDay completes or triggers an emergency rollback, engineers analyze three kernel forensic trails to harden system resilience before scheduling the next drill:

1. **ELF Crash Dump Extraction (`crash` utility on `/var/crash/.../vmcore`)**:
   - Inspect kernel ring buffer state right up to the microsecond of lockup using `log` inside `crash /usr/lib/debug/boot/vmlinux-$(uname -r) vmcore`.
   - Reconstruct held spinlocks and blocked kernel stacks across every CPU core using `bt -a` (`backtrace all CPUs`) and `kmem -i` to spot slab/page exhaustion before `panic()`.
   - Verify whether secondary NIC/NVMe firmware hung inside an uninterruptible `TASK_UNINTERRUPTIBLE` (`D`-state) wait queue.

2. **SysRq Bitmask Hygiene (`/proc/sys/kernel/sysrq`)**:
   - Never leave `sysrq=1` wide open on untrusted console servers unless serial ports are RBAC-gated; set bitmask `176` (`128 + 32 + 16`: allow reboot, remount-ro, and sync-disks—or `1` on strictly out-of-band bastion consoles) so emergency hardware recovery works safely without exposing arbitrary SAK kills.

3. **GameDay Steady-State & Recovery Checklist**:
   - Confirm `RTO` (Recovery Time Objective from fault start to restored cluster capacity) beats documented pager SLA by at least $2\times$ safety margin.
   - Verify **zero leaked `tc netem` rules, orphan `iptables`/`nft` drops, or paused cgroup units** remain active after teardown (`tc qdisc show`, `systemctl list-units --state=failed`).
   - Log every discovered silent alert gap (e.g., missing Prometheus scrape during `D`-state freeze) as a P1 engineering remediation ticket before closing the GameDay drill.

### NMI Watchdog & Split-Brain Quorum Matrix

| Failure Signature | Soft Lockup | Hard Lockup (IRQ Freeze) | Control-Plane Network Partition |
| :--- | :--- | :--- | :--- |
| **Kernel Trigger** | Task hogging CPU > `2 * watchdog_thresh` | NMI perf counter detects CPU stuck in CLI IRQ | Keepalived / Raft heartbeat missed beyond `election_timeout` |
| **Linux Action** | Logs backtrace or calls `panic()` if `softlockup_panic=1` | Fires Non-Maskable Interrupt & calls `panic()` | Minority partition drops writes / revokes VIP |
| **SRE Verification** | `dmesg -T \| grep "soft lockup"` | `cat /proc/interrupts \| grep NMI` | Quorum epoch monotonic check (`epoch_new > epoch_old`) |
| **Hardware Fallback** | `panic=5` reboots cleanly via `kexec` | `ipmi_watchdog` power-resets hung motherboard | Dual-bus IPMI STONITH fence isolates zombie leader |



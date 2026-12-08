# Day 93: Kernel Hardening Playbook (`/etc/sysctl.d/*.conf` & Attack-Surface Reduction)

Shipping a default general-purpose Linux kernel exposes dozens of permissive legacy compatibility defaults designed for single-user workstations—from `kernel.kptr_restrict=0` leaking randomized ASLR kernel pointers through `/proc/kallsyms`, to `kernel.unprivileged_bpf_disabled=0` permitting unprivileged JIT spray exploits, to `fs.protected_symlinks=0` allowing `/tmp` TOCTOU symlink privilege escalations, to `net.ipv4.conf.all.accept_redirects=1` enabling MITM route table injection. Hardening a production fleet via **`/etc/sysctl.d/99-hardening.conf`** closes entire vulnerability classes across the VFS, Memory Manager (`mmap_min_addr`, `ASLR`), IPC/Namespace boundary, and Network Stack (`rp_filter`, `tcp_rfc1337`, `syncookies`) without patching application source code.

---

## 1. Taxonomy of Linux Kernel Attack Vectors & `sysctl` Subsystems

Kernel parameters exposed under `/proc/sys/` partition into four core defensive planes:

```text
+---------------------------------------------------------------------------------------------------+
|                        Linux Kernel /proc/sys/ Hardening Defense Matrix                           |
+---------------------------------------------------------------------------------------------------+
| Subsystem      | Key sysctl Parameter                 | Hardened Value | Attack Mitigated         |
+----------------+--------------------------------------+----------------+--------------------------+
| Kernel / Exec  | kernel.kptr_restrict                 | 2              | KASLR Address Leak       |
|                | kernel.dmesg_restrict                | 1              | Kernel Oops Addr Leak    |
|                | kernel.randomize_va_space            | 2 (Full ASLR)  | Stack/Heap/mmap ROP      |
|                | kernel.yama.ptrace_scope             | 1 or 2         | Cross-Proc Memory Dump   |
|                | kernel.unprivileged_bpf_disabled     | 1              | eBPF Verifier / JIT Bugs |
|                | kernel.kexec_load_disabled           | 1              | Unsigned Runtime Kexec   |
+----------------+--------------------------------------+----------------+--------------------------+
| VM & VFS       | vm.mmap_min_addr                     | 65536          | NULL-Page Dereference    |
|                | fs.protected_symlinks / hardlinks    | 1 / 1          | /tmp Race Escalation     |
|                | fs.suid_dumpable                     | 0              | Core-Dump Secret Leak    |
+----------------+--------------------------------------+----------------+--------------------------+
| Network IPv4/6 | net.ipv4.conf.all.rp_filter          | 1 (Strict)     | IP Spoofing / Reflection |
|                | net.ipv4.conf.all.accept_redirects   | 0              | MITM ICMP Redirect Route |
|                | net.ipv4.tcp_rfc1337                 | 1              | TIME-WAIT Assassination  |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart LR
    U["Unprivileged Process (UID 1000)"] -->|"1. Reads /proc/kallsyms"| K["kptr_restrict=2 -> Masks 0x0000000000000000!"]
    U -->|"2. Calls bpf(BPF_PROG_LOAD)"| B["unprivileged_bpf_disabled=1 -> Returns -EPERM!"]
    U -->|"3. Maps page 0x0 via mmap(0)"| M["mmap_min_addr=65536 -> Fails -EACCES!"]
    U -->|"4. Follows sticky /tmp symlink"| V["protected_symlinks=1 -> Blocks cross-UID link!"]
```

---

## 2. Linux Kernel C Structures & Hardening Guard Paths (`kernel/`, `fs/`, `net/`)

### A. Kernel Pointer Hashing & Restriction (`lib/vsprintf.c` `%pK`)

Before KASLR (Kernel Address Space Layout Randomization), attackers hardcoded `commit_creds` addresses directly in ROP payloads. Once KASLR slid the kernel image randomly across physical RAM at every boot, exploits simply opened `/proc/kallsyms` (`%pK`) or `dmesg` (`dmesg_restrict`) to read the randomized base address! Kernel `%pK` formatting enforces `kptr_restrict` directly inside `restricted_pointer()`:

```c
#include <stdint.h>
#include <stdbool.h>

/* Linux Kernel /proc/sys/kernel/ Hardening Globals */
extern int sysctl_kptr_restrict;              /* 0=Expose, 1=Hide unless CAP_SYSLOG, 2=ALWAYS Zero! */
extern int sysctl_dmesg_restrict;             /* 1=Require CAP_SYSLOG to read kernel ring buffer */
extern int sysctl_unprivileged_bpf_disabled;  /* 1=Block bpf(2) for non-CAP_BPF/CAP_SYS_ADMIN;
                                               * 2=Blocked until explicitly re-enabled by root! */
extern unsigned long sysctl_mmap_min_addr;    /* 65536: forbids user mmap below 64 KiB */

/* Security Check Inside fs/namei.c: Sticky-Directory Symlink Guard */
struct path_ownership {
    uint32_t inode_uid;          /* UID owning symlink */
    uint32_t parent_dir_uid;     /* UID owning sticky /tmp directory */
    uint32_t parent_dir_mode;    /* S_ISVTX (01000) Sticky Bit active? */
    uint32_t caller_fsuid;       /* Current task effective filesystem UID */
};

static inline bool may_follow_link(const struct path_ownership *p, int fs_protected_symlinks) {
    if (!fs_protected_symlinks) {
        return true; /* Vulnerable legacy default! */
    }
    /* Sticky world-writable dirs (/tmp): permit ONLY if follower OR dir owner matches link owner! */
    if ((p->parent_dir_mode & 01000U) &&
        p->caller_fsuid != p->inode_uid &&
        p->parent_dir_uid != p->inode_uid) {
        return false; /* Returns -EACCES: prevents root cronjobs hitting attacker /tmp links! */
    }
    return true;
}
```

### B. Strict Reverse Path Filtering (`rp_filter = 1` vs `2` in `net/ipv4/fib_frontend.c`)

Notice the subtle danger between **`rp_filter = 1` (Strict Mode)** and **`rp_filter = 2` (Loose Mode)** inside `fib_validate_source()`:
- **`rp_filter = 1` (RFC 3704 Strict)**: Looks up packet `src_ip` inside the kernel FIB and asserts the **best reverse path back to `src_ip` MUST egress the exact same `ifindex` on which the packet arrived** (`oif == ingress_if`)!
- **`rp_filter = 2` (Loose Mode)**: Asserts solely that `src_ip` is reachable via *any* non-loopback FIB interface (essential on multi-homed BGP asymmetric servers!).

---

## 3. Mathematical Formalization: ASLR Entropy, NULL-Page Mitigation & TIME-WAIT Assassination (`RFC 1337`)

### A. Full ASLR (`randomize_va_space = 2`) Address-Space Entropy
Under `randomize_va_space = 0`, stack, `mmap()` shared libraries (`libc.so.6`), and `brk()` heap occupy fixed deterministic virtual addresses (`P(guess) = 1.0`). Under `randomize_va_space = 2` on `x86_64` (4-level paging, 47-bit user virtual space `0x000000000000 .. 0x00007FFFFFFFFFFF`):
- `mmap` base entropy: **28 to 32 random bits** ($H_{\text{mmap}} \approx 2^{28} \approx 2.68 \times 10^8$ base slides).
- Heap (`brk`) base entropy: **13 to 28 bits** (when PIE binary `-fPIE -pie` is active!). Notice without compiling binaries as Position-Independent Executables (**PIE**), `.text` remains pinned at `0x400000` even when `randomize_va_space = 2`, allowing non-ASLR ROP gadgets!
- Expected brute-force trials to land a single 1-shot exploit on a `fork()`-isolated or crash-monitored daemon with $B = 28$ bits of entropy:
  $$\mathbb{E}[\text{Attempts}] = 2^{B - 1} = 2^{27} \approx 1.34 \times 10^8 \text{ crashes}$$

### B. Why `vm.mmap_min_addr = 65536` Prevents Kernel NULL-Pointer Privilege Escalation
When a kernel bug forgets `if (!ops)` and calls `ops->read()` on a `NULL` (`0x00000000`) struct pointer inside a `syscall`:
- If `mmap_min_addr == 0`, an unprivileged process can invoke `mmap(0x0, 4096, PROT_READ|PROT_WRITE|PROT_EXEC, MAP_FIXED|MAP_ANONYMOUS|MAP_PRIVATE, -1, 0)` and write shellcode into Page `0`—causing the kernel dereferencing `NULL->fn()` to execute attacker shellcode directly in Ring 0 (unless hardware SMEP/SMAP is active)!
- Enforcing `vm.mmap_min_addr >= 65536` raises a safe non-exploitable Ring-0 page fault (`Unable to handle kernel NULL pointer dereference`) causing a clean oops/kill instead of privilege escalation.

### C. TCP TIME-WAIT Assassination Prevention (`net.ipv4.tcp_rfc1337 = 1`)
Under legacy RFC 793, if a delayed duplicate `RST` segment arrives while a socket sits in `TIME_WAIT` ($2\text{MSL} = 60\text{s}$), the kernel immediately deletes the `TIME_WAIT` TCB—allowing old delayed segments from the previous incarnation (or an off-path attacker guessing ports) to reopen and corrupt a fresh connection! Setting `net.ipv4.tcp_rfc1337 = 1` forces the kernel to **ignore `RST` packets inside `TIME_WAIT`**, preserving the full $2 \cdot \text{MSL}$ sequence quarantine window mathematically.

### D. Yama LSM `ptrace_scope` Levels & World-Writable FIFO/Regular Guards
Beyond memory layout and networking, two critical VFS and process isolation controls prevent lateral credential theft inside multi-tenant hosts:
1. **`kernel.yama.ptrace_scope`**:
   - `0`: Classic permissive Unix: any process with same UID can `ptrace(PTRACE_ATTACH)` sibling processes to scrape TLS private keys or SSH agent memory!
   - `1` (Recommended Baseline): Restricted ptrace—only direct parent processes (e.g. `gdb ./app` or `strace -f`) or `CAP_SYS_PTRACE` can inspect child memory.
   - `2`: Admin-only (`CAP_SYS_PTRACE` required globally); `3`: No attach allowed at all (one-way irreversible latch until reboot!).
2. **`fs.protected_fifos = 2` & `fs.protected_regular = 2`**: Blocks processes running inside world-writable sticky directories (`/tmp`, `/var/tmp`) from blindly truncating/writing (`O_CREAT` without `O_EXCL`) to existing regular files or named FIFOs not owned by the caller, closing systemic temporary-file log injection attacks.

```bash
# Production /etc/sysctl.d/99-hardening.conf reload & diff check
sysctl --system
sysctl -n kernel.kptr_restrict kernel.yama.ptrace_scope fs.protected_symlinks vm.mmap_min_addr
```

---

## 4. Compilable Systems C Implementation: Live `/proc/sys/` Security Baseline & `mmap(0)` Guard Verifier

The following compilable C program reads active Linux kernel sysctl knobs from `/proc/sys/` (with portable self-check logic), tests unprivileged `mmap(0x0)` enforcement against `vm.mmap_min_addr`, and evaluates `kptr_restrict` + `rp_filter` baselines:

```c
/*
 * sysctl_audit.c - Direct /proc/sys Security Auditor & NULL-Page Guard Tester
 * Compile: gcc -O2 -Wall -Wextra -pthread sysctl_audit.c -o sysctl_audit
 */

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

static int read_sysctl_int(const char *proc_path, long *out_val) {
    FILE *fp = fopen(proc_path, "r");
    if (!fp) return -1;
    char buf[64];
    if (!fgets(buf, sizeof(buf), fp)) {
        fclose(fp);
        return -1;
    }
    fclose(fp);
    *out_val = strtol(buf, NULL, 10);
    return 0;
}

static void check_knob(const char *name, const char *path, long min_expected) {
    long val = -1;
    if (read_sysctl_int(path, &val) != 0) {
        printf("  [SKIP] %-38s (Unavailable: %s)\n", name, strerror(errno));
        return;
    }
    const char *status = (val >= min_expected) ? "HARDENED" : "VULNERABLE";
    printf("  [%-10s] %-36s = %ld (Expected >= %ld)\n", status, name, val, min_expected);
}

int main(void) {
    printf("Linux Kernel Security Baseline Audit (/proc/sys):\n");
    check_knob("kernel.kptr_restrict",             "/proc/sys/kernel/kptr_restrict", 1);
    check_knob("kernel.dmesg_restrict",            "/proc/sys/kernel/dmesg_restrict", 1);
    check_knob("kernel.randomize_va_space",        "/proc/sys/kernel/randomize_va_space", 2);
    check_knob("vm.mmap_min_addr",                 "/proc/sys/vm/mmap_min_addr", 4096);
    check_knob("fs.protected_symlinks",            "/proc/sys/fs/protected_symlinks", 1);
    check_knob("fs.protected_hardlinks",           "/proc/sys/fs/protected_hardlinks", 1);
    check_knob("net.ipv4.tcp_rfc1337",             "/proc/sys/net/ipv4/tcp_rfc1337", 1);

    /* Probe low-address NULL-page mapping defense directly via mmap(2) */
    void *p = mmap((void *)0x0, 4096, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    if (p == MAP_FAILED) {
        printf("\nNULL-Page Guard Probe: mmap(0x0) safely blocked by kernel (errno=%d: %s)\n",
               errno, strerror(errno));
    } else {
        printf("\nWARNING: mmap(0x0) SUCCEEDED! vm.mmap_min_addr is 0 (CRITICAL RISK)!\n");
        munmap(p, 4096);
    }
    return 0;
}
```

---

## 5. Production War Story: The `rp_filter = 1` Asymmetric BGP Blackhole & `sysctl` Load-Order Override

### The Incident
A security compliance team deployed a strict CIS Level-2 Linux Kernel Hardening baseline across 200 multi-homed Kubernetes ingress servers connected via dual BGP uplinks (`eth0 -> ISP-A`, `eth1 -> ISP-B`). Within minutes of executing `sysctl --system`, **50% of external client connections suffered complete one-way packet timeouts**, while local SSH and intra-cluster health checks reported zero issues! Meanwhile, another team deploying `net.ipv4.ip_forward=1` found their routing disabled randomly on reboot!

### The Investigation & Root Causes
1. **Strict `rp_filter = 1` Drops Valid Asymmetric Multi-Homed Packets**: Client traffic entered over `eth0` (ISP-A), while BGP Best-Path chose `eth1` (ISP-B) as the shortest outbound path back to the client! With `net.ipv4.conf.all.rp_filter = 1`, `fib_validate_source()` verified the best route to `client_ip` pointed out `eth1 != ingress eth0`, silently dropping **every incoming packet on `eth0`** inside the kernel (visible only via `net.ipv4.conf.*.log_martians=1` or `nstat -az TcpExt*` / `IPReversePathFilter`)!
2. **`sysctl` Precedence & `systemd-sysctl` Lexicographic Override Trap**: Notice two subtle traps:
   - For `rp_filter`, the Linux kernel takes **`max(conf.all.rp_filter, conf.<iface>.rp_filter)`**—meaning setting `conf.eth0.rp_filter=2` fails silently if `conf.all.rp_filter=1` remains set!
   - Files in `/etc/sysctl.d/` execute alphabetically (`10-*.conf` -> `99-*.conf`), and **`/etc/sysctl.conf` is deprecated or overridden by `99-sysctl.conf`**. An old `50-k8s.conf` set `ip_forward=1`, only for `99-cis-hardening.conf` (`ip_forward=0`) to crush Kubernetes pod networking every reboot!

### The Remediation
- Set `net.ipv4.conf.all.rp_filter = 2` and `net.ipv4.conf.default.rp_filter = 2` (Loose Reverse Path Filtering) on multi-homed BGP nodes while enabling `log_martians = 1` for security observability.
- Consolidated overrides cleanly into `/etc/sysctl.d/99-production-override.conf` evaluated after vendor/CIS snippets and audited effective kernel states continuously via `sysctl -a`.

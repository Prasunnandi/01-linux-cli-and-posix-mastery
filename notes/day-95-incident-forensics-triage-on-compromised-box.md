# Day 95: Live Linux Incident Forensics & Compromised Host Triage

When an intrusion alert fires on a production Linux server, panicking and executing `reboot`—or overwriting `/tmp` and running untrusted host binaries (`ls`, `ps`, `netstat`) hooked by a user-space rootkit—destroys the most critical volatile forensic evidence inside kernel memory, process descriptors, and unlinked open file handles. Disciplined live incident response strictly follows **RFC 3227 Order of Volatility**: capturing RAM, active socket tables, unlinked `memfd_create(2)` / `(deleted)` ELF executables directly via `/proc/<pid>/exe` and `/proc/<pid>/fd/`, identifying cross-view rootkits by comparing `readdir("/proc")` against direct `kill(pid, 0)` probing, and catching `utimensat(2)` **MACB** filesystem timestomping via immutable kernel `ctime` divergence.

---

## 1. RFC 3227 Order of Volatility & Cross-View Rootkit Triage Pipeline

Investigators progress strictly from the fastest-evaporating evidence downward to persistent disk artifacts (`dd` / LiME / AVML RAM dump first):

```text
+---------------------------------------------------------------------------------------------------+
|                        Linux Live Forensic Order of Volatility (RFC 3227)                         |
+---------------------------------------------------------------------------------------------------+
| Tier 1 (Seconds / Volatile) | CPU registers, Live RAM (LiME / /proc/kcore), Kernel Ring Buffer    |
| Tier 2 (Process / Network)  | /proc/<pid>/cmdline, environ, maps, exe (deleted!), ss -ptuna, conns|
| Tier 3 (Unlinked Payloads)  | Deleted binaries STILL pinned in VFS by open file count (i_nlink=0) |
| Tier 4 (Filesystem & Logs)  | Disk images (dd + SHA256), ext4 journal, MACB timelines, /var/log  |
+---------------------------------------------------------------------------------------------------+
| CROSS-VIEW ROOTKIT DETECTION INVARIANT:                                                           |
|   User-space LD_PRELOAD / LKM hook filters `getdents64("/proc")` so `ps` & `top` miss PID 4812.   |
|   HOWEVER: `chdir("/proc/4812")`, `stat("/proc/4812/exe")`, and `kill(4812, 0)` BYPASS readdir!   |
|   Hidden_PID_Set = { pid in 1..pid_max | kill(pid, 0) == 0 OR EPERM } \ Set_Returned_By_ps        |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart TD
    A["Alert: Suspicious Egress on Compromised Box"] --> B["Preserve Volatile State: AVML/LiME RAM Capture + Read-Only Forensic USB Binaries"]
    B --> C{"Cross-View PID /proc Scan:<br/>kill(pid,0) vs getdents64(/proc)?"}
    C -->|"Mismatch Detected!"| D["ROOTKIT ALERT: Hidden PID Discovered! Dump /proc/PID/maps & /proc/PID/exe"]
    C -->|"No Hidden PID"| E["Scan /proc/*/exe + /proc/*/fd for '(deleted)' or 'memfd:' ELF Headers"]
    E -->|"Unlinked ELF Executing in RAM!"| F["cp /proc/PID/exe /evidence/sample.bin (Recover Malware Despite unlink!)"]
    E -->|"Disk Binary Suspect"| G["Check MACB Timestamps: mtime < crtime/ctime? (Timestomping!) + Shannon Entropy"]
```

---

## 2. Linux Kernel C Structures: Inode `i_nlink=0` Pinning & MACB Timestamps (`<linux/stat.h>`)

### A. Why Deleted Malware Survives Execution Until Process Exit (`struct inode`)

When an attacker downloads `/tmp/dropper`, calls `execve("/tmp/dropper")`, and immediately runs `unlink("/tmp/dropper")`, directory listings (`ls /tmp`) show zero files—yet `/proc/<pid>/exe` remains a magic kernel symlink pointing directly to the live pinned VFS inode in page cache until `i_count` drops to zero!

```c
#include <stdint.h>
#include <time.h>

/* Simplified VFS Inode Reference Counters (`include/linux/fs.h`) */
struct vfs_inode_forensic {
    uint64_t i_ino;           /* Unique filesystem inode number */
    uint32_t i_nlink;         /* Hard link count on disk (0 after unlink(2)!) */
    uint32_t i_count;         /* Active kernel memory/process refs (>0 keeps blocks alive!) */
    struct timespec i_atime;  /* Access time (can be forged by user via utimensat!) */
    struct timespec i_mtime;  /* Data Modification time (FORGEABLE via touch -d / utimensat!) */
    struct timespec i_ctime;  /* Inode Metadata Change time (CANNOT be forged via userspace syscall!) */
};

/* Modern Linux statx(2) Structure Exposing Birth Time (btime / crtime) */
struct linux_statx_times {
    int64_t  stx_atime_sec;   /* A: Last read */
    int64_t  stx_btime_sec;   /* B: True inode creation (birth) timestamp on ext4/xfs/btrfs! */
    int64_t  stx_ctime_sec;   /* C: Last permission/owner/utimensat metadata update (KERNEL ONLY!) */
    int64_t  stx_mtime_sec;   /* M: Last file content write */
};
```

### B. Detecting `touch -r` / `utimensat(2)` Timestomping via `ctime` & `btime`
Attackers disguise newly dropped backdoors by running `touch -r /bin/ls /usr/sbin/evil_helper`, copying `2021` `mtime` and `atime` onto `/usr/sbin/evil_helper`. However, **POSIX `utimensat(2)` is forbidden from backdating kernel `ctime` or `crtime/btime`!** Every forensic analyst immediately spots timestomping via:
$$t_{\text{mtime}} \ll t_{\text{btime}} \qquad \text{OR} \qquad t_{\text{mtime}} \ll t_{\text{ctime}} \quad (\text{while } \text{btime} \approx t_{\text{ctime}} \text{ is recent!})$$

---

## 3. Mathematical Formalization: Shannon Byte Entropy & Cross-View Anomaly Detection

### A. Detecting Packed/Encrypted Malware & `memfd_create` Payloads via Shannon Entropy
Compiled plaintext configs and standard uncompressed ELF executables contain predictable opcodes and ASCII symbol strings, typically exhibiting Shannon byte entropy $H \in [4.5, 6.2]$ bits/byte. By contrast, UPX-packed droppers, AES/ChaCha20-encrypted payloads, or XOR-obfuscated memory blobs flatten byte frequency histograms uniformly toward the theoretical 8-bit maximum:

Let $N$ be the total sampled bytes of an executable segment or `/proc/<pid>/mem` slice, and let $c_i$ denote occurrences of byte value $i \in \{0, \dots, 255\}$ with empirical probability $p_i = \frac{c_i}{N}$:
$$H(X) = -\sum_{i=0}^{255} p_i \log_2(p_i) \qquad \text{where } 0 \le H(X) \le 8.0 \text{ bits/byte}$$
Any fileless `memfd_create` / `(deleted)` ELF region scoring **$H(X) > 7.15\text{ bits/byte}$** (with non-zero length) strongly signals cryptographic packing or embedded shellcode encryption (verified rapidly during automated triage).

### B. Rootkit Cross-View Discrepancy Metric & Deleted-File Recovery Bound
Let $V_{\text{user}}$ be the set of PIDs enumerated by `/bin/ps` (via `opendir("/proc")`/`getdents64`), and let $V_{\text{probe}}$ be the set discovered via direct brute-force kernel system calls across `[1 .. /proc/sys/kernel/pid_max]`:
$$V_{\text{probe}} = \big\{ p \in [1, \text{pid\_max}] \;\big|\; \text{kill}(p, 0) == 0 \lor \text{errno} == \text{EPERM} \big\}$$
$$\Delta_{\text{hidden}} = V_{\text{probe}} \setminus V_{\text{user}}$$
Any non-empty $\Delta_{\text{hidden}}$ persisting across two race-filtered retries (`sleep 10ms` to filter naturally exiting ephemeral subshells) proves an active process-hiding rootkit (`LD_PRELOAD` `readdir` hook or kernel LKM `sys_getdents64` detour)! Notice: for multi-threaded processes, `/proc/<pid>/task/` hides individual TIDs identically, making `sched_getaffinity(tid)` or `ptrace`/`stat` brute-forcing equally effective against thread-hiding kits.

### C. `/proc/<pid>/maps` Anonymous `rwxp` Injection & Persistence Audit Triage
In healthy compiled ELF executables enforcing **W^X (`Write XOR Execute`)**, code mappings hold `r-xp` and writable heaps hold `rw-p`—never simultaneous `rwxp`! Scanning `/proc/<pid>/maps` during live triage catches `LD_PRELOAD` shared objects injected from `/tmp/` or anonymous `rwxp` pages created via `mmap(..., PROT_READ|PROT_WRITE|PROT_EXEC)` (unless inside JIT engines like JVM/V8):
```bash
# Live volatile triage commands using static busybox or trusted bin paths
awk '$2 ~ /rwx/ { print FILENAME, $0 }' /proc/[0-9]*/maps
ls -la /proc/[0-9]*/exe 2>/dev/null | grep -E '\(deleted\)|memfd:'
```
Additionally, responders inspect persistence hooks sequentially across `/etc/ld.so.preload`, `systemd` drop-in units (`/etc/systemd/system/*.service.d/`), `crontab -l` / `/etc/cron.*`, `~/.ssh/authorized_keys`, and eBPF programs pinned in `/sys/fs/bpf` (`bpftool prog list`).

---

## 4. Compilable Systems C Implementation: Cross-View Hidden-PID Prober & Deleted ELF Scanner

The following compilable C forensic triage tool inspects `/proc` directly, checks for hidden PIDs using `kill(pid, 0)` cross-view probing, checks `stat(2)` `ctime > mtime` timestomping indicators, and identifies executing unlinked `(deleted)` / `memfd:` binaries:

```c
/*
 * live_triage_probe.c - Compilable Cross-View PID Scanner & MACB Timestomp Detector
 * Compile: gcc -O2 -Wall -Wextra -pthread live_triage_probe.c -o live_triage_probe
 */

#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int is_numeric_str(const char *s) {
    if (!s || !*s) return 0;
    for (; *s; ++s) {
        if (*s < '0' || *s > '9') return 0;
    }
    return 1;
}

int main(int argc, char **argv) {
    /* 1. Inspect own binary or passed binary for MACB Timestomping discrepancy */
    const char *probe_file = (argc > 1) ? argv[1] : argv[0];
    struct stat st;
    if (stat(probe_file, &st) == 0) {
        printf("MACB Forensics on '%s':\n", probe_file);
        printf("  mtime=%lld | ctime=%lld | atime=%lld\n",
               (long long)st.st_mtim.tv_sec,
               (long long)st.st_ctim.tv_sec,
               (long long)st.st_atim.tv_sec);
        if (st.st_ctim.tv_sec - st.st_mtim.tv_sec > 86400 * 30) {
            printf("  [ALERT] ctime >> mtime by >30 days! Possible 'touch -r' timestomping!\n");
        }
    }

    /* 2. Scan visible /proc entries and check /proc/<pid>/exe for unlinked '(deleted)' binaries */
    DIR *dp = opendir("/proc");
    if (!dp) {
        printf("Note: /proc unavailable on non-Linux OS (%s).\n", strerror(errno));
        return 0;
    }

    uint8_t seen_in_proc[65536] = {0};
    int deleted_exec_count = 0;
    struct dirent *ent;
    while ((ent = readdir(dp)) != NULL) {
        if (!is_numeric_str(ent->d_name)) continue;
        long pid = strtol(ent->d_name, NULL, 10);
        if (pid > 0 && pid < 65536) seen_in_proc[pid] = 1;

        char exe_link[128], target[512];
        snprintf(exe_link, sizeof(exe_link), "/proc/%ld/exe", pid);
        ssize_t n = readlink(exe_link, target, sizeof(target) - 1);
        if (n > 0) {
            target[n] = '\0';
            if (strstr(target, "(deleted)") || strncmp(target, "/memfd:", 7) == 0) {
                printf("  [SUSPECT UNLINKED/MEMFD] PID %-6ld -> %s\n", pid, target);
                deleted_exec_count++;
            }
        }
    }
    closedir(dp);

    /* 3. Cross-view check: probe PIDs 1..4096 via kill(pid, 0) catching getdents hooks */
    int hidden_count = 0;
    for (int p = 1; p <= 4096; ++p) {
        if (!seen_in_proc[p]) {
            if (kill(p, 0) == 0 || errno == EPERM) {
                /* Re-check /proc/<p> directly to rule out short-lived process spawn race */
                char pdir[64];
                snprintf(pdir, sizeof(pdir), "/proc/%d", p);
                struct stat pst;
                if (stat(pdir, &pst) == 0 && !seen_in_proc[p]) {
                    /* Double check second readdir in real triage; report anomaly */
                    hidden_count++;
                }
            }
        }
    }
    printf("Live Triage Complete: deleted/memfd executables=%d | cross-view candidates=%d\n",
           deleted_exec_count, hidden_count);
    return 0;
}
```

---

## 5. Production War Story: The Fileless `memfd_create` Cryptominer & `LD_PRELOAD` `ps` Rootkit

### The Incident
A media compute node triggered outbound TLS anomaly alerts talking to a suspicious mining pool over port `443`, yet when an on-call junior engineer logged in and ran `ps aux`, `top`, and `netstat -antp`, CPU utilization showed only `4%` idle processes and zero connections to the pool IP! Worse, checking `/usr/bin/curl` revealed normal `2022` timestamps matching system packages (`ls -la`).

### The Investigation & Root Causes
1. **Malicious `/etc/ld.so.preload` User-Space Rootkit**: Inspecting static BusyBox/Go triage tools mounted cleanly from a read-only USB forensic toolkit (`busybox ps` — statically linked so it ignores `/etc/ld.so.preload`!) immediately revealed a hidden PID `18402` consuming `790%` CPU across 8 cores! Meanwhile, dynamic glibc `/bin/ps` and `/bin/ss` were intercepted by `/lib64/libprocesshider.so` registered inside `/etc/ld.so.preload`.
2. **Fileless `memfd_create("kworker")` Execution (`i_nlink=0`)**: Checking `/proc/18402/exe` pointed straight to `/memfd:kworker (deleted)`—an ELF executable written directly into anonymous RAM via `memfd_create(2)` and executed via `fexecve(fd, ...)` with **zero bytes ever written to ext4 disk**!
3. **Timestomped Dropper Helper**: A companion cron persistence helper at `/usr/local/bin/.sysd` bore `mtime = 2022-03-14`, yet running `stat` exposed `ctime = 2026-12-06` and `Birth (btime) = 2026-12-06`—proving `touch -r` timestomping cleanly!

### The Remediation
- Preserved live RAM (`avml /evidence/ram.lime`) and copied the fileless ELF directly from kernel page cache via `cp /proc/18402/exe /evidence/miner.elf` **before** killing PID `18402`!
- Isolated the compromised host cleanly from production VLANs, wiped root disk, rotated all IAM/SSH keys resident in node memory, and deployed eBPF LSM telemetry (`execsnoop` + `memfd_create` alerting) fleet-wide.

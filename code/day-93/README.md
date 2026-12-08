# Day 93 Lab: Linux Kernel `/proc/sys` Hardening Auditor

## 1. What Are We Building & Why Does It Matter?

Default Linux configurations leave legacy compatibility doors open: unmasked KASLR pointers (`kptr_restrict=0`), exploitable NULL-page user mappings (`mmap_min_addr=0`), unprivileged eBPF JIT exposure, sticky `/tmp` symlink race conditions, and weak `TIME_WAIT` `RST` handling. Yet tightening `/etc/sysctl.d/*.conf` blindly also triggers outages—most notably setting `rp_filter=1` on asymmetric multi-homed BGP servers or misunderstanding alphabetical `/etc/sysctl.d/` override precedence.

In this lab, we implement a Python kernel hardening auditor that merges `sysctl` configuration drop-in snippets in `systemd-sysctl` lexicographic order, models Linux's `max(all, iface)` `rp_filter` precedence, reproduces asymmetric BGP drops, checks sticky `/tmp` symlink protections, and audits full CIS security baselines.

---

## 2. Python Concepts for Beginners

### A. Sorted Alphabetical Override Merging (`sorted(files.keys())`)

`systemd-sysctl` reads `/etc/sysctl.d/*.conf` in strict ASCII sort order (`10-base.conf` $\to$ `50-net.conf` $\to$ `99-prod.conf`), letting higher-numbered files override earlier entries. Iterating `for fname in sorted(files.keys()):` mirrors this cleanly while stripping inline `#` comments via `.split("#", 1)[0]`.

### B. Multi-Constraint Policy Rules with Optional Bounds (`min_safe` / `exact_safe`)

Using a dataclass `HardeningRule` with optional `min_safe`, `exact_safe`, and `max_safe` boundaries handles both exact flags (`dmesg_restrict == 1`) and thresholds (`mmap_min_addr >= 65536`) uniformly without duplicated conditional chains.

### C. Auditing Effective Kernel Settings Against Policy Dictionaries

Evaluating `audit_kernel_baseline(sysctl_map)` maps every security parameter deterministically to `ComplianceStatus.HARDENED` or `ComplianceStatus.VULNERABLE`.

---

## 3. Step-by-Step Code Walkthrough

1. **`SysctlConfigMerger.merge_configs()` & `effective_rp_filter()`**:
   - Evaluates drop-in `.conf` fragments sequentially and computes `max(conf.all.rp_filter, conf.<iface>.rp_filter)` identically to `net/ipv4/devinet.c`.

2. **`check_rp_filter_ingress()`**:
   - Models incoming packet verification: shows how `rp_filter = 1` drops asymmetric traffic entering `eth0` whose best reverse route exits `eth1`, while `rp_filter = 2` (Loose) permits valid multi-homed flows while blocking martians (`None`).

3. **`check_sticky_tmp_symlink()`**:
   - Implements the exact `fs/namei.c` ownership rule: inside sticky directories (`mode & 01000`), following symlinks fails unless caller UID or directory owner matches the symlink's UID.

4. **`audit_kernel_baseline()`**:
   - Audits 9 core kernel defense settings (`kptr_restrict`, `dmesg_restrict`, `randomize_va_space=2`, `unprivileged_bpf_disabled`, `mmap_min_addr`, `protected_symlinks`, `suid_dumpable`, `tcp_rfc1337`, `accept_redirects`).

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-93/kernel_sysctl_security_auditor.py
```

### Expected Output

```text
=== Testing systemd-sysctl Alphabetical Merge & Override Precedence ===
  [PASS] Alphabetical sysctl load precedence & kernel max(all, iface) verified.

=== Testing Asymmetric BGP Traffic Drop Under Strict vs Loose rp_filter ===
  [PASS] Asymmetric BGP rp_filter=1 blackout vs rp_filter=2 loose rescue verified.

=== Testing Sticky /tmp Symlink Escalation Defense ===
  [PASS] fs.protected_symlinks=1 blocked cross-UID sticky /tmp race.

=== Testing Full Kernel Security Baseline Auditor ===
  [PASS] Full 9-rule CIS kernel hardening audit verified cleanly.

ALL DAY 93 KERNEL HARDENING & SYSCTL TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. Silent `rp_filter` Override Ignored by Kernel
- **Cause**: Setting `conf.eth0.rp_filter = 0` while leaving `conf.all.rp_filter = 1` intact.
- **Fix**: Remember Linux always takes `max(all, iface)`; lower `conf.all.rp_filter` to `0` or `2` if per-interface loosening is needed!

### B. `ValueError: invalid literal for int()` on Commented Sysctl Lines
- **Cause**: Parsing lines containing inline comments (`vm.swappiness = 1 # low swap`) without stripping `#` first.
- **Fix**: Strip `#` comments before converting values (`raw_line.split("#", 1)[0].strip()`).

### C. Confusing `kptr_restrict=1` vs `kptr_restrict=2`
- **Cause**: Assuming `1` hides `/proc/kallsyms` from privileged root containers/daemons.
- **Fix**: `1` only masks pointers for processes lacking `CAP_SYSLOG`; `2` unconditionally zeroes kernel pointers even for root!

---

## 6. Beginner Exercises & Challenges

1. **Extend Multi-Value `kernel.printk` / `tcp_rmem` String Parsing**:
   Support whitespace-separated tuple sysctls (like `net.ipv4.tcp_rmem = 4096 87380 6291456`) inside `SysctlConfigMerger`.

2. **Add `kernel.modules_disabled=1` One-Way Latch Verification**:
   Implement a latch validator checking monotonic sysctl locks (like `modules_disabled=1` and `unprivileged_bpf_disabled=2`) that refuse transitions back to `0` until full system reboot.

3. **Build Live Host `/proc/sys` Reader Mode**:
   When running on Linux (`os.path.exists("/proc/sys")`), inspect actual host `/proc/sys/` files cleanly and emit a JSON compliance report!

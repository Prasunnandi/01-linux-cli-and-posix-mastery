# Day 95 Lab: Live Linux Incident Forensics & Rootkit Triage Scanner

## 1. What Are We Building & Why Does It Matter?

During a live security compromise, running untrusted host binaries (`ps`, `ls`) or rebooting a server wipes critical forensic evidence stored strictly in RAM (`memfd_create` payloads, unlinked running binaries pinned by open file descriptors, and kernel socket tables) or misleads analysts via `touch -r` timestomping. Effective incident response relies on **Cross-View Detection** (probing PIDs outside `readdir("/proc")`), **Shannon Entropy analysis** to spot encrypted/packed droppers, and **MACB inode timestamp validation** (`mtime` vs unforgeable kernel `ctime` and `btime`).

In this lab, we implement a live forensics triage engine in pure Python matching RFC 3227 volatility preservation principles.

---

## 2. Python Concepts for Beginners

### A. Computing Shannon Entropy with `collections.Counter`

Counting byte frequencies across any binary buffer takes one clean pass with `Counter(data)`. Summing `-p * math.log2(p)` measures information randomness between `0.0` (constant bytes) and `8.0` (uniform cryptographic ciphertext or compressed UPX packers):

```python
from collections import Counter
import math

counts = Counter(data)
entropy = -sum((c / len(data)) * math.log2(c / len(data)) for c in counts.values())
```

### B. Detecting Set Discrepancies (`kill(0)` vs `ps` Output)

Finding hidden rootkit processes is literally set difference: any process responding to `kill(pid, 0)` while absent from `/proc` directory listings (`not visible_in_ps_readdir`) exposes user-space or LKM directory filtering hooks cleanly.

### C. Combining Multi-Factor Risk Labels in Lists

A single malicious binary can simultaneously trigger multiple forensic alerts (`TIMESTOMPED` + `PACKED_OR_ENCRYPTED` + `FILELESS_MEMFD_OR_DELETED`). Accumulating enum alerts into `findings` avoids masking secondary IOCs behind early `return` checks.

---

## 3. Step-by-Step Code Walkthrough

1. **`shannon_entropy_bits()`**:
   - Computes exact byte entropy $[0.0, 8.0]$, verifying normal code (`~4.0 bits/B`) sits clearly below packed/encrypted malware blobs (`~7.9 bits/B`).

2. **`LiveForensicsEngine.detect_hidden_rootkit_pids()`**:
   - Identifies PID `18402` (`responsive_to_kill_0 == True` yet `visible_in_ps_readdir == False`), exposing `LD_PRELOAD` or LKM `getdents64` hiding hooks.

3. **`detect_fileless_or_deleted_execs()`**:
   - Scans `/proc/<pid>/exe` targets containing `(deleted)` or `/memfd:`, signaling active executables pinned only in RAM.

4. **`inspect_inode_forensics()`**:
   - Flags `i_nlink == 0 and i_count > 0` (recoverable directly via `/proc/<pid>/exe`!), compares `mtime_epoch` against kernel-enforced `ctime_epoch` and `btime_epoch` to prove `touch -r` tampering, and checks payload entropy.

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-95/live_forensics_triage_and_proc_scanner.py
```

### Expected Output

```text
=== Testing Cross-View PID Rootkit & Fileless memfd_create Detection ===
  [PASS] Cross-view kill(0) exposed hidden rootkit PID 18402 & fileless memfd binary.

=== Testing Shannon Entropy Classifier (Normal ELF vs Packed/Encrypted Dropper) ===
  [PASS] Normal code entropy=3.99 bits/B vs Packed blob entropy=8.00 bits/B.

=== Testing MACB Inode Timestomping & i_nlink=0 RAM Recovery ===
  [PASS] Caught touch -r timestomp + packed entropy + i_nlink=0 RAM-recoverable ELF.

ALL DAY 95 LIVE INCIDENT FORENSICS TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `ValueError: math domain error` on Zero-Count Bytes
- **Cause**: Calling `math.log2(0)` if iterating `range(256)` blindly instead of existing histogram counts.
- **Fix**: Iterate `Counter(data).values()` cleanly so only non-zero byte counts ($p > 0$) ever pass to `math.log2()`.

### B. False-Positive Hidden PIDs from Short-Lived Processes
- **Cause**: Comparing `/proc` snapshot taken at $t_0$ against `kill(pid, 0)` run at $t_1$ when a short shell command spawned right between scans.
- **Fix**: Verify persistent anomalies twice across a brief pause (or call `stat(f"/proc/{pid}")` directly).

### C. Confusing `i_nlink == 0` with Corrupt Disk Inodes
- **Cause**: Assuming `i_nlink == 0` means disk errors—on healthy Linux boxes, ordinary rolling log files (`nginx` or `/tmp` handles) legitimately show `(deleted)` while holding open file descriptors.
- **Fix**: Correlate `(deleted)` specifically on **executable `/proc/*/exe`** symlinks or `/memfd:` anonymous mappings rather than harmless log files!

---

## 6. Beginner Exercises & Challenges

1. **Detect `LD_PRELOAD` and Shared-Library Injection in `/proc/<pid>/maps`**:
   Add a memory-map scanner inspecting `/proc/<pid>/maps` entries for suspicious `rwxp` anonymous pages (`[heap]`/`[stack]` executable or unbacked `memfd` mappings) and `/tmp/*.so` preloads.

2. **Build Ext4 Journal (`jbd2`) Cross-Check Validator**:
   Simulate historical inode modification commits inside an ext4 journal log and prove `touch -r` leaves a contradicting historical write entry inside the journal even if filesystem headers appear quiet.

3. **Compute Rolling Sliding-Window Entropy (`256B` Chunks)**:
   Slide a 256-byte window across a mixed normal-ELF + appended encrypted-config binary so small embedded secrets inside huge normal binaries don't get diluted by overall average entropy!

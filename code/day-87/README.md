# Day 87 Lab: Red Hat RPM Binary Packager, EVR Comparator & Scriptlet Simulator

## 1. What Are We Building & Why Does It Matter?

Enterprise Linux systems (`RHEL`, `Fedora`, `AlmaLinux`) install and upgrade software via `.rpm` packages managed by `rpm` and `dnf`. Unlike simple `.tar.gz` archives, an `.rpm` file starts with a fixed 96-byte Big-Endian Lead block, followed by self-describing indexed Header tag tables storing metadata (`NAME`, `VERSION`, `RELEASE`, `EPOCH`) and file policy flags (`%config(noreplace)`). Furthermore, RPM upgrades follow a notorious 6-step scriptlet timeline where the *old* package's `%preun`/`%postun` hooks run *after* the *new* package's `%post` hook—meaning a missing `$1` argument guard stops running production services during routine upgrades!

In this lab, we implement RPM's binary header packager, exact `rpmvercmp` version comparator (`~`, `^`, and numeric-over-alpha precedence), `%config(noreplace)` upgrade resolver (`.rpmnew` vs `.rpmsave`), and transaction scriptlet simulator in pure Python.

---

## 2. Python Concepts for Beginners

### A. Big-Endian Network Byte Order with `struct` (`!`)

While x86_64 CPUs are little-endian (`<`), RPM binary headers specify Big-Endian (`!`) across all architectures so packages parse uniformly on x86_64, ARM64, PowerPC, and s390x:

```python
import struct

# Pack 16-byte Header Intro: 3-byte magic, 1-byte version, uint32 reserved, nindex, hsize
intro = struct.pack("!3sBIII", b"\x8E\xAD\xE8", 1, 0, 4, 128)
```

### B. 4-Byte Memory Alignment Inside Variable Data Stores

In RPM Metadata Headers, 32-bit integer tags (`RPMTYPE_INT32`) must start on a multiple of 4 bytes inside `data_store` even if preceding strings ended on odd offsets. Modulo padding handles alignment cleanly:

```python
if len(data_store) % 4 != 0:
    padding = 4 - (len(data_store) % 4)
    data_store.extend(b"\x00" * padding)
```

### C. Tokenizing Heterogeneous Version Strings

`rpmvercmp()` splits strings into maximal runs of digits, letters, and special characters (`~`, `^`), ignoring dots and hyphens cleanly with a pointer scan loop rather than rigid regex assumptions.

---

## 3. Step-by-Step Code Walkthrough

1. **`RPMBinaryBuilder`**:
   - Builds the invariant 96-byte Lead (`0xEDABEEDB` magic) + 16-byte Header Intro (`0x8EADE8` magic) + four 16-byte `rpm_index_entry` structs + 4-byte aligned Data Store, then parses every tag back cleanly.

2. **`rpmvercmp()` & `compare_evr()`**:
   - Compares `(Epoch, Version, Release)` tuples enforcing RPM rules: `~` sorts before empty strings, `^` sorts between base release and `.1` micro-updates, and numeric segments beat alphabetic segments (`1.0.1 > 1.0.a`).

3. **`resolve_rpm_config()`**:
   - Models the critical operational difference between `%config` (clobbers edited file and saves user copy to `.rpmsave`) and `%config(noreplace)` (preserves admin file and writes new config to `.rpmnew`).

4. **`RPMTransactionSimulator`**:
   - Reproduces the live production upgrade timeline (`New %pre $1=2` -> `Unpack` -> `New %post $1=2` -> `Old %preun $1=1`), showing how an unguarded `%preun` stops a newly upgraded daemon.

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-87/rpm_binary_header_and_spec_parser.py
```

### Expected Output

```text
=== Testing Big-Endian RPM Binary Lead + Header Tag Builder ===
  [PASS] 96-byte Lead + Big-Endian Tag Index serialized and parsed cleanly.

=== Testing rpmvercmp & EVR Precedence (~, ^, Numeric > Alpha) ===
  [PASS] ~, ^, numeric-over-alpha, and Epoch comparisons verified.

=== Testing %config vs %config(noreplace) Behavior ===
  [PASS] .rpmnew vs .rpmsave protection verified.

=== Testing RPM Upgrade Scriptlet Execution Order ($1 == 2 vs $1 == 1) ===
  [PASS] Simulated New %post ($1=2) followed by Old %preun ($1=1) verified.

ALL DAY 87 REDHAT RPM PACKAGING TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `struct.error: unpack requires a buffer of 96 bytes`
- **Cause**: Passing truncated binary slices into `parse_rpm_prefix()`.
- **Fix**: Check `len(raw) >= 112` (96-byte Lead + 16-byte Intro) before calling `struct.unpack()`.

### B. Unaligned Integer Reads (`RPMTYPE_INT32`)
- **Cause**: Reading a 4-byte integer immediately after a variable-length NUL-terminated string without accounting for alignment padding.
- **Fix**: Compute `offset` relative to `data_store` after padding `data_store` to `len % 4 == 0` prior to appending integers.

### C. Wrong Upgrade Decisions in `%preun`
- **Cause**: Checking `if new_pkg` instead of counting remaining package instances (`$1`).
- **Fix**: Remember `$1 == 0` means final deletion; `$1 >= 1` means an instance remains installed (upgrade in progress).

---

## 6. Beginner Exercises & Challenges

1. **Add SVR4 New-ASCII CPIO Payload Packager (`070701`)**:
   Write a `pack_cpio_entry(path, content)` helper generating 110-byte `070701` CPIO headers + NUL-padded filenames + 4-byte aligned file contents ending with `"TRAILER!!!"`.

2. **Implement `%config(missingok)` & `%ghost` File Auditing (`rpm -V`)**:
   Build a `verify_installed_files()` method that checks disk file hashes against stored RPM SHA-256 digests without flagging missing `%config(missingok)` or `%ghost` log paths as broken.

3. **Rich Dependency Boolean Evaluator (`(A >= 2.0 and B) or C`)**:
   Write a recursive boolean expression parser supporting RPM Rich Dependencies (`and`, `or`, `unless`, `with`) against a dictionary of installed EVR packages.

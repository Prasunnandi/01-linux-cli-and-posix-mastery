# Day 90 Lab: Myers $O(ND)$ Diff & Context-Aware Unified Patch Engine

## 1. What Are We Building & Why Does It Matter?

Backporting critical security fixes onto stable Linux kernels or enterprise source trees relies on `diff(1)` and `patch(1)`. Naive line-by-line comparisons break the moment line numbers shift, whereas **Eugene Myers' Shortest Edit Script (SES)** finds the exact minimal set of insertions and deletions between two files, and **Unified Diffs (`-u`)** surround edits with context anchor lines (` `) so patches apply safely even if earlier edits added or deleted dozens of lines upstream.

In this lab, we implement Myers' greedy diagonal diff algorithm from scratch in pure Python, bundle separate edits into multi-hunk unified diffs with 3-line context windows, implement `-pN` path prefix stripping, and build a zero-fuzz patch applier that handles offset line drift cleanly while rejecting conflicting edits safely into `.rej` descriptors.

---

## 2. Python Concepts for Beginners

### A. Mapping Signed Diagonals (`k = x - y`) with Python Dictionaries

In Myers' algorithm, diagonal index $k$ ranges symmetrically from $-D$ to $+D$ (both negative and positive integers). Rather than computing array offsets manually like in C, Python dictionaries accept negative integer keys natively:

```python
v = {1: 0}
for k in range(-d, d + 1, 2):
    x = v.get(k + 1, 0)  # Safe lookup even on outer boundary diagonals!
```

### B. Merging Overlapping Context Windows Using Interval Tuples

When two edits sit close together (within `2 * context = 6` lines), `diff -u` merges them into a single unified hunk rather than printing duplicate overlapping lines. Comparing the new range's start `s_new <= end_g + 1` groups contiguous ranges cleanly in a single pass!

### C. In-Place List Slice Replacement in Python

When `patch` locates a match at index `pos` spanning `len(pattern)` lines, Python replaces that exact region with `replacement` (which can be longer, shorter, or equal length!) in one clean statement:

```python
working[matched_pos : matched_pos + len(pattern)] = replacement
```

---

## 3. Step-by-Step Code Walkthrough

1. **`myers_ses()`**:
   - Iterates edit distance `d = 0, 1, 2, ...` exploring diagonals `k = x - y`, greedily walking maximal diagonal matches (`lines_a[x] == lines_b[y]`), and recording each frontier snapshot inside `trace` so backward reconstruction recovers the exact `(' ', line) / ('-', line) / ('+', line)` sequence.

2. **`generate_unified_diff()`**:
   - Converts raw Myers edit steps into standard unified diff hunks (`--- a/...`, `+++ b/...`, `@@ -old_s,old_cnt +new_s,new_cnt @@`) grouped dynamically around 3-line context anchors.

3. **`strip_path_prefix()`**:
   - Models `patch -p1` / `patch -p0` path stripping so `a/net/ipv4/tcp.c` resolves cleanly inside any target source checkout root.

4. **`apply_unified_hunks()`**:
   - Evaluates exact target patterns (`' '` context + `'-'` lines), searches outward (`0, +1, -1, ...`) when upstream LTS code shifted line numbers (`applied_offsets = +40`), enforces strict zero-fuzz security safety on conflicts, and honors `--dry-run`.

---

## 4. How to Run & Expected Output

Run the test suite from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-90/myers_diff_and_unified_patch_engine.py
```

### Expected Output

```text
=== Testing Myers O(ND) Shortest Edit Script (SES) ===
  [PASS] Myers greedy diagonal SES computed exact 1 DEL + 2 INS minimal delta.

=== Testing Multi-Hunk Unified Diff Generation & Exact Patch Apply ===
  [PASS] Multi-hunk unified diff reconstructed exact target file cleanly.

=== Testing Offset Drift Recovery (+40 Upstream Lines Added) & .rej Rejection ===
  [PASS] Patch engine cleanly located +40 shifted hunks without corruption.
  [PASS] Zero-fuzz conflict rejected cleanly into .rej without corrupting target file.

ALL DAY 90 MYERS DIFF & UNIFIED PATCH TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `KeyError` on Outer Diagonal Boundaries During Backtracking
- **Cause**: Indexing `v_prev[k - 1]` or `v_prev[k + 1]` directly when `k == -d` or `k == +d` (where the adjacent edge didn't exist in previous contour `d - 1`).
- **Fix**: Use `.get(key, -1)` / `.get(key, 0)` cleanly alongside the explicit `k == -d` and `k != d` boundary checks.

### B. Corrupted Cumulative Line Numbers in Multi-Hunk Patches
- **Cause**: Applying Hunk #2 using `hunk.old_start` without adjusting for lines added/deleted by Hunk #1!
- **Fix**: Track `cum_delta += len(replacement) - len(pattern)` after each applied hunk and search around `(hunk.old_start - 1) + cum_delta`.

### C. Empty File Insertion Line Index Bug (`@@ -0,0 +1,5 @@`)
- **Cause**: Adding `+ 1` blindly to empty deletion counts (`old_cnt == 0`) produces invalid 1-based markers when inserting into a brand-new empty file.
- **Fix**: Follow GNU `diff` convention cleanly: `old_s = idx + (1 if old_cnt > 0 else 0)`.

---

## 6. Beginner Exercises & Challenges

1. **Unified Diff Parser (`parse_unified_diff`)**:
   Write a parser that reads raw multi-file unified diff strings (`diff --git ...`, `@@ -l,c +l,c @@`) back into structured `DiffHunk` objects cleanly!

2. **Configurable Fuzz Mode (`-F 1` / `-F 2`) Demonstration**:
   Add an optional `fuzz: int = 0` parameter to `apply_unified_hunks()` that strips up to `fuzz` outer context lines on conflict—demonstrating both why fuzz helps harmless formatting shifts and why security teams ban it with `-F 0`.

3. **Duplicate Patch / Reverse-Detection (`--forward`)**:
   Before failing a hunk, check whether `replacement` matches the target file instead of `pattern`, alerting `"Reversed (or previously applied) patch detected!"` cleanly without modifying the file!

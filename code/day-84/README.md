# Day 84 Lab: GNU Make DAG Engine & Incremental Builder

## 1. What Are We Building & Why Does It Matter?

Incremental build speed makes the difference between a 2-second edit-compile-test loop and a 20-minute full rebuild. GNU Make powers millions of open-source and Linux kernel builds using a simple dependency graph model, yet real-world Makefiles routinely break due to missing `.PHONY` declarations, unguarded build directory timestamps, or expensive recursive `=` variable evaluations.

In this lab, we construct an exact Python simulation of GNU Make's two-phase engine. You will trace how Phase 1 splits immediate (`:=`) and deferred (`=`) variable evaluation, how Phase 2 walks the dependency DAG comparing nanosecond disk modification timestamps (`st_mtim`), why order-only prerequisites (`| build`) prevent spurious rebuilds when directories update, and how automatic variables (`$@`, `$<`, `$^`, `$?`) dynamically rewrite build recipes.

---

## 2. Python Concepts for Beginners

### A. Tracking Recursive Graph Cycles with a `visiting` Set

Before rebuilding a target, Depth-First Search (DFS) adds the node to a `visiting` active-path set. If recursion encounters a node already inside `visiting`, there is a cycle (`a.o -> b.o -> a.o`):

```python
visiting = set()
def dfs(node):
    if node in visiting:
        raise RuntimeError(f"Circular dependency on {node}")
    visiting.add(node)
    for dep in prereqs[node]:
        dfs(dep)
    visiting.remove(node)
```

### B. Splitting Rule Syntax and Order-Only Pipes (`|`)

Makefile lines separate the target from prerequisites using `:`, and split normal prerequisites from order-only prerequisites using `|`. Python's `str.split(sep, 1)` handles both cleanly:

```python
rule = "build/main.o: src/main.c include/net.h | build"
target, rhs = rule.split(":", 1)
normals, order_only = rhs.split("|", 1)
# normals -> ["src/main.c", "include/net.h"], order_only -> ["build"]
```

### C. Preserving Order While Deduplicating Prerequisites (`$^`)

GNU Make defines `$^` as all normal prerequisites with duplicates removed *without* scrambling their left-to-right order (critical for static `.a` linker flags!). A small helper loop with a `seen` set preserves exact input order cleanly.

---

## 3. Step-by-Step Code Walkthrough

1. **`VirtualFilesystem`**:
   - Simulates nanosecond-precision POSIX modification timestamps (`mtime_ns`) so sub-second file touches trigger accurate rebuild comparisons without relying on real filesystem sleep delays.

2. **`MakeEngine.set_var()` & `_expand_vars()`**:
   - Evaluates `:=` expressions once when defined in Phase 1, while storing `=` templates unexpanded until actually referenced inside rules/recipes in Phase 2 (tracking evaluation counts in `eval_count`).

3. **`MakeEngine.add_rule()`**:
   - Registers `.PHONY` targets, parses normal vs. `|` order-only prerequisite lists, and binds recipe templates.

4. **`MakeEngine.build()`**:
   - Traverses the DAG post-order from the requested goal.
   - Rebuilds a target if it is `.PHONY`, missing on disk, or any normal prerequisite is newer or was just rebuilt—while checking order-only prerequisites (`build`, `bin`) **only** when they don't exist on disk.

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-84/makefile_dag_and_incremental_builder.py
```

### Expected Output

```text
=== Testing Immediate (:=) vs Deferred (=) Variable Flavor ===
  [PASS] Clean initial build executed exact topological order & auto-vars.

=== Testing Up-to-Date Zero-Op Build & Order-Only Directory Guard ===
  [PASS] Up-to-date build skipped everything even after 'build/' directory mtime changed.

=== Testing Incremental Single-Source vs Shared-Header Rebuild Closure ===
  [PASS] Touching src/net.c rebuilt ONLY net.o + bin/app (skipped main.o).
  [PASS] Touching shared include/net.h triggered transitive rebuild of both objects.

=== Testing .PHONY Protection Even When Disk File Exists ===
  [PASS] .PHONY target bypassed disk file timestamp check cleanly.

=== Testing Circular Dependency Detection ===
  [PASS] Dependency cycle a.o <-> b.o detected and terminated cleanly.

ALL DAY 84 MAKEFILE DAG & INCREMENTAL BUILD TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `RecursionError` on Cyclic Makefiles
- **Cause**: Checking `visited` only after recursing into prerequisites instead of checking `if node in visiting:`.
- **Fix**: Check active recursion membership (`visiting`) **before** iterating through children.

### B. `FileNotFoundError` for Missing Source Files
- **Cause**: A `.c` or `.h` prerequisite listed in a rule doesn't exist in `vfs` and has no matching recipe.
- **Fix**: Ensure input source fixtures (`vfs.touch("src/main.c")`) are seeded or catch missing prerequisites explicitly.

### C. Spurious Rebuilds on Unrelated Directory Activity
- **Cause**: Putting `build` before the `|` character (`build/main.o: src/main.c build`), treating directory `mtime` changes as source updates.
- **Fix**: Keep directory dependencies strictly after `|` (`build/main.o: src/main.c | build`).

---

## 6. Beginner Exercises & Challenges

1. **Implement Pattern Rules (`build/%.o: src/%.c`)**:
   Extend `MakeEngine` to match `%` wildcard stem templates when an explicit rule for `build/foo.o` isn't registered, setting the automatic stem variable `$*` (`foo`).

2. **Add `-MMD -MP` Header Dependency Ingestion**:
   Write a `load_depfile(".d")` method that parses generated compiler `.d` rules and dynamically injects header prerequisites into existing object rules before Phase 2 starts.

3. **Build-Time Parallel Level Estimator (`make -j N`)**:
   Modify `build()` to group independent targets into wave layers (`Level 0: [build, bin]`, `Level 1: [main.o, net.o]`, `Level 2: [bin/app]`) and calculate maximum parallel speedup vs critical path length!

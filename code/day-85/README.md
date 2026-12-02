# Day 85 Lab: Modern Build Toolchains (CMake & Ninja Engine)

## 1. What Are We Building & Why Does It Matter?

Large C/C++ repositories migrate from GNU Make to **CMake + Ninja** to achieve two critical engineering goals: clean dependency encapsulation (`PRIVATE` vs. `PUBLIC` vs. `INTERFACE` flags) and near-instantaneous incremental builds. Unlike Make—which silently ignores changes to `CFLAGS` unless files are manually wiped with `make clean`—Ninja hashes every expanded build command inside `.ninja_log` and leverages `restat = 1` rules to avoid cascading rebuilds when code generators emit unchanged files.

In this lab, we construct a two-tier pure Python build toolchain simulator. You will implement CMake's transitive target-flag propagator (`CMakeGenerator`) and Ninja's deterministic edge executor (`NinjaExecutor`), verifying command hashing, `restat = 1` output pruning, and bounded concurrency `link_pool` scheduling.

---

## 2. Python Concepts for Beginners

### A. 64-Bit FNV-1a Hashing Without External Libraries

Ninja uses FNV-1a to generate fast deterministic 64-bit fingerprints of long compiler command strings. In Python, integer arithmetic has arbitrary precision, so we mask with `& 0xFFFFFFFFFFFFFFFF` to keep values strictly 64-bit unsigned:

```python
h = 0xCBF29CE484222325  # 64-bit FNV offset basis
for b in "clang++ -O2 -c main.cpp -o main.o".encode("utf-8"):
    h ^= b
    h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
```

### B. Breadth-First Dependency Walking for `PUBLIC` vs `INTERFACE`

When an executable links against `sensor_core`, which in turn links `header_math`, CMake walks the link tree recursively. Using a `visited` set stops infinite recursion on circular imports while extracting `public_flags + interface_flags`—never `private_flags`.

### C. Topological Wave Execution

In `NinjaExecutor.build_all()`, an edge is ready to execute in the current wave only when none of its `inputs` remain in the set of `pending_outputs`. Grouping edges into wave layers naturally separates compilation edges from the downstream linker edge.

---

## 3. Step-by-Step Code Walkthrough

1. **`CMakeTarget` & `CMakeGenerator.resolve_compile_flags()`**:
   - Models CMake's modern target-based design: `private_flags` stay strictly inside `sensor_core`, while `public_flags` and `interface_flags` propagate upward to `api_server`.

2. **`NinjaEdge` & `fnv1a_64()`**:
   - Expands `$in`, `$out`, and `$flags` placeholders into an exact concrete shell string and hashes it cleanly.

3. **`NinjaExecutor._is_edge_dirty()`**:
   - Evaluates three dirty conditions: missing output file, `.ninja_log` command hash mismatch (detecting `-O2` -> `-O3` changes automatically!), or newer `input` / `dep_header` timestamps.

4. **`restat = True` Optimization**:
   - After `PROTOC` regenerates `schema.pb.h` due to a comment change in `schema.proto`, Ninja checks whether the output bytes match the previous bytes on disk. Because `schema.pb.h` content didn't change, its `mtime` isn't bumped, pruning `CXX` and `LINK` automatically!

---

## 4. How to Run & Expected Output

Run the test script from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-85/ninja_build_manifest_and_parallel_executor.py
```

### Expected Output

```text
=== Testing CMake PRIVATE / PUBLIC / INTERFACE Flag Visibility ===
  [PASS] CMake visibility isolation (PRIVATE blocked, PUBLIC/INTERFACE propagated).

=== Testing Ninja Build Execution, .ninja_log Command Hashing & restat=1 ===
  [PASS] Clean build & null-build zero-op verified.
  [PASS] restat=1 preserved output mtime and pruned downstream C++ & Link steps.
  [PASS] .ninja_log command-line FNV-1a hash detected flag change without source edit.

ALL DAY 85 CMAKE & NINJA BUILD ENGINE TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. Flag Leak Across Targets (`assert "-fno-exceptions" not in api_flags`)
- **Cause**: Accidentally collecting `dep.private_flags` during recursive BFS traversal over `link_deps`.
- **Fix**: Apply `target.private_flags` **only** to `target` itself; propagate strictly `dep.public_flags + dep.interface_flags` across dependencies.

### B. `RuntimeError: Cyclic dependency in Ninja build graph`
- **Cause**: Adding an edge whose output also feeds back as an upstream input of itself.
- **Fix**: Check topological wave readiness (`all(inp not in pending_outputs)`), guaranteeing clear failure diagnostics if cycles enter `build.ninja`.

### C. Missed Rebuild When Editing `flags_str`
- **Cause**: Checking only `mtime` timestamps in `_is_edge_dirty()` like GNU Make.
- **Fix**: Record and compare `self.ninja_log[out] != fnv1a_64(edge.expanded_command())` so compiler flag mutations trigger clean rebuilds automatically.

---

## 6. Beginner Exercises & Challenges

1. **Emit Valid `compile_commands.json` Database**:
   Add a method `export_compile_commands()` to `NinjaExecutor` generating standard JSON entries (`directory`, `command`, `file`, `output`) consumed by `clangd` and static analyzers.

2. **Enforce Concurrent Worker Slots in `link_pool`**:
   Create 4 independent executables linking simultaneously inside `"link_pool"` (`depth=2`) and log step execution batches asserting at most 2 link commands execute concurrently per batch.

3. **Implement `.ninja_deps` Binary Encoder**:
   Serialize `edge.outputs` and `edge.dep_headers` into a compact binary stream matching the `# ninjadeps\n` header (`struct.pack("<12sI", ...)`).

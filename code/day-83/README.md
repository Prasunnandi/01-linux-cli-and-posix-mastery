# Day 83 Lab: Dynamic Linker (`ld.so`), RPATH/RUNPATH & `LD_PRELOAD` Resolver

## 1. What Are We Building & Why Does It Matter?

When an ELF executable starts on Linux, the kernel hands control to the dynamic linker (`ld-linux-x86-64.so.2`) to locate every shared library (`.so`) listed in `DT_NEEDED`, map its code into memory, and resolve symbol addresses like `malloc` or `printf`. Subtle differences between legacy `DT_RPATH` and modern `DT_RUNPATH`, the behavior of `$ORIGIN` relative paths, security protections for `setuid` binaries (`AT_SECURE`), and `LD_PRELOAD` symbol interposition determine whether production services launch cleanly or crash with `cannot open shared object file`.

In this lab, we construct a pure Python simulation of the ELF dynamic linker. It models the 64-bit `DT_GNU_HASH` Bloom filter for $\mathcal{O}(1)$ symbol lookup skipping, enforces ELF path-search precedence rules, demonstrates why `DT_RUNPATH` is strictly non-transitive, and simulates `LD_PRELOAD` interception plus `dlsym(RTLD_NEXT, ...)` chaining.

---

## 2. Python Concepts for Beginners

### A. Building an $\mathcal{O}(1)$ 64-Bit Bloom Filter with Bit Masks

GNU ELF libraries accelerate symbol lookups with a 64-bit integer acting as a bitset (`self.mask_word`). We set two hash-derived bits when exporting a symbol and check them with bitwise AND (`&`):

```python
mask_word = 0
bit1, bit2 = 5, 42
mask_word |= (1 << bit1) | (1 << bit2)

# Instant check without looping over exported function names:
may_exist = bool((mask_word >> bit1) & 1) and bool((mask_word >> bit2) & 1)
```

### B. Breadth-First Dependency Traversal (`queue.pop(0)`)

The dynamic linker loads `DT_NEEDED` libraries breadth-first so top-level libraries always appear earlier in global symbol scope than nested transitive libraries:

```python
queue = [main_binary]
while queue:
    current = queue.pop(0)
    for dep_name in current.dt_needed:
        lib = locate_library(dep_name)
        queue.append(lib)
```

### C. Positional Slice Searching for `RTLD_NEXT`

In C, `dlsym(RTLD_NEXT, "malloc")` finds the *next* shared library after the calling library. Python list slicing `scope[caller_idx + 1:]` expresses this cleanly in a single line.

---

## 3. Step-by-Step Code Walkthrough

1. **`GnuBloomFilter` & `gnu_hash()`**:
   - Implements the exact djb2 hash algorithm (`h = h * 33 + c`) used by `.gnu.hash` sections and encodes symbol bits into a 64-bit Bloom word.

2. **`SharedObject` Dataclass**:
   - Captures ELF dynamic attributes: `dt_needed`, `dt_rpath`, `dt_runpath`, `origin_dir`, and `exports`.

3. **`DynamicLinker.locate_library()`**:
   - Implements the exact search hierarchy: legacy `DT_RPATH` (when `DT_RUNPATH` is absent) $\to$ `LD_LIBRARY_PATH` $\to$ direct `DT_RUNPATH` $\to$ `/etc/ld.so.cache` $\to$ default `/lib64`/`/usr/lib64` directories.
   - Enforces the Linux kernel `AT_SECURE` guard by stripping `LD_LIBRARY_PATH` and ignoring `$ORIGIN` on privileged executables.

4. **`DynamicLinker.resolve_symbol()` & `resolve_rtld_next()`**:
   - Inserts `LD_PRELOAD` libraries immediately after the main executable in global scope so preloaded wrappers intercept `libc` symbols first, while `resolve_rtld_next()` skips past the wrapper to retrieve the underlying `libc` address.

---

## 4. How to Run & Expected Output

Execute the test suite using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-83/dynamic_linker_rpath_and_preload_resolver.py
```

### Expected Output

```text
=== Testing Non-Transitive DT_RUNPATH vs Transitive DT_RPATH ===
  [PASS] Non-transitive DT_RUNPATH isolation verified (reproduced plugin failure).
  [PASS] Transitive legacy DT_RPATH resolved child dependency.

=== Testing $ORIGIN Relative Path & LD_PRELOAD + dlsym(RTLD_NEXT) ===
  [PASS] $ORIGIN resolved, LD_PRELOAD intercepted malloc, and RTLD_NEXT chained to libc.

=== Testing AT_SECURE Kernel Guard (setuid strips LD_PRELOAD & LD_LIBRARY_PATH) ===
  [PASS] AT_SECURE=True neutralized LD_PRELOAD hijacking cleanly.

ALL DAY 83 DYNAMIC LINKER & LD_PRELOAD TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `RuntimeError: error while loading shared libraries: cannot open shared object file`
- **Cause**: Relying on `app`'s `DT_RUNPATH` to locate a grandchild dependency needed by a plugin `.so`.
- **Fix**: Give every plugin `.so` its own `-Wl,-rpath,'$ORIGIN'` entry instead of relying on the host executable's `RUNPATH`.

### B. `StopIteration` when resolving `RTLD_NEXT`
- **Cause**: Calling `next(...)` over `scope` without a default value (`None` or `-1`) when `caller_path` isn't loaded.
- **Fix**: Always supply a sentinel fallback `next((...), -1)` and raise a clear `RuntimeError` if negative.

### C. Stale `LD_PRELOAD` Behavior Under `sudo`
- **Cause**: Expecting `LD_PRELOAD=./hook.so sudo mycmd` to inject hooks into privileged binaries.
- **Fix**: Understand that the kernel sets `AT_SECURE = 1` across `setuid` transitions, intentionally neutralizing environment-injected libraries.

---

## 6. Beginner Exercises & Challenges

1. **Support `DT_SYMBOLIC` (`-Wl,-Bsymbolic`) Flag**:
   Add an `is_symbolic: bool` field to `SharedObject` so calls inside that `.so` bind directly to its own `exports` dictionary before checking global `LD_PRELOAD` scope.

2. **Visualize Dependency Tree Like `lddtree`**:
   Write a helper `print_dependency_tree(main_bin)` that recursively prints an ASCII tree showing each library, whether it loaded via `RUNPATH`, `ld.so.cache`, or `LD_PRELOAD`, and flags circular `DT_NEEDED` cycles.

3. **Benchmark Bloom Filter Skip Rate**:
   Create 20 dummy `SharedObject` libraries exporting 50 distinct symbols each, probe 1,000 missing symbol names, and measure what percentage of `.so` files are eliminated immediately by `bloom.may_contain()` without scanning `exports`!

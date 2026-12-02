# Day 82 Lab: Compiler SSA IR Optimizer, Constant Folding & ThinLTO Engine

## 1. What Are We Building & Why Does It Matter?

When you enable `-O2`, `-O3`, or `-flto` in GCC or Clang, the compiler transforms your program inside an Intermediate Representation (IR) long before emitting assembly instructions. It uses mathematical dataflow lattices to prove expressions constant at compile time, deletes unreachable computations via Dead Code Elimination (DCE), uses Type-Based Alias Analysis (TBAA) to prove pointers disjoint for SIMD vectorization, and reaches across `.o` translation unit boundaries during Link-Time Optimization (LTO) to inline hot functions and strip dead code.

In this lab, we implement a pure Python compiler optimization pass pipeline over SSA IR instructions. You will see firsthand how combining Sparse Conditional Constant Propagation (SCCP), Dead Code Elimination, TBAA aliasing checks, and Cross-TU ThinLTO collapses complex multi-file function call graphs down to a single constant machine instruction.

---

## 2. Python Concepts for Beginners

### A. Modeling Three-State Dataflow Lattices with `Enum`

Compiler optimizers track what they know about every variable using a three-state lattice (`TOP` = unvisited, `CONST` = known exact integer, `BOTTOM` = unknown runtime variable). Using `enum.Enum` keeps state transitions crystal clear:

```python
from enum import Enum

class LatticeState(Enum):
    TOP = "TOP"
    CONST = "CONST"
    BOTTOM = "BOTTOM"
```

### B. Fixed-Point Iterative Worklists (`while changed:`)

Dataflow passes repeat until no instruction changes state—known as reaching a **fixed point**:

```python
changed = True
while changed:
    changed = False
    for inst in instructions:
        new_val = evaluate(inst)
        if new_val != lattice[inst.ssa_id]:
            lattice[inst.ssa_id] = new_val
            changed = True
```

### C. Graph Reachability with Python `set` and Stacks

Link-Time Optimization deletes unused functions (`--gc-sections` / LTO dead symbol pruning) by walking the call graph via Depth-First Search (DFS) using a Python `list` as a stack and a `set` for visited names:

```python
reachable = set()
stack = ["main"]
while stack:
    fn_name = stack.pop()
    if fn_name not in reachable:
        reachable.add(fn_name)
        stack.extend(callees_of(fn_name))
```

---

## 3. Step-by-Step Code Walkthrough

1. **`IRInstruction` & `IRFunction`**:
   - Models Static Single Assignment (SSA) operations (`const`, `param`, `add`, `mul`, `call`, `ret`) where each instruction writes to a unique register name (`%sum`, `%out`).

2. **`IRPassPipeline.run_sccp()`**:
   - Executes iterative Sparse Conditional Constant Propagation, folding constant arithmetic (`10 + 32 -> 42`) and applying algebraic identities (`%x * 0 -> 0`) even when one operand (`%x`) is an unknown runtime parameter!

3. **`IRPassPipeline.run_dce()`**:
   - Starts from essential root instructions (`ret`, `branch_eq`, side-effecting calls) and traces backward through operand dependencies, purging every instruction whose result is no longer used.

4. **`IRPassPipeline.can_tbaa_hoist_load()`**:
   - Demonstrates `-fstrict-aliasing`: under `-O2`, pointers of distinct types (`float32*` vs `int32*`) cannot alias, allowing loads to be hoisted out of loops—whereas `char*` acts as an aliasing wildcard.

5. **`IRPassPipeline.run_thin_lto()`**:
   - Compares estimated inline cost against threshold/hotness across separate translation units (`main` calling `fast_magic`), inlines the callee body across files, strips unused functions (`legacy_unused_parser`), and unlocks post-LTO constant folding (`main() -> 1338`).

---

## 4. How to Run & Expected Output

Run the test script from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-82/compiler_ir_optimizer_and_lto_pass.py
```

### Expected Output

```text
=== Testing SCCP Constant Folding & Algebraic Simplification ===
  [PASS] SCCP folded constant tree and algebraic (x * 0 == 0) to 42.
  [PASS] DCE pruned 7 redundant SSA instructions leaving constant return 42.

=== Testing -O2/-O3 TBAA Strict Aliasing Analysis ===
  [PASS] TBAA strict aliasing rules (wildcard char* vs disjoint float32*/int32*) verified.

=== Testing Cross-TU ThinLTO Inlining & Dead Function Stripping ===
  [PASS] Cross-TU ThinLTO inlined fast_magic, folded main() to 1338, and stripped dead symbols.

ALL DAY 82 COMPILER OPTIMIZER & LTO TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `RuntimeError: dictionary changed size during iteration`
- **Cause**: Deleting dead functions directly from `module` while looping `for name in module:`.
- **Fix**: Compute `dead_funcs = set(module.keys()) - reachable` first, then iterate over `dead_funcs` to delete keys safely.

### B. `KeyError` on Missing SSA Operands
- **Cause**: Looking up an operand ID in `lattice[arg]` when an external parameter wasn't pre-populated.
- **Fix**: Use `.get(arg, LatticeValue(LatticeState.BOTTOM))` as a safe fallback.

### C. Infinite Loop in Worklist Algorithms
- **Cause**: Allowing a lattice state to move backwards from `BOTTOM` back to `CONST`, violating monotonicity.
- **Fix**: Guarantee lattice updates move strictly downwards (`TOP -> CONST -> BOTTOM`) so termination is mathematically assured.

---

## 6. Beginner Exercises & Challenges

1. **Strength Reduction Optimization (`-O1`/`-O2`)**:
   Extend `run_sccp` or add a peephole pass `run_strength_reduction()` that rewrites expensive integer multiplication by powers of 2 (`%x * 8`) into single-cycle bit-shift left operations (`shl %x, 3`).

2. **Cross-File Profile-Guided Hot Inlining (`-fprofile-use`)**:
   Increase `call_hotness = 10` on a 35-instruction function that would normally fail `-O2` threshold (`225`), verifying that PGO hotness weighting unlocks inlining only on hot call paths.

3. **Dead Branch Pruning (`branch_eq`)**:
   Add support for conditional branches whose condition resolves to `CONST` (`1` or `0`), deleting the unreachable basic block path and recalculating DCE!

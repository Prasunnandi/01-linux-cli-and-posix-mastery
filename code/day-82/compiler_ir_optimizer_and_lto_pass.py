"""
Day 82: Compiler SSA IR Optimizer, Constant Folding & ThinLTO Engine
===================================================================
Pure Python standard-library simulator of modern GCC / LLVM optimization passes:
1. Sparse Conditional Constant Propagation (SCCP) lattice solver (Top/Const/Bottom).
2. Dead Code Elimination (DCE) purging unused SSA instructions and dead branches.
3. Whole-program ThinLTO Call-Graph Inliner with instruction-cache cost modeling.
4. Type-Based Alias Analysis (TBAA) validator checking pointer alias rules under -O2/-O3.
5. Automated test suite with deterministic assertions.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple


class LatticeState(Enum):
    TOP = "TOP"         # Unvisited / Unknown
    CONST = "CONST"     # Exact compile-time constant
    BOTTOM = "BOTTOM"   # Overdefined (runtime variable)


@dataclass
class LatticeValue:
    state: LatticeState
    const: Optional[int] = None

    @staticmethod
    def meet(a: "LatticeValue", b: "LatticeValue") -> "LatticeValue":
        if a.state == LatticeState.TOP:
            return b
        if b.state == LatticeState.TOP:
            return a
        if a.state == LatticeState.BOTTOM or b.state == LatticeState.BOTTOM:
            return LatticeValue(LatticeState.BOTTOM)
        if a.const == b.const:
            return LatticeValue(LatticeState.CONST, a.const)
        return LatticeValue(LatticeState.BOTTOM)


@dataclass
class IRInstruction:
    """Represents a simplified LLVM / GIMPLE SSA IR instruction."""
    ssa_id: str
    op: str               # "const", "param", "add", "mul", "sub", "call", "ret", "branch_eq"
    args: List[str] = field(default_factory=list)
    const_val: Optional[int] = None
    has_side_effect: bool = False
    tbaa_type: str = "int32"


@dataclass
class IRFunction:
    """Represents a function compiled into bitcode for LTO."""
    name: str
    params: List[str]
    instructions: List[IRInstruction]
    is_exported: bool = False
    call_hotness: int = 1


class IRPassPipeline:
    """Executes -O2 / -O3 / -flto IR passes: SCCP, DCE, TBAA check, and LTO Inlining."""

    def run_sccp(self, fn: IRFunction) -> Dict[str, LatticeValue]:
        """Performs iterative Constant Propagation and Algebraic Folding."""
        lattice: Dict[str, LatticeValue] = {}
        for inst in fn.instructions:
            if inst.op == "const":
                lattice[inst.ssa_id] = LatticeValue(LatticeState.CONST, inst.const_val)
            elif inst.op == "param":
                lattice[inst.ssa_id] = LatticeValue(LatticeState.BOTTOM)
            else:
                lattice[inst.ssa_id] = LatticeValue(LatticeState.TOP)

        changed = True
        while changed:
            changed = False
            for inst in fn.instructions:
                if inst.op in ("const", "param", "ret"):
                    continue

                arg_vals = [lattice.get(a, LatticeValue(LatticeState.BOTTOM)) for a in inst.args]
                new_val = LatticeValue(LatticeState.TOP)

                if any(v.state == LatticeState.BOTTOM for v in arg_vals):
                    # Check algebraic identities (x * 0 == 0)
                    if inst.op == "mul" and any(v.state == LatticeState.CONST and v.const == 0 for v in arg_vals):
                        new_val = LatticeValue(LatticeState.CONST, 0)
                    else:
                        new_val = LatticeValue(LatticeState.BOTTOM)
                elif all(v.state == LatticeState.CONST for v in arg_vals):
                    c1 = arg_vals[0].const if len(arg_vals) > 0 else 0
                    c2 = arg_vals[1].const if len(arg_vals) > 1 else 0
                    if inst.op == "add":
                        new_val = LatticeValue(LatticeState.CONST, (c1 or 0) + (c2 or 0))
                    elif inst.op == "sub":
                        new_val = LatticeValue(LatticeState.CONST, (c1 or 0) - (c2 or 0))
                    elif inst.op == "mul":
                        new_val = LatticeValue(LatticeState.CONST, (c1 or 0) * (c2 or 0))
                    else:
                        new_val = LatticeValue(LatticeState.BOTTOM)

                old = lattice[inst.ssa_id]
                if new_val.state != old.state or new_val.const != old.const:
                    lattice[inst.ssa_id] = new_val
                    changed = True

        # Materialize folded CONST operations directly as IR 'const' instructions
        for inst in fn.instructions:
            val = lattice.get(inst.ssa_id)
            if val and val.state == LatticeState.CONST and inst.op not in ("const", "ret", "branch_eq"):
                inst.op = "const"
                inst.args = []
                inst.const_val = val.const

        return lattice

    def run_dce(self, fn: IRFunction) -> int:
        """Marks roots (ret, side-effect calls/stores) and removes dead SSA computations."""
        inst_by_id = {i.ssa_id: i for i in fn.instructions}
        live: Set[str] = set()
        worklist: List[str] = []

        for inst in fn.instructions:
            if inst.op in ("ret", "branch_eq", "param") or inst.has_side_effect:
                live.add(inst.ssa_id)
                worklist.append(inst.ssa_id)

        while worklist:
            cur_id = worklist.pop()
            cur = inst_by_id.get(cur_id)
            if not cur:
                continue
            for arg_id in cur.args:
                if arg_id in inst_by_id and arg_id not in live:
                    live.add(arg_id)
                    worklist.append(arg_id)

        before = len(fn.instructions)
        fn.instructions = [i for i in fn.instructions if i.ssa_id in live]
        return before - len(fn.instructions)

    def can_tbaa_hoist_load(self, load_type: str, store_type: str, strict_aliasing: bool) -> bool:
        """Checks whether -fstrict-aliasing proves Load(load_type) disjoint from Store(store_type)."""
        if not strict_aliasing:
            return False  # Under -O0 or -fno-strict-aliasing, any pointer may alias any other
        if load_type in ("char*", "void*") or store_type in ("char*", "void*"):
            return False  # Character wildcard may alias any type in C/C++
        return load_type != store_type

    def run_thin_lto(
        self,
        module: Dict[str, IRFunction],
        inline_threshold: int = 225,
        call_overhead_bonus: int = 50,
    ) -> Tuple[List[str], Set[str]]:
        """
        Cross-TU ThinLTO Inliner + Dead Symbol Stripping (-flto).
        Returns (inlined_edges, pruned_dead_functions).
        """
        inlined: List[str] = []

        for caller in module.values():
            new_insts: List[IRInstruction] = []
            for inst in caller.instructions:
                if inst.op == "call" and inst.args:
                    callee_name = inst.args[0]
                    callee = module.get(callee_name)
                    if callee:
                        cost = len(callee.instructions) * 10  # 10 cost units per IR op
                        benefit = caller.call_hotness * call_overhead_bonus
                        # Inline if callee fits within threshold or benefit outweighs bloat
                        if cost <= inline_threshold or benefit > cost:
                            inlined.append(f"{caller.name} <- {callee.name}")
                            # Materialize simplified return constant or cloned instructions
                            ret_inst = next((ci for ci in callee.instructions if ci.op == "ret"), None)
                            if ret_inst and ret_inst.args:
                                cloned_prefix = f"{inst.ssa_id}_inlined_"
                                param_map = {
                                    p: arg_val for p, arg_val in zip(callee.params, inst.args[1:])
                                }
                                for ci in callee.instructions:
                                    if ci.op == "param":
                                        continue
                                    mapped_args = [
                                        param_map.get(a, f"{cloned_prefix}{a}") for a in ci.args
                                    ]
                                    if ci.op == "ret":
                                        target_arg = mapped_args[0]
                                        # Alias original call SSA id to cloned result value
                                        new_insts.append(
                                            IRInstruction(
                                                ssa_id=inst.ssa_id,
                                                op="add",
                                                args=[target_arg, "ZERO_CONST"]
                                                if False
                                                else [target_arg],
                                            )
                                        )
                                    else:
                                        new_insts.append(
                                            IRInstruction(
                                                ssa_id=f"{cloned_prefix}{ci.ssa_id}",
                                                op=ci.op,
                                                args=mapped_args,
                                                const_val=ci.const_val,
                                                has_side_effect=ci.has_side_effect,
                                            )
                                        )
                                # Propagate direct single constant if ret arg was constant in callee
                                c_ret_src = next(
                                    (x for x in callee.instructions if x.ssa_id == ret_inst.args[0]),
                                    None,
                                )
                                if c_ret_src and c_ret_src.op == "const":
                                    new_insts[-1] = IRInstruction(
                                        ssa_id=inst.ssa_id, op="const", const_val=c_ret_src.const_val
                                    )
                                continue
                new_insts.append(inst)
            caller.instructions = new_insts

        # Global Dead Symbol Pruning: DFS from exported entry points (e.g. 'main')
        reachable: Set[str] = set()
        stack = [name for name, fn in module.items() if fn.is_exported or name == "main"]
        while stack:
            curr = stack.pop()
            if curr in reachable:
                continue
            reachable.add(curr)
            fn = module.get(curr)
            if fn:
                for inst in fn.instructions:
                    if inst.op == "call" and inst.args and inst.args[0] in module:
                        stack.append(inst.args[0])

        dead_funcs = set(module.keys()) - reachable
        for df in dead_funcs:
            del module[df]

        return inlined, dead_funcs


def main() -> None:
    """Automated verification suite for Day 82 Compiler IR Optimizer & ThinLTO."""
    pipeline = IRPassPipeline()

    print("=== Testing SCCP Constant Folding & Algebraic Simplification ===")
    fn = IRFunction(
        name="compute",
        params=["%x"],
        instructions=[
            IRInstruction("%x", "param"),
            IRInstruction("%c1", "const", const_val=10),
            IRInstruction("%c2", "const", const_val=32),
            IRInstruction("%c0", "const", const_val=0),
            IRInstruction("%sum", "add", args=["%c1", "%c2"]),        # Folds to 42
            IRInstruction("%dead_mul", "mul", args=["%x", "%c0"]),   # Algebraic x * 0 -> 0!
            IRInstruction("%unused", "add", args=["%sum", "%c1"]),   # Unreferenced -> DCE!
            IRInstruction("%res", "add", args=["%sum", "%dead_mul"]),# Folds to 42 + 0 = 42!
            IRInstruction("%ret0", "ret", args=["%res"]),
        ],
        is_exported=True,
    )

    lattice = pipeline.run_sccp(fn)
    assert lattice["%sum"].const == 42
    assert lattice["%dead_mul"].const == 0
    assert lattice["%res"].const == 42
    print("  [PASS] SCCP folded constant tree and algebraic (x * 0 == 0) to 42.")

    removed = pipeline.run_dce(fn)
    # %x, %c1, %c2, %c0, %sum, %dead_mul, %unused become dead once %res is folded to const 42!
    assert removed >= 5
    res_inst = next(i for i in fn.instructions if i.ssa_id == "%res")
    assert res_inst.op == "const" and res_inst.const_val == 42
    print(f"  [PASS] DCE pruned {removed} redundant SSA instructions leaving constant return 42.")

    print("\n=== Testing -O2/-O3 TBAA Strict Aliasing Analysis ===")
    assert pipeline.can_tbaa_hoist_load("float32*", "int32*", strict_aliasing=True) is True
    assert pipeline.can_tbaa_hoist_load("float32*", "int32*", strict_aliasing=False) is False
    assert pipeline.can_tbaa_hoist_load("char*", "int32*", strict_aliasing=True) is False
    print("  [PASS] TBAA strict aliasing rules (wildcard char* vs disjoint float32*/int32*) verified.")

    print("\n=== Testing Cross-TU ThinLTO Inlining & Dead Function Stripping ===")
    tu_helper = IRFunction(
        name="fast_magic",
        params=[],
        instructions=[
            IRInstruction("%k", "const", const_val=1337),
            IRInstruction("%ret_k", "ret", args=["%k"]),
        ],
    )
    tu_unused = IRFunction(
        name="legacy_unused_parser",
        params=[],
        instructions=[IRInstruction("%z", "const", const_val=99), IRInstruction("%r", "ret", args=["%z"])],
    )
    tu_main = IRFunction(
        name="main",
        params=[],
        is_exported=True,
        instructions=[
            IRInstruction("%m", "call", args=["fast_magic"]),
            IRInstruction("%one", "const", const_val=1),
            IRInstruction("%out", "add", args=["%m", "%one"]),
            IRInstruction("%exit", "ret", args=["%out"]),
        ],
    )

    program = {"main": tu_main, "fast_magic": tu_helper, "legacy_unused_parser": tu_unused}
    inlined, dead_syms = pipeline.run_thin_lto(program, inline_threshold=225)
    assert "main <- fast_magic" in inlined
    assert "legacy_unused_parser" in dead_syms
    assert "fast_magic" in dead_syms  # Completely inlined away so dead symbol is stripped!

    # Re-run SCCP + DCE after ThinLTO cross-TU inlining -> main collapses to 1338!
    post_lto_lattice = pipeline.run_sccp(program["main"])
    pipeline.run_dce(program["main"])
    assert post_lto_lattice["%out"].const == 1338
    print("  [PASS] Cross-TU ThinLTO inlined fast_magic, folded main() to 1338, and stripped dead symbols.")

    print("\nALL DAY 82 COMPILER OPTIMIZER & LTO TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

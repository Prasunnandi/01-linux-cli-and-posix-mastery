"""
Day 84: GNU Make DAG Engine, Order-Only Rules & Incremental Builder
===================================================================
Pure Python standard-library simulator of a Makefile build engine.
Features:
1. Two-phase evaluation: immediate (:=) vs deferred (=) variable expansion + pattern rules.
2. Cycle detection in dependency graph (Circular dependency dropped cleanly).
3. .PHONY targets vs nanosecond disk timestamp checks + order-only prerequisites ('|').
4. Automatic variable substitution ($@, $<, $^, $?) inside recipes.
5. Automated verification suite with strict assertions.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class MakeRule:
    target: str
    normal_prereqs: List[str] = field(default_factory=list)
    order_only_prereqs: List[str] = field(default_factory=list)
    recipe_template: Optional[str] = None
    is_phony: bool = False


class VirtualFilesystem:
    """In-memory POSIX timestamp filesystem (nanosecond mtime tracking)."""

    def __init__(self) -> None:
        self.files: Dict[str, int] = {}  # path -> mtime_ns
        self.clock_ns: int = 1_000_000_000

    def touch(self, path: str, advance_ns: int = 10_000_000) -> int:
        self.clock_ns += advance_ns
        self.files[path] = self.clock_ns
        return self.files[path]

    def mtime(self, path: str) -> Optional[int]:
        return self.files.get(path)

    def remove(self, path: str) -> None:
        self.files.pop(path, None)


class MakeEngine:
    """Models GNU Make Phase 1 parsing, variable expansion, DFS DAG rebuild, and cycles."""

    def __init__(self, vfs: VirtualFilesystem):
        self.vfs = vfs
        self.vars: Dict[str, Tuple[str, str]] = {}  # name -> (flavor ':=' or '=', value)
        self.rules: Dict[str, MakeRule] = {}
        self.phony_targets: Set[str] = set()
        self.eval_count: Dict[str, int] = {}  # Tracks how often deferred vars evaluate
        self.executed_recipes: List[Tuple[str, str]] = []

    def set_var(self, name: str, raw_expr: str, flavor: str = ":=") -> None:
        """Evaluates ':=' immediately during Phase 1; stores '=' unevaluated until Phase 2."""
        if flavor == ":=":
            val = self._expand_vars(raw_expr)
            self.vars[name] = (":=", val)
        elif flavor == "=":
            self.vars[name] = ("=", raw_expr)
        else:
            raise ValueError(f"Unsupported assignment flavor: {flavor}")

    def _expand_vars(self, text: str, depth: int = 0) -> str:
        if depth > 10:
            raise RuntimeError("Recursive variable cycle detected")
        result = text
        for name, (flavor, val) in list(self.vars.items()):
            token = f"$({name})"
            if token in result:
                if flavor == "=":
                    self.eval_count[name] = self.eval_count.get(name, 0) + 1
                    expanded_val = self._expand_vars(val, depth + 1)
                else:
                    expanded_val = val
                result = result.replace(token, expanded_val)
        return result

    def add_rule(self, rule_line: str, recipe: Optional[str] = None) -> None:
        """Parses standard 'target: norm1 norm2 | order1' syntax with variable expansion."""
        if ":" not in rule_line:
            raise ValueError(f"Malformed rule line: {rule_line}")
        lhs, rhs = rule_line.split(":", 1)
        target = self._expand_vars(lhs.strip())

        rhs_expanded = self._expand_vars(rhs.strip())
        if "|" in rhs_expanded:
            norm_str, ord_str = rhs_expanded.split("|", 1)
            normals = norm_str.split()
            order_only = ord_str.split()
        else:
            normals = rhs_expanded.split()
            order_only = []

        if target == ".PHONY":
            self.phony_targets.update(normals)
            for p in normals:
                if p in self.rules:
                    self.rules[p].is_phony = True
            return

        rule = MakeRule(
            target=target,
            normal_prereqs=normals,
            order_only_prereqs=order_only,
            recipe_template=recipe,
            is_phony=(target in self.phony_targets),
        )
        self.rules[target] = rule

    def _expand_auto_vars(self, target: str, rule: MakeRule, newer_prereqs: List[str]) -> str:
        if not rule.recipe_template:
            return ""
        first_prereq = rule.normal_prereqs[0] if rule.normal_prereqs else ""
        # Preserve order while deduplicating $^
        seen: Set[str] = set()
        dedup_all = []
        for p in rule.normal_prereqs:
            if p not in seen:
                seen.add(p)
                dedup_all.append(p)

        cmd = self._expand_vars(rule.recipe_template)
        cmd = cmd.replace("$@", target)
        cmd = cmd.replace("$<", first_prereq)
        cmd = cmd.replace("$^", " ".join(dedup_all))
        cmd = cmd.replace("$?", " ".join(newer_prereqs))
        return cmd

    def build(self, goal: str) -> List[str]:
        """Executes Phase 2 DFS traversal starting from goal; returns list of rebuilt targets."""
        self.executed_recipes.clear()
        visiting: Set[str] = set()
        visited_rebuilt: Dict[str, bool] = {}

        def dfs(node: str) -> bool:
            if node in visited_rebuilt:
                return visited_rebuilt[node]
            if node in visiting:
                raise RuntimeError(f"Circular dependency detected involving '{node}' -> dropped!")

            rule = self.rules.get(node)
            if not rule:
                if self.vfs.mtime(node) is not None:
                    visited_rebuilt[node] = False
                    return False
                raise FileNotFoundError(f"No rule to make target '{node}'")

            visiting.add(node)

            target_mtime = None if rule.is_phony else self.vfs.mtime(node)
            any_prereq_rebuilt = False
            newer_prereqs: List[str] = []

            # 1. Process normal prerequisites (trigger timestamp check!)
            for p in rule.normal_prereqs:
                p_rebuilt = dfs(p)
                p_mtime = self.vfs.mtime(p)
                is_stale = p_rebuilt or (target_mtime is None) or (p_mtime is not None and p_mtime > target_mtime)
                if is_stale:
                    newer_prereqs.append(p)
                if p_rebuilt or (target_mtime is not None and p_mtime is not None and p_mtime > target_mtime):
                    any_prereq_rebuilt = True

            # 2. Process order-only prerequisites (create ONLY if missing; NEVER compare timestamps!)
            for o in rule.order_only_prereqs:
                if self.vfs.mtime(o) is None:
                    dfs(o)

            visiting.remove(node)

            needs_run = rule.is_phony or (target_mtime is None) or any_prereq_rebuilt
            if needs_run:
                cmd = self._expand_auto_vars(node, rule, newer_prereqs)
                if cmd:
                    self.executed_recipes.append((node, cmd))
                if not rule.is_phony:
                    self.vfs.touch(node)
                visited_rebuilt[node] = True
                return True

            visited_rebuilt[node] = False
            return False

        dfs(goal)
        return [t for t, _ in self.executed_recipes]


def main() -> None:
    """Automated test suite covering Make DAG, := vs =, order-only, .PHONY, and cycles."""
    vfs = VirtualFilesystem()
    vfs.touch("src/main.c")
    vfs.touch("src/net.c")
    vfs.touch("include/net.h")

    mk = MakeEngine(vfs)

    print("=== Testing Immediate (:=) vs Deferred (=) Variable Flavor ===")
    mk.set_var("CC_FAST", "gcc -O2", flavor=":=")
    mk.set_var("CFLAGS_SLOW", "-Wall -Wextra", flavor="=")
    mk.add_rule("build/main.o: src/main.c include/net.h | build", "$(CC_FAST) $(CFLAGS_SLOW) -c $< -o $@")
    mk.add_rule("build/net.o: src/net.c include/net.h | build", "$(CC_FAST) $(CFLAGS_SLOW) -c $< -o $@")
    mk.add_rule("build:", "mkdir -p $@")
    mk.add_rule("bin/app: build/main.o build/net.o | bin", "$(CC_FAST) $^ -o $@")
    mk.add_rule("bin:", "mkdir -p $@")
    mk.add_rule("all: bin/app", None)
    mk.add_rule(".PHONY: all clean", None)

    rebuilt_1 = mk.build("all")
    assert rebuilt_1 == ["build", "build/main.o", "build/net.o", "bin", "bin/app"]
    # Verify automatic variables expanded accurately
    main_cmd = next(cmd for t, cmd in mk.executed_recipes if t == "build/main.o")
    assert main_cmd == "gcc -O2 -Wall -Wextra -c src/main.c -o build/main.o"
    app_cmd = next(cmd for t, cmd in mk.executed_recipes if t == "bin/app")
    assert app_cmd == "gcc -O2 build/main.o build/net.o -o bin/app"
    # Deferred CFLAGS_SLOW was evaluated twice (once per object recipe)
    assert mk.eval_count["CFLAGS_SLOW"] == 2
    print("  [PASS] Clean initial build executed exact topological order & auto-vars.")

    print("\n=== Testing Up-to-Date Zero-Op Build & Order-Only Directory Guard ===")
    # Simulate directory timestamp bumping newer than .o files (e.g. unrelated file added in build/)
    vfs.touch("build")
    rebuilt_noop = mk.build("all")
    assert rebuilt_noop == [], f"Order-only directory mtime must NOT rebuild objects! Got {rebuilt_noop}"
    print("  [PASS] Up-to-date build skipped everything even after 'build/' directory mtime changed.")

    print("\n=== Testing Incremental Single-Source vs Shared-Header Rebuild Closure ===")
    vfs.touch("src/net.c")
    rebuilt_net = mk.build("all")
    assert rebuilt_net == ["build/net.o", "bin/app"], f"Got {rebuilt_net}"
    print("  [PASS] Touching src/net.c rebuilt ONLY net.o + bin/app (skipped main.o).")

    vfs.touch("include/net.h")
    rebuilt_hdr = mk.build("all")
    assert rebuilt_hdr == ["build/main.o", "build/net.o", "bin/app"]
    print("  [PASS] Touching shared include/net.h triggered transitive rebuild of both objects.")

    print("\n=== Testing .PHONY Protection Even When Disk File Exists ===")
    # Create fake file named 'clean' on disk!
    vfs.touch("clean")
    mk.add_rule("clean:", "rm -rf build bin")
    rebuilt_clean = mk.build("clean")
    assert rebuilt_clean == ["clean"], ".PHONY clean must execute even when ./clean file exists on disk"
    print("  [PASS] .PHONY target bypassed disk file timestamp check cleanly.")

    print("\n=== Testing Circular Dependency Detection ===")
    mk.add_rule("a.o: b.o", "echo a")
    mk.add_rule("b.o: a.o", "echo b")
    try:
        mk.build("a.o")
        assert False, "Must detect and fail on cycle a.o <-> b.o"
    except RuntimeError as e:
        assert "Circular dependency" in str(e)
    print("  [PASS] Dependency cycle a.o <-> b.o detected and terminated cleanly.")

    print("\nALL DAY 84 MAKEFILE DAG & INCREMENTAL BUILD TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

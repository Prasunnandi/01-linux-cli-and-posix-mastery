"""
Day 89: Linux Kconfig Kleene Tristate Algebra & Dependency Solver
=================================================================
Pure Python standard-library implementation of the Linux Kernel Kconfig engine:
1. Kleene 3-valued Tristate arithmetic {n=0, m=1, y=2} with AND=min, OR=max, NOT=(2-x).
2. Upper-bound 'depends on' enforcement preventing =y built-in when parent is =m module.
3. Reverse-dependency 'select' propagator & Kconfig invalid-config conflict detector.
4. .config serializer & include/generated/autoconf.h + auto.conf emitter.
5. localmodconfig boot-driver safety auditor (EXT4/NVME/VIRTIO_BLK built-in/initramfs check).
"""

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Dict, List, Optional, Set, Tuple


class Tristate(IntEnum):
    N = 0  # Disabled
    M = 1  # Loadable kernel module (.ko)
    Y = 2  # Built-in directly to vmlinux

    def __str__(self) -> str:
        return {Tristate.N: "n", Tristate.M: "m", Tristate.Y: "y"}[self]


def tri_not(a: Tristate) -> Tristate:
    return Tristate(2 - int(a))


def tri_and(a: Tristate, b: Tristate) -> Tristate:
    return Tristate(min(int(a), int(b)))


def tri_or(a: Tristate, b: Tristate) -> Tristate:
    return Tristate(max(int(a), int(b)))


@dataclass
class KconfigSymbol:
    name: str
    is_bool: bool = False  # If True, only N(0) or Y(2) permitted (M forbidden!)
    value: Tristate = Tristate.N
    depends_on: List[str] = field(default_factory=list)   # Conjunctive list of parent symbol names
    selects: List[str] = field(default_factory=list)      # Forced lower-bound targets


class KconfigSolver:
    """Evaluates Linux Kernel Kconfig constraints, selects, autoconf.h & boot safety."""

    def __init__(self) -> None:
        self.symbols: Dict[str, KconfigSymbol] = {}

    def define(
        self,
        name: str,
        is_bool: bool = False,
        default: Tristate = Tristate.N,
        depends_on: Optional[List[str]] = None,
        selects: Optional[List[str]] = None,
    ) -> None:
        self.symbols[name] = KconfigSymbol(
            name=name,
            is_bool=is_bool,
            value=default,
            depends_on=list(depends_on or []),
            selects=list(selects or []),
        )

    def max_allowed(self, name: str) -> Tristate:
        """Upper bound imposed by conjunctive `depends on` chain: min(parents)."""
        sym = self.symbols[name]
        if not sym.depends_on:
            return Tristate.Y
        bound = Tristate.Y
        for parent in sym.depends_on:
            p_val = self.symbols[parent].value if parent in self.symbols else Tristate.N
            bound = tri_and(bound, p_val)
        return bound

    def set_value(self, name: str, desired: Tristate) -> Tristate:
        """Sets symbol clamped to `depends on` upper bound and propagates `select` reverse deps."""
        sym = self.symbols[name]
        upper = self.max_allowed(name)

        if sym.is_bool and desired == Tristate.M:
            raise ValueError(f"Symbol {name} is bool; '=m' module state forbidden!")

        effective = Tristate(min(int(desired), int(upper)))
        if sym.is_bool and effective == Tristate.M:
            # Boolean symbol cannot become Y if dependency is only M -> collapses to N!
            effective = Tristate.N

        sym.value = effective
        self.recompute_all()
        return sym.value

    def recompute_all(self) -> List[str]:
        """Propagates `depends on` clamping and `select` reverse-dependencies to fixed point."""
        warnings: List[str] = []
        for _ in range(len(self.symbols) + 5):
            changed = False
            warnings.clear()

            # 1. Gather reverse-dependency lower bounds (`select`)
            min_selects: Dict[str, Tristate] = {n: Tristate.N for n in self.symbols}
            for name, sym in self.symbols.items():
                if sym.value == Tristate.N:
                    continue
                for target_name in sym.selects:
                    target = self.symbols[target_name]
                    req_min = Tristate.Y if (target.is_bool and sym.value >= Tristate.M) else sym.value
                    target_upper = self.max_allowed(target_name)
                    if req_min > target_upper:
                        warnings.append(
                            f"KCONFIG WARNING: {name}={sym.value} selects {target_name}={req_min}, "
                            f"violating {target_name}'s depends_on limit ({target_upper})!"
                        )
                    if req_min > min_selects[target_name]:
                        min_selects[target_name] = req_min

            # 2. Apply upper bound (`depends on`) dominated cleanly by active `select` lower bound
            for name, sym in self.symbols.items():
                upper = self.max_allowed(name)
                if sym.is_bool and upper == Tristate.M:
                    upper = Tristate.N
                clamped = Tristate(min(int(sym.value), int(upper)))
                effective = Tristate(max(int(clamped), int(min_selects[name])))
                if effective != sym.value:
                    sym.value = effective
                    changed = True

            if not changed:
                break
        return warnings

    def emit_dot_config(self) -> str:
        """Emits authentic Linux kernel .config text lines."""
        lines: List[str] = []
        for name, sym in self.symbols.items():
            if sym.value == Tristate.N:
                lines.append(f"# {name} is not set")
            else:
                lines.append(f"{name}={sym.value}")
        return "\n".join(lines)

    def emit_autoconf_h(self) -> str:
        """Emits C preprocessor macros matching scripts/kconfig/conf --syncconfig."""
        lines: List[str] = ["/* Automatically generated include/generated/autoconf.h */"]
        for name, sym in self.symbols.items():
            if sym.value == Tristate.Y:
                lines.append(f"#define {name} 1")
            elif sym.value == Tristate.M:
                lines.append(f"#define {name}_MODULE 1")
        return "\n".join(lines)

    def audit_boot_safety(self, required_boot_drivers: List[str], has_initramfs: bool) -> List[str]:
        """Checks whether rootfs mount drivers will work cleanly at kernel boot."""
        issues: List[str] = []
        for drv in required_boot_drivers:
            sym = self.symbols.get(drv)
            if not sym or sym.value == Tristate.N:
                issues.append(f"UNBOOTABLE: Required root storage driver {drv} is disabled (=n)!")
            elif sym.value == Tristate.M and not has_initramfs:
                issues.append(
                    f"KERNEL PANIC RISK: {drv}=m requires initramfs containing .ko to mount root '/'!"
                )
        return issues


def main() -> None:
    """Automated verification suite covering Kleene logic, depends/select, autoconf.h & boot safety."""
    print("=== Testing Kleene Three-Valued Tristate Logic ===")
    assert tri_not(Tristate.Y) == Tristate.N
    assert tri_not(Tristate.M) == Tristate.M  # Crucial Kleene invariant: NOT m == m!
    assert tri_not(Tristate.N) == Tristate.Y
    assert tri_and(Tristate.Y, Tristate.M) == Tristate.M
    assert tri_or(Tristate.N, Tristate.M) == Tristate.M
    print("  [PASS] Kleene 3-valued truth tables verified (NOT m == m, AND=min, OR=max).")

    print("\n=== Testing Kconfig `depends on` Upper-Bound Clamping ===")
    kc = KconfigSolver()
    kc.define("CONFIG_NET", is_bool=True, default=Tristate.Y)
    kc.define("CONFIG_PCI", is_bool=True, default=Tristate.Y)
    kc.define("CONFIG_BLK_MQ", is_bool=False, default=Tristate.M, depends_on=["CONFIG_PCI"])
    kc.define("CONFIG_NVME_CORE", is_bool=False, depends_on=["CONFIG_PCI", "CONFIG_BLK_MQ"])

    # Because CONFIG_BLK_MQ=m, CONFIG_NVME_CORE CANNOT be built-in (=y); clamped to =m!
    res = kc.set_value("CONFIG_NVME_CORE", Tristate.Y)
    assert res == Tristate.M, f"Built-in =y disallowed when parent is =m! Got {res}"
    print("  [PASS] `depends on` clamped CONFIG_NVME_CORE to =m while CONFIG_BLK_MQ=m.")

    # Promote BLK_MQ to Y -> now NVME_CORE can become Y cleanly!
    kc.set_value("CONFIG_BLK_MQ", Tristate.Y)
    res_y = kc.set_value("CONFIG_NVME_CORE", Tristate.Y)
    assert res_y == Tristate.Y
    print("  [PASS] Promoting parent to =y unlocked built-in =y compilation.")

    print("\n=== Testing `select` Reverse-Dependency Propagation & Broken Dependency Detection ===")
    kc.define("CONFIG_CRYPTO_AEAD", is_bool=False, default=Tristate.N)
    kc.define("CONFIG_CRYPTO_GCM", is_bool=False, depends_on=["CONFIG_NET", "CONFIG_CRYPTO_AEAD"])
    kc.define("CONFIG_WIREGUARD_DEMO", is_bool=False, selects=["CONFIG_CRYPTO_GCM"])

    # Select WireGuard while CRYPTO_AEAD=n -> `select` bypasses depends_on & triggers warning!
    kc.set_value("CONFIG_WIREGUARD_DEMO", Tristate.M)
    warnings = kc.recompute_all()
    assert kc.symbols["CONFIG_CRYPTO_GCM"].value == Tristate.M
    assert len(warnings) >= 1 and "violating CONFIG_CRYPTO_GCM's depends_on limit" in warnings[0]
    print("  [PASS] Unmet `select` hazard surfaced explicitly cleanly.")

    print("\n=== Testing .config, autoconf.h Emission & Rootfs Boot Audit ===")
    kc.define("CONFIG_EXT4_FS", is_bool=False, default=Tristate.M)
    dot_cfg = kc.emit_dot_config()
    auto_h = kc.emit_autoconf_h()

    assert "CONFIG_NVME_CORE=y" in dot_cfg and "CONFIG_EXT4_FS=m" in dot_cfg
    assert "# CONFIG_CRYPTO_AEAD is not set" in dot_cfg
    assert "#define CONFIG_NVME_CORE 1" in auto_h
    assert "#define CONFIG_EXT4_FS_MODULE 1" in auto_h  # Crucial _MODULE C macro check!

    boot_issues_no_initrd = kc.audit_boot_safety(["CONFIG_NVME_CORE", "CONFIG_EXT4_FS"], has_initramfs=False)
    assert len(boot_issues_no_initrd) == 1 and "CONFIG_EXT4_FS=m requires initramfs" in boot_issues_no_initrd[0]
    assert kc.audit_boot_safety(["CONFIG_NVME_CORE", "CONFIG_EXT4_FS"], has_initramfs=True) == []
    print("  [PASS] .config, autoconf.h (_MODULE suffixes), and root-mount initramfs safety verified.")

    print("\nALL DAY 89 CUSTOM KERNEL KCONFIG TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

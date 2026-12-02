"""
Day 88: Cross-Compilation Sysroot Quarantine, ARM64 ELF Validator & ABI Auditor
==============================================================================
Pure Python standard-library engine simulating x86_64 -> ARM64 cross-compilation:
1. Build/Host/Target triple classification (Native vs Cross vs Canadian Cross).
2. Strict Sysroot Path Quarantine blocking host '/usr/include' or '/usr/lib' leakage.
3. Binary ELF64 target verifier asserting EM_AARCH64 (183) + PT_INTERP ld-linux-aarch64.so.1.
4. Linux binfmt_misc magic/mask matcher dispatching ARM64 binaries to qemu-aarch64-static.
5. Portable C ABI analyzer catching unsigned-char EOF traps & un-fenced memory ordering.
"""

from dataclasses import dataclass, field
from enum import Enum
import re
import struct
from typing import Dict, List, Optional, Tuple


ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
EM_X86_64 = 62
EM_AARCH64 = 183
EM_RISCV = 243


class BuildTopology(Enum):
    NATIVE = "NATIVE"
    CROSS = "CROSS"
    CANADIAN_CROSS = "CANADIAN_CROSS"


def classify_cross_triple(build_t: str, host_t: str, target_t: Optional[str] = None) -> BuildTopology:
    """Classifies GNU autotools build/host/target triple architecture."""
    tgt = target_t or host_t
    if build_t == host_t == tgt:
        return BuildTopology.NATIVE
    if build_t != host_t and host_t == tgt:
        return BuildTopology.CROSS
    return BuildTopology.CANADIAN_CROSS


@dataclass
class SysrootConfig:
    target_triple: str
    sysroot_path: str
    search_include_dirs: List[str] = field(default_factory=list)
    search_lib_dirs: List[str] = field(default_factory=list)

    def audit_contamination(self) -> List[str]:
        """Detects fatal host header/library path leaks inside cross-build flags."""
        violations: List[str] = []
        forbidden_host_roots = ("/usr/include", "/usr/local/include", "/lib/x86_64", "/usr/lib/x86_64")

        for inc in self.search_include_dirs:
            if not inc.startswith(self.sysroot_path) and any(inc.startswith(f) for f in forbidden_host_roots):
                violations.append(f"HOST HEADER LEAK: '{inc}' bypasses sysroot '{self.sysroot_path}'")

        for lib in self.search_lib_dirs:
            if not lib.startswith(self.sysroot_path) and any(lib.startswith(f) for f in forbidden_host_roots):
                violations.append(f"HOST LIBRARY LEAK: '{lib}' bypasses sysroot '{self.sysroot_path}'")

        return violations


class CrossELFValidator:
    """Packs and verifies ELF64 cross-compiled target machine headers and binfmt_misc rules."""

    ARCH_NAMES = {
        EM_X86_64: "x86_64",
        EM_AARCH64: "aarch64",
        EM_RISCV: "riscv64",
    }

    @staticmethod
    def build_elf64_ehdr(e_machine: int, e_type: int = 3) -> bytes:
        e_ident = ELF_MAGIC + bytes([ELFCLASS64, ELFDATA2LSB, 1]) + (b"\x00" * 9)
        return struct.pack(
            "<16sHHIQQQIHHHHHH",
            e_ident, e_type, e_machine, 1,
            0x400500, 64, 0, 0,
            64, 56, 1, 64, 0, 0,
        )

    @classmethod
    def validate_target_binary(cls, elf_bytes: bytes, expected_machine: int, pt_interp: str) -> Tuple[bool, str]:
        if len(elf_bytes) < 64 or elf_bytes[:4] != ELF_MAGIC:
            return False, "Not a valid ELF binary"
        ei_class = elf_bytes[4]
        e_type, e_machine = struct.unpack_from("<HH", elf_bytes, 16)

        if ei_class != ELFCLASS64:
            return False, f"Expected 64-bit ELFCLASS64, got {ei_class}"
        if e_machine != expected_machine:
            actual = cls.ARCH_NAMES.get(e_machine, str(e_machine))
            exp = cls.ARCH_NAMES.get(expected_machine, str(expected_machine))
            return False, f"Architecture mismatch: expected {exp} ({expected_machine}), got {actual} ({e_machine})"
        if expected_machine == EM_AARCH64 and "aarch64" not in pt_interp:
            return False, f"Wrong dynamic interpreter '{pt_interp}' for AArch64 target"

        return True, f"Verified ELF64 {cls.ARCH_NAMES.get(e_machine)} with interp={pt_interp}"


class BinfmtMiscMatcher:
    """Models Linux kernel /proc/sys/fs/binfmt_misc magic + mask byte matching."""

    def __init__(self, name: str, magic: bytes, mask: bytes, interpreter: str):
        assert len(magic) == len(mask)
        self.name = name
        self.magic = magic
        self.mask = mask
        self.interpreter = interpreter

    def matches(self, file_prefix: bytes) -> bool:
        if len(file_prefix) < len(self.magic):
            return False
        for b, m, exp in zip(file_prefix, self.mask, self.magic):
            if (b & m) != (exp & m):
                return False
        return True


def audit_c_portability(c_source: str) -> List[str]:
    """Static scanner catching plain-char EOF comparison traps and un-fenced volatile flags."""
    issues: List[str] = []
    # Pattern 1: storing getchar / fgetc / getopt into unqualified 'char' and comparing to EOF/-1
    if re.search(r"\bchar\s+(\w+)\s*;.*\1\s*=\s*(?:getopt|fgetc|getchar)\b", c_source, re.DOTALL):
        issues.append("ARM64 UNSIGNED-CHAR TRAP: storing fgetc/getopt in plain 'char' fails != EOF (-1)")
    # Pattern 2: volatile spin/ready flags without C11 stdatomic barriers
    if re.search(r"\bvolatile\s+(?:int|bool|uint\d+_t)\s+\w+", c_source) and "stdatomic.h" not in c_source:
        issues.append("ARM64 WEAK MEMORY ORDER RISK: 'volatile' lacks hardware DMB/STLR barriers")
    return issues


def main() -> None:
    """Automated test suite covering Triples, Sysroot Audits, EM_AARCH64, binfmt_misc & C ABI checks."""
    print("=== Testing Cross-Build Triple Classification ===")
    assert classify_cross_triple("x86_64-pc-linux-gnu", "x86_64-pc-linux-gnu") == BuildTopology.NATIVE
    assert classify_cross_triple("x86_64-pc-linux-gnu", "aarch64-linux-gnu") == BuildTopology.CROSS
    assert classify_cross_triple("x86_64-pc-linux-gnu", "aarch64-linux-gnu", "riscv64-linux-gnu") == BuildTopology.CANADIAN_CROSS
    print("  [PASS] Native, Cross, and Canadian Cross topologies classified accurately.")

    print("\n=== Testing Sysroot Contamination Quarantine ===")
    leaky_sysroot = SysrootConfig(
        target_triple="aarch64-linux-gnu",
        sysroot_path="/opt/arm64-sysroot",
        search_include_dirs=["/opt/arm64-sysroot/usr/include", "/usr/include"],
        search_lib_dirs=["/opt/arm64-sysroot/usr/lib/aarch64-linux-gnu"],
    )
    leaks = leaky_sysroot.audit_contamination()
    assert len(leaks) == 1 and "HOST HEADER LEAK" in leaks[0]

    clean_sysroot = SysrootConfig(
        target_triple="aarch64-linux-gnu",
        sysroot_path="/opt/arm64-sysroot",
        search_include_dirs=["/opt/arm64-sysroot/usr/include"],
        search_lib_dirs=["/opt/arm64-sysroot/usr/lib/aarch64-linux-gnu"],
    )
    assert clean_sysroot.audit_contamination() == []
    print("  [PASS] Host /usr/include leak rejected; isolated --sysroot verified.")

    print("\n=== Testing ELF64 EM_AARCH64 Header & binfmt_misc Matching ===")
    arm64_ehdr = CrossELFValidator.build_elf64_ehdr(EM_AARCH64)
    x86_ehdr = CrossELFValidator.build_elf64_ehdr(EM_X86_64)

    ok_arm, msg = CrossELFValidator.validate_target_binary(arm64_ehdr, EM_AARCH64, "/lib/ld-linux-aarch64.so.1")
    assert ok_arm, msg
    bad_arch, msg_bad = CrossELFValidator.validate_target_binary(x86_ehdr, EM_AARCH64, "/lib/ld-linux-aarch64.so.1")
    assert not bad_arch and "Architecture mismatch" in msg_bad

    # Construct authentic Linux binfmt_misc 20-byte magic/mask for little-endian AArch64 ELF (offset 18 = 0xB7 0x00)
    magic = bytearray(20)
    mask = bytearray(20)
    magic[0:5] = b"\x7fELF\x02"
    mask[0:5] = b"\xff\xff\xff\xff\xff"
    magic[18:20] = b"\xb7\x00"  # EM_AARCH64 = 183 = 0x00B7 LE
    mask[18:20] = b"\xff\xff"

    qemu_rule = BinfmtMiscMatcher("qemu-aarch64", bytes(magic), bytes(mask), "/usr/bin/qemu-aarch64-static")
    assert qemu_rule.matches(arm64_ehdr) is True
    assert qemu_rule.matches(x86_ehdr) is False
    print("  [PASS] ELF EM_AARCH64 (183) validation & binfmt_misc byte-mask matcher passed.")

    print("\n=== Testing C ABI Portability Scanner (Unsigned char & Memory Barriers) ===")
    buggy_c = """
    char opt;
    volatile int queue_ready = 0;
    while ((opt = getopt(argc, argv, "c:")) != -1) {}
    """
    issues = audit_c_portability(buggy_c)
    assert len(issues) == 2
    assert "UNSIGNED-CHAR TRAP" in issues[0]
    assert "WEAK MEMORY ORDER" in issues[1]
    print("  [PASS] Portability auditor flagged both unsigned-char EOF hang & missing ARM64 barriers.")

    print("\nALL DAY 88 ARM64 CROSS-COMPILATION TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

"""
Day 81: Compilation Pipeline & Two-Pass ELF64 Static Linker Engine
==================================================================
Pure Python standard-library implementation of the 4-stage C compilation
pipeline (Preprocess -> Compile -> Assemble -> Link) plus a genuine
binary ELF64 object serializer and two-pass static linker.

Features:
1. Stage 1 Preprocessor: #define macro substitution and #ifdef filtering.
2. Stage 2 & 3 Compiler/Assembler: Binary ELF64 object file packing (Ehdr, Sym, Rela).
3. Stage 4 Pass 1 Linker: Strong vs Weak resolution and left-to-right archive scanning.
4. Stage 4 Pass 2 Linker: Section layout assignment and PC32/ABS64 relocation patching.
5. Automated verification suite with strict assertions.
"""

from dataclasses import dataclass, field
from enum import Enum
import re
import struct
from typing import Dict, List, Optional, Set, Tuple


# ELF Constants (<elf.h>)
ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
ET_REL = 1
ET_EXEC = 2
EM_X86_64 = 62

STB_LOCAL = 0
STB_GLOBAL = 1
STB_WEAK = 2

STT_NOTYPE = 0
STT_OBJECT = 1
STT_FUNC = 2

SHN_UNDEF = 0
SHN_TEXT = 1
SHN_DATA = 2

R_X86_64_64 = 1
R_X86_64_PC32 = 2
R_X86_64_PLT32 = 4


class SymbolBinding(Enum):
    LOCAL = STB_LOCAL
    GLOBAL = STB_GLOBAL   # Strong symbol
    WEAK = STB_WEAK       # Weak symbol


@dataclass
class Elf64Symbol:
    """Models a 24-byte Elf64_Sym entry."""
    name: str
    binding: SymbolBinding
    sym_type: int = STT_FUNC
    shndx: int = SHN_UNDEF
    value: int = 0
    size: int = 0

    def pack(self, strtab_offset: int) -> bytes:
        st_info = ((self.binding.value & 0x0F) << 4) | (self.sym_type & 0x0F)
        return struct.pack("<IBBHQQ", strtab_offset, st_info, 0, self.shndx, self.value, self.size)

    @classmethod
    def unpack(cls, raw: bytes, name: str) -> "Elf64Symbol":
        _, st_info, _, shndx, value, size = struct.unpack("<IBBHQQ", raw)
        bind = SymbolBinding((st_info >> 4) & 0x0F)
        stype = st_info & 0x0F
        return cls(name=name, binding=bind, sym_type=stype, shndx=shndx, value=value, size=size)


@dataclass
class Elf64Rela:
    """Models a 24-byte Elf64_Rela relocation entry."""
    offset: int          # Offset inside .text to patch
    sym_name: str
    reloc_type: int      # R_X86_64_64 or R_X86_64_PC32
    addend: int = -4

    def pack(self, sym_idx: int) -> bytes:
        r_info = ((sym_idx & 0xFFFFFFFF) << 32) | (self.reloc_type & 0xFFFFFFFF)
        return struct.pack("<QQq", self.offset, r_info, self.addend)


@dataclass
class RelocatableObject:
    """Represents an intermediate ELF .o file produced by the assembler."""
    filename: str
    text_bytes: bytearray
    data_bytes: bytearray = field(default_factory=bytearray)
    symbols: List[Elf64Symbol] = field(default_factory=list)
    relocations: List[Elf64Rela] = field(default_factory=list)

    def pack_elf64_header(self, shoff: int = 64, shnum: int = 4) -> bytes:
        """Serializes a standard 64-byte Elf64_Ehdr."""
        e_ident = ELF_MAGIC + bytes([ELFCLASS64, ELFDATA2LSB, 1]) + (b"\x00" * 9)
        return struct.pack(
            "<16sHHIQQQIHHHHHH",
            e_ident, ET_REL, EM_X86_64, 1,
            0,      # e_entry
            0,      # e_phoff
            shoff,  # e_shoff
            0,      # e_flags
            64,     # e_ehsize
            56,     # e_phentsize
            0,      # e_phnum
            64,     # e_shentsize
            shnum,  # e_shnum
            3,      # e_shstrndx
        )


@dataclass
class StaticArchive:
    """Models a static library (.a) containing member .o files."""
    archive_name: str
    members: List[RelocatableObject]


class CPreprocessor:
    """Stage 1: Expands #define object macros and processes #ifdef conditionals."""

    def __init__(self, initial_defines: Optional[Dict[str, str]] = None):
        self.macros: Dict[str, str] = dict(initial_defines or {})

    def preprocess(self, source: str) -> str:
        output_lines: List[str] = []
        active_stack: List[bool] = [True]

        # Strip C-style /* ... */ and // comments cleanly
        clean = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
        for raw_line in clean.splitlines():
            line = re.sub(r"//.*$", "", raw_line).rstrip()
            stripped = line.strip()

            if stripped.startswith("#define "):
                if all(active_stack):
                    parts = stripped[8:].strip().split(None, 1)
                    name = parts[0]
                    val = parts[1] if len(parts) > 1 else "1"
                    self.macros[name] = val
                continue
            elif stripped.startswith("#ifdef "):
                sym = stripped[7:].strip()
                active_stack.append(all(active_stack) and (sym in self.macros))
                continue
            elif stripped.startswith("#ifndef "):
                sym = stripped[8:].strip()
                active_stack.append(all(active_stack) and (sym not in self.macros))
                continue
            elif stripped == "#else":
                if len(active_stack) > 1:
                    parent = all(active_stack[:-1])
                    active_stack[-1] = parent and (not active_stack[-1])
                continue
            elif stripped == "#endif":
                if len(active_stack) > 1:
                    active_stack.pop()
                continue

            if not all(active_stack):
                continue

            # Expand macros iteratively
            expanded = line
            for k, v in self.macros.items():
                expanded = re.sub(rf"\b{re.escape(k)}\b", v, expanded)
            output_lines.append(expanded)

        return "\n".join(output_lines)


class LinkError(RuntimeError):
    """Raised on undefined references, multiple strong definitions, or overflow."""


class StaticLinker:
    """Stage 4: Two-Pass ELF Static Linker with Archive Order & Relocation Engine."""

    def __init__(self, text_base: int = 0x401000, data_base: int = 0x404000):
        self.text_base = text_base
        self.data_base = data_base
        self.defined: Dict[str, Tuple[RelocatableObject, Elf64Symbol]] = {}
        self.unresolved: Set[str] = set()
        self.merged_objects: List[RelocatableObject] = []

    def _merge_object(self, obj: RelocatableObject) -> None:
        self.merged_objects.append(obj)

        # Process exported/defined symbols first
        for sym in obj.symbols:
            if sym.binding == SymbolBinding.LOCAL:
                continue
            if sym.shndx == SHN_UNDEF:
                if sym.name not in self.defined:
                    self.unresolved.add(sym.name)
                continue

            if sym.name in self.defined:
                _, prev_sym = self.defined[sym.name]
                if sym.binding == SymbolBinding.GLOBAL and prev_sym.binding == SymbolBinding.GLOBAL:
                    raise LinkError(f"Multiple definition of strong symbol '{sym.name}' in {obj.filename}")
                elif sym.binding == SymbolBinding.GLOBAL and prev_sym.binding == SymbolBinding.WEAK:
                    # Strong overrides weak
                    self.defined[sym.name] = (obj, sym)
                # Weak never overrides existing Strong or first-seen Weak
            else:
                self.defined[sym.name] = (obj, sym)
                self.unresolved.discard(sym.name)

    def _scan_archive(self, archive: StaticArchive) -> None:
        """Left-to-right single-pass archive scan matching linker (ld) behavior."""
        changed = True
        included: Set[str] = set()
        while changed:
            changed = False
            for member in archive.members:
                if member.filename in included:
                    continue
                exports = {s.name for s in member.symbols if s.shndx != SHN_UNDEF and s.binding != SymbolBinding.LOCAL}
                if exports & self.unresolved:
                    included.add(member.filename)
                    self._merge_object(member)
                    changed = True

    def link(self, inputs: List[object], entry_symbol: str = "main") -> Tuple[bytearray, Dict[str, int]]:
        """Executes Pass 1 (Symbol Resolution) and Pass 2 (Address Layout + Patching)."""
        # Pass 1: Scan inputs in exact command-line order
        self.defined.clear()
        self.unresolved.clear()
        self.merged_objects.clear()

        for item in inputs:
            if isinstance(item, RelocatableObject):
                self._merge_object(item)
            elif isinstance(item, StaticArchive):
                self._scan_archive(item)
            else:
                raise TypeError(f"Unsupported linker input: {type(item)}")

        if entry_symbol not in self.defined:
            self.unresolved.add(entry_symbol)

        if self.unresolved:
            missing = ", ".join(sorted(self.unresolved))
            raise LinkError(f"Undefined reference to symbol(s): {missing}")

        # Pass 2: Assign virtual base addresses per object and build merged .text
        obj_text_bases: Dict[str, int] = {}
        obj_data_bases: Dict[str, int] = {}
        curr_text = self.text_base
        curr_data = self.data_base

        merged_text = bytearray()
        for obj in self.merged_objects:
            obj_text_bases[obj.filename] = curr_text
            obj_data_bases[obj.filename] = curr_data
            merged_text.extend(obj.text_bytes)
            curr_text += len(obj.text_bytes)
            curr_data += len(obj.data_bytes)

        # Compute final virtual addresses for all defined global/weak symbols
        sym_vaddr: Dict[str, int] = {}
        for sname, (owner, sym) in self.defined.items():
            sec_base = obj_text_bases[owner.filename] if sym.shndx == SHN_TEXT else obj_data_bases[owner.filename]
            sym_vaddr[sname] = sec_base + sym.value

        # Apply ELF64 Relocations
        for obj in self.merged_objects:
            local_text_offset = obj_text_bases[obj.filename] - self.text_base
            for rela in obj.relocations:
                if rela.sym_name not in sym_vaddr:
                    raise LinkError(f"Relocation references missing symbol {rela.sym_name}")
                V = sym_vaddr[rela.sym_name]
                P = obj_text_bases[obj.filename] + rela.offset
                patch_pos = local_text_offset + rela.offset

                if rela.reloc_type in (R_X86_64_PC32, R_X86_64_PLT32):
                    disp = (V + rela.addend) - P
                    struct.pack_into("<i", merged_text, patch_pos, disp)
                elif rela.reloc_type == R_X86_64_64:
                    val = V + rela.addend
                    struct.pack_into("<Q", merged_text, patch_pos, val)
                else:
                    raise LinkError(f"Unsupported relocation type: {rela.reloc_type}")

        return merged_text, sym_vaddr


def main() -> None:
    """Automated test suite covering Preprocessing, ELF packing, Link Resolution, and Patching."""
    print("=== Testing Stage 1: C Preprocessor (#define & #ifdef) ===")
    src = """
    // Calculate buffer allocation
    #define BUF_SIZE 4096
    #ifdef ENABLE_FAST_PATH
    int cap = BUF_SIZE * 2;
    #else
    int cap = BUF_SIZE;
    #endif
    """
    cpp = CPreprocessor(initial_defines={"ENABLE_FAST_PATH": "1"})
    expanded = cpp.preprocess(src)
    assert "int cap = 4096 * 2;" in expanded
    assert "int cap = 4096;" not in expanded
    print("  [PASS] Macro expansion and conditional compilation verified.")

    print("\n=== Testing ELF64 Header & Symbol Binary Packing ===")
    dummy_sym = Elf64Symbol("compute", SymbolBinding.GLOBAL, STT_FUNC, SHN_TEXT, value=0x10, size=32)
    raw_sym = dummy_sym.pack(strtab_offset=12)
    assert len(raw_sym) == 24
    unpacked_sym = Elf64Symbol.unpack(raw_sym, "compute")
    assert unpacked_sym.binding == SymbolBinding.GLOBAL
    assert unpacked_sym.value == 0x10

    main_obj = RelocatableObject(
        filename="main.o",
        # call rel32 placeholder: opcode 0xE8 at offset 0, 4-byte offset at index 1..5, ret 0xC3
        text_bytes=bytearray(b"\xe8\x00\x00\x00\x00\xc3"),
        symbols=[
            Elf64Symbol("main", SymbolBinding.GLOBAL, STT_FUNC, SHN_TEXT, value=0, size=6),
            Elf64Symbol("helper_fn", SymbolBinding.GLOBAL, STT_FUNC, SHN_UNDEF),
        ],
        relocations=[
            Elf64Rela(offset=1, sym_name="helper_fn", reloc_type=R_X86_64_PC32, addend=-4),
        ],
    )
    ehdr = main_obj.pack_elf64_header()
    assert len(ehdr) == 64 and ehdr[:4] == ELF_MAGIC
    print("  [PASS] 64-byte Elf64_Ehdr and 24-byte Elf64_Sym verified.")

    print("\n=== Testing Strong vs. Weak Symbol Resolution ===")
    weak_lib = RelocatableObject(
        filename="weak.o",
        text_bytes=bytearray(b"\x90\x90\xc3"),
        symbols=[Elf64Symbol("helper_fn", SymbolBinding.WEAK, STT_FUNC, SHN_TEXT, value=0, size=3)],
    )
    strong_lib = RelocatableObject(
        filename="strong.o",
        text_bytes=bytearray(b"\xb8\x2a\x00\x00\x00\xc3"),  # mov eax, 42; ret
        symbols=[Elf64Symbol("helper_fn", SymbolBinding.GLOBAL, STT_FUNC, SHN_TEXT, value=0, size=6)],
    )

    linker = StaticLinker(text_base=0x401000)
    # Weak before strong -> Strong must override Weak
    merged, sym_map = linker.link([main_obj, weak_lib, strong_lib])
    assert linker.defined["helper_fn"][0].filename == "strong.o"
    # main.o is 6 bytes (0x401000..0x401006), weak.o is 3 bytes (0x401006..0x401009), strong.o at 0x401009
    assert sym_map["main"] == 0x401000
    assert sym_map["helper_fn"] == 0x401009
    # Verify PC32 displacement: V(helper_fn) + (-4) - P = 0x401009 - 4 - 0x401001 = 4
    patched_disp = struct.unpack_from("<i", merged, 1)[0]
    assert patched_disp == 4, f"Expected PC32 displacement 4, got {patched_disp}"
    print(f"  [PASS] Strong overrode Weak; PC32 call patched cleanly (disp={patched_disp}).")

    print("\n=== Testing Multiple Strong Conflict & Archive Left-to-Right Order ===")
    dup_strong = RelocatableObject(
        filename="dup.o",
        text_bytes=bytearray(b"\xc3"),
        symbols=[Elf64Symbol("helper_fn", SymbolBinding.GLOBAL, STT_FUNC, SHN_TEXT, value=0, size=1)],
    )
    try:
        linker.link([main_obj, strong_lib, dup_strong])
        assert False, "Should reject duplicate strong symbols"
    except LinkError as e:
        assert "Multiple definition" in str(e)

    # Archive order check: archive defining helper_fn placed BEFORE main.o must fail!
    archive_helper = StaticArchive("libhelper.a", [strong_lib])
    try:
        linker.link([archive_helper, main_obj])
        assert False, "Archive before caller must leave symbol undefined"
    except LinkError as e:
        assert "Undefined reference" in str(e)

    # Archive placed AFTER caller succeeds cleanly
    merged2, sym_map2 = linker.link([main_obj, archive_helper])
    assert sym_map2["helper_fn"] == 0x401006
    patched_disp2 = struct.unpack_from("<i", merged2, 1)[0]
    # V(0x401006) + (-4) - P(0x401001) = 1
    assert patched_disp2 == 1
    print("  [PASS] Duplicate strong error & left-to-right archive scanning verified.")

    print("\nALL DAY 81 COMPILATION PIPELINE & LINKER TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

# Day 81 Lab: Compilation Pipeline & Two-Pass ELF64 Static Linker

## 1. What Are We Building & Why Does It Matter?

When you build a C or C++ program with `gcc`, a single command hides four complex tools working in sequence: the preprocessor (`cpp`), the compiler (`cc1`), the assembler (`as`), and the static linker (`ld`). When a large software project fails to build with cryptic messages like `undefined reference to 'compute'` or `multiple definition of 'config'`, those failures originate inside the binary **ELF** (Executable and Linkable Format) linking rules—not inside C syntax.

In this lab, we build an end-to-end pure Python simulator of the compilation pipeline and a genuine two-pass ELF static linker. You will explore how `#define` and `#ifdef` transform source text before parsing, how `.o` object files serialize 24-byte symbol entries (`Elf64_Sym`) and relocation records (`Elf64_Rela`), why static archive (`.a`) order on the command line dictates build success, and how the linker patches machine-code instructions with exact virtual address offsets.

---

## 2. Python Concepts for Beginners

### A. Bitwise Packing for ELF Symbol Metadata

Binary formats save space by packing multiple small values inside a single byte. In ELF, the 8-bit `st_info` byte combines a 4-bit **binding** (Local, Global, Weak) and a 4-bit **type** (Function, Object):

```python
# Combine 4-bit binding (upper nibble) and 4-bit type (lower nibble)
binding = 1  # STB_GLOBAL
sym_type = 2 # STT_FUNC
st_info = ((binding & 0x0F) << 4) | (sym_type & 0x0F)  # Result: 0x12

# Extract binding and type back from st_info
decoded_bind = (st_info >> 4) & 0x0F
decoded_type = st_info & 0x0F
```

### B. Binary Serialization with `struct.pack` and `struct.pack_into`

Python's `struct` module converts Python integers into raw little-endian (`<`) bytes matching C kernel structs:
- `B`: unsigned 8-bit char (1 byte)
- `H`: unsigned 16-bit integer (2 bytes)
- `I`: unsigned 32-bit integer (4 bytes)
- `Q`: unsigned 64-bit integer (8 bytes)
- `i` / `q`: signed 32-bit / 64-bit integer (used for negative relative offsets!)

```python
import struct

buf = bytearray(b"\xe8\x00\x00\x00\x00\xc3")
# Patch signed 32-bit displacement (+4) directly into byte offset 1
struct.pack_into("<i", buf, 1, 4)
```

### C. Sets for Fast Unresolved Symbol Tracking

Linkers maintain a set of missing symbols (`self.unresolved`). Python's built-in `set` supports instant intersection (`&`) and difference (`-`) operations when scanning static `.a` archives:

```python
exports = {"malloc", "free"}
unresolved = {"helper_fn", "malloc"}

if exports & unresolved:
    print("Object member resolves at least one missing symbol!")
```

---

## 3. Step-by-Step Code Walkthrough

1. **`CPreprocessor` (Stage 1)**:
   - Strips `//` and `/* ... */` comments, tracks nested `#ifdef` / `#ifndef` / `#else` / `#endif` conditionals using a boolean stack, and performs word-boundary regex macro expansion (`\bNAME\b`).

2. **`Elf64Symbol`, `Elf64Rela`, and `RelocatableObject` (Stages 2 & 3)**:
   - Encapsulates ELF64 metadata: 64-byte file headers (`ET_REL`), 24-byte symbols with `LOCAL`/`GLOBAL`/`WEAK` binding, and 24-byte relocation addends.

3. **`StaticLinker._merge_object` and `_scan_archive` (Stage 4, Pass 1)**:
   - Enforces the Strong/Weak resolution lattice: duplicate Strong symbols trigger a `LinkError`, while Strong cleanly overrides Weak.
   - Scans `.a` static archives left-to-right, pulling in member objects only if their exported symbols satisfy at least one currently unresolved symbol.

4. **`StaticLinker.link` (Stage 4, Pass 2)**:
   - Assigns contiguous virtual addresses starting at `0x401000` (`.text`), computes final symbol virtual addresses $V$, calculates site addresses $P$, and patches signed 32-bit PC-relative calls (`disp = V + addend - P`) directly into the machine-code `bytearray`.

---

## 4. How to Run & Expected Output

Execute the Python test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-81/compilation_pipeline_and_elf_linker.py
```

### Expected Output

```text
=== Testing Stage 1: C Preprocessor (#define & #ifdef) ===
  [PASS] Macro expansion and conditional compilation verified.

=== Testing ELF64 Header & Symbol Binary Packing ===
  [PASS] 64-byte Elf64_Ehdr and 24-byte Elf64_Sym verified.

=== Testing Strong vs. Weak Symbol Resolution ===
  [PASS] Strong overrode Weak; PC32 call patched cleanly (disp=4).

=== Testing Multiple Strong Conflict & Archive Left-to-Right Order ===
  [PASS] Duplicate strong error & left-to-right archive scanning verified.

ALL DAY 81 COMPILATION PIPELINE & LINKER TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `struct.error: argument out of range` when packing `r_info`
- **Cause**: Passing negative integers into an unsigned `Q` format field without bitmasking.
- **Fix**: Always mask 32-bit halves cleanly (`((sym_idx & 0xFFFFFFFF) << 32) | (reloc_type & 0xFFFFFFFF)`) and use lowercase `i`/`q` for signed values like `r_addend` or PC-relative jump displacements.

### B. `LinkError: Undefined reference` despite providing a `.a` archive
- **Cause**: Placing the static archive `.a` before the object file `.o` that references its symbols.
- **Fix**: Place callers before callees (`main.o libhelper.a`) so `unresolved` already contains `helper_fn` when the archive is scanned.

### C. `TypeError: 'bytes' object does not support item assignment`
- **Cause**: Calling `struct.pack_into()` on an immutable `bytes` buffer.
- **Fix**: Wrap section payloads in a mutable `bytearray` before Pass 2 relocation patching.

---

## 6. Beginner Exercises & Challenges

1. **Support `-Wl,--start-group` Circular Archive Scanning**:
   Extend `StaticLinker` with a `LinkerGroup` wrapper that repeatedly scans two mutually dependent archives (`libA.a` and `libB.a`) until an entire pass pulls zero new members.

2. **Implement `.bss` Common Symbol Merging**:
   Add `SHN_COMMON` support so two files declaring uninitialized tentative globals pick the largest size unless `-fno-common` strict mode is enabled.

3. **Add `R_X86_64_64` Function Pointer Table Test**:
   Create a `.data` section in `RelocatableObject` containing an 8-byte function pointer relocation (`R_X86_64_64`), link the binary, and assert the full 64-bit virtual address is written into `.data`.

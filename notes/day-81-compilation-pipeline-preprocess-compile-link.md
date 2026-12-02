# Day 81: Compilation Pipeline: Preprocess, Compile, Assemble & Link

When a systems engineer executes `gcc -O2 -Wall app.c -o app`, the compiler driver orchestrates four distinct, tightly coupled transformation stages behind the scenes: **Preprocessing (`cpp`)**, **Compilation (`cc1`)**, **Assembly (`as`)**, and **Linking (`ld`)**. Understanding the exact binary artifacts, intermediate representations, symbol visibility rules, and ELF relocation tables generated at each stage is foundational to debugging undefined symbol errors, diagnosing ABI mismatches, and reducing build times in multi-million-line C/C++ codebases.

---

## 1. Architectural Pipeline: From Source Text to ELF Executable

The complete transformation pipeline converts human-readable C source code (`.c`) into a statically or dynamically linked Executable and Linkable Format (ELF) binary:

```text
+---------------------------------------------------------------------------------------------------+
|                             GNU / POSIX 4-Stage Compilation Pipeline                              |
+---------------------------------------------------------------------------------------------------+
| Stage 1: Preprocessing  | Input:  main.c, foo.h                                                   |
| Tool: cpp               | Action: Macro expansion (#define), header inclusion (#include),         |
| Flag: gcc -E            |         conditional compilation (#ifdef), strip comments                |
|                         | Output: main.i (Expanded Translation Unit)                              |
+-------------------------+-------------------------------------------------------------------------+
| Stage 2: Compilation    | Input:  main.i                                                          |
| Tool: cc1 / clang-cc1   | Action: Lexing, Parsing (AST), Semantic Checks, SSA IR Generation,      |
| Flag: gcc -S            |         Target-Independent Optimizations, Register Allocation           |
|                         | Output: main.s (Target Assembly Text)                                   |
+-------------------------+-------------------------------------------------------------------------+
| Stage 3: Assembly       | Input:  main.s                                                          |
| Tool: as (GNU as)       | Action: Two-pass translation of opcodes to machine code; build          |
| Flag: gcc -c            |         relocation records (.rela.text) and symbol table (.symtab)      |
|                         | Output: main.o (ELF Relocatable Object File, ET_REL)                    |
+-------------------------+-------------------------------------------------------------------------+
| Stage 4: Linking        | Input:  main.o, helper.o, libc.a / libc.so, crt1.o                      |
| Tool: ld / lld / mold   | Action: Symbol Resolution (strong vs weak), Section Merging,            |
| Flag: gcc -o app        |         Virtual Address Layout, Relocation Patching                     |
|                         | Output: app (ELF Executable ET_EXEC or Shared Object ET_DYN)            |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart LR
    A["main.c + headers (.h)"] -->|"1. cpp (gcc -E)"| B["main.i (Pure C Token Stream)"]
    B -->|"2. cc1 (gcc -S)"| C["main.s (x86_64/ARM64 ASM)"]
    C -->|"3. as (gcc -c)"| D["main.o (ELF ET_REL Object)"]
    E["crt1.o + helper.o + libc.a"] --> F["4. ld / lld Linker"]
    D --> F
    F --> G["a.out (ELF ET_EXEC / ET_DYN)"]
```

---

## 2. ELF Binary Structures, Symbol Tables & Relocation Entries

Every relocatable object file (`.o`) produced by the assembler conforms to the **Executable and Linkable Format (ELF)** specification defined in `<elf.h>`. A linker operates directly on section headers, symbol tables, and relocation entries—never on C source code.

### A. `Elf64_Ehdr` (ELF 64-Bit File Header)

Located at byte offset `0` of every ELF binary, this 64-byte header identifies file architecture, endianness, object type, and offsets to section/program header tables:

```c
#include <stdint.h>

#define EI_NIDENT 16

/* 64-bit ELF File Header (Total Size: 64 bytes) */
typedef struct {
    unsigned char e_ident[EI_NIDENT]; /* Magic: 0x7f 'E' 'L' 'F', class (64-bit), endian, ABI */
    uint16_t      e_type;             /* ET_REL (1 = .o), ET_EXEC (2), ET_DYN (3 = .so/PIE) */
    uint16_t      e_machine;          /* EM_X86_64 (62), EM_AARCH64 (183), EM_RISCV (243) */
    uint32_t      e_version;          /* EV_CURRENT (1) */
    uint64_t      e_entry;            /* Virtual address of _start entry point (0 for .o) */
    uint64_t      e_phoff;            /* File offset of Program Header Table (segments) */
    uint64_t      e_shoff;            /* File offset of Section Header Table (sections) */
    uint32_t      e_flags;            /* Processor-specific flags */
    uint16_t      e_ehsize;           /* Size of this header (64 bytes) */
    uint16_t      e_phentsize;        /* Size of one Program Header entry (56 bytes) */
    uint16_t      e_phnum;            /* Number of Program Header entries */
    uint16_t      e_shentsize;        /* Size of one Section Header entry (64 bytes) */
    uint16_t      e_shnum;            /* Number of Section Header entries */
    uint16_t      e_shstrndx;         /* Section index holding section name string table (.shstrtab) */
} Elf64_Ehdr;
```

### B. `Elf64_Sym` (Symbol Table Entry & Binding Bitfields)

The `.symtab` section holds an array of 24-byte `Elf64_Sym` structs. Notice how `st_info` packs two 4-bit fields (Symbol Binding and Symbol Type) into a single byte:

```c
/* 64-bit ELF Symbol Table Entry (Total Size: 24 bytes) */
typedef struct {
    uint32_t      st_name;   /* Offset into .strtab string table */
    unsigned char st_info;   /* High 4 bits: Binding (LOCAL=0, GLOBAL=1, WEAK=2)
                              * Low  4 bits: Type    (NOTYPE=0, OBJECT=1, FUNC=2, SECTION=3) */
    unsigned char st_other;  /* Low 2 bits: Visibility (DEFAULT=0, INTERNAL=1, HIDDEN=2, PROTECTED=3) */
    uint16_t      st_shndx;  /* Section index where symbol is defined:
                              * SHN_UNDEF (0) = External undefined reference
                              * SHN_ABS (0xfff1) = Absolute constant
                              * SHN_COMMON (0xfff2) = Uninitialized tentative global (-fcommon) */
    uint64_t      st_value;  /* Offset within section (for .o) or Virtual Address (for linked binary) */
    uint64_t      st_size;   /* Byte size of symbol (e.g., function machine code length) */
} Elf64_Sym;

#define ELF64_ST_BIND(info)       ((info) >> 4)
#define ELF64_ST_TYPE(info)       ((info) & 0xf)
#define ELF64_ST_INFO(bind, type) (((bind) << 4) + ((type) & 0xf))
```

### C. `Elf64_Rela` (Relocation Entry with Explicit Addend)

When `cc1` and `as` compile `main.c` calling an external function `compute_hash()`, the assembler cannot know the runtime virtual address of `compute_hash()`. It emits placeholder zero bytes (`e8 00 00 00 00` on x86_64 `call rel32`) and writes a relocation instruction inside `.rela.text`:

```c
/* 64-bit ELF Relocation Entry with Addend (Total Size: 24 bytes) */
typedef struct {
    uint64_t r_offset; /* Byte offset inside target section (.text or .data) to patch */
    uint64_t r_info;   /* High 32 bits: Symbol index in .symtab
                        * Low  32 bits: Architecture relocation type (e.g. R_X86_64_PC32 = 2,
                        *               R_X86_64_PLT32 = 4, R_X86_64_64 = 1) */
    int64_t  r_addend; /* Signed constant addend (e.g. -4 for PC-relative instruction length) */
} Elf64_Rela;

#define ELF64_R_SYM(i)  ((i) >> 32)
#define ELF64_R_TYPE(i) ((i) & 0xffffffffL)
```

---

## 3. Mathematical Formalization: Linker Symbol Resolution & Relocation Algebra

### A. Strong vs. Weak Symbol Resolution Lattice
During Pass 1 of static linking, `ld` reads all object files in exact left-to-right command-line order, maintaining three sets:
- $E$: Set of relocatable object files merged into the final executable.
- $U$: Set of currently unresolved symbols (`SHN_UNDEF`).
- $D$: Set of currently defined symbols mapped to $(s_{\text{strength}}, \text{section}, \text{offset})$.

Every global symbol has binding strength $\text{Strength}(s) \in \{\text{STRONG}, \text{WEAK}, \text{COMMON}\}$:
- **Strong Symbols**: Initialized global variables (`int x = 5;`) and all defined non-weak functions (`void foo() {}`).
- **Weak Symbols**: Symbols tagged `__attribute__((weak))` or uninitialized tentative globals (`int x;` under legacy `-fcommon`).

The linker enforces three algebraic resolution axioms for any symbol $s$ defined in multiple files:
1. **Two Strong Conflict**:
   $$\text{STRONG} \sqcap \text{STRONG} \implies \text{Multiple Definition Link Error (Abort)}$$
2. **Strong Overrides Weak**:
   $$\text{STRONG} \sqcap \text{WEAK} = \text{STRONG}$$
3. **Weak Tie-Breaker**:
   $$\text{WEAK}_1 \sqcap \text{WEAK}_2 = \text{First Seen } (\text{WEAK}_1)$$

### B. Left-to-Right Static Archive (`.a`) Scanning Invariant
Unlike single `.o` files (which are unconditionally merged into $E$), static archives (`libfoo.a`) are `ar` collections of object files indexed by `__.SYMDEF`. When scanning `libfoo.a`, the linker inspects member object $m \in \text{libfoo.a}$ and includes $m$ in $E$ **if and only if**:
$$\text{Exports}(m) \cap U \neq \emptyset$$
When $m$ is pulled into $E$, its own external references are added to $U$:
$$U \leftarrow \big(U \setminus \text{Exports}(m)\big) \cup \big(\text{Imports}(m) \setminus \text{Keys}(D)\big)$$
Consequently, **dependency order matters**: if `libA.a` calls a symbol defined in `libB.a`, placing `-lB -lA` on the linker command line fails with `undefined reference`, because when scanning `libB.a` first, $U$ does not yet contain the symbol needed by `libA.a`! The correct topological order is always caller-before-callee: `-lA -lB` (or wrapping circular groups with `-Wl,--start-group -lA -lB -Wl,--end-group`).

### C. ELF Virtual Address & PC-Relative Relocation Equations
During Pass 2, the linker assigns a concrete base virtual address $\text{Base}(S)$ to every merged output section $S$ (e.g., $\text{Base}(\text{.text}) = \text{0x401000}$) and computes each symbol's resolved virtual address:
$$V(S_{\text{sym}}) = \text{Base}(\text{Section}(S_{\text{sym}})) + \text{st\_value}(S_{\text{sym}})$$

For an `Elf64_Rela` entry at section offset $r_{\text{offset}}$ inside target section $T$, the runtime virtual address of the patched instruction site is:
$$P = \text{Base}(T) + r_{\text{offset}}$$

1. **Absolute 64-Bit Relocation (`R_X86_64_64`)**: Used in data tables and function pointer arrays. Writes 64-bit word:
   $$\text{Patch}_{64}(P) = V(S_{\text{sym}}) + r_{\text{addend}}$$
2. **PC-Relative 32-Bit Relocation (`R_X86_64_PC32` / `R_X86_64_PLT32`)**: Used in x86_64 `call` and `lea (%rip)` instructions. Because the CPU increments the instruction pointer `RIP` past the 4-byte displacement operand before adding the offset, $r_{\text{addend}}$ is typically `-4`:
   $$\text{Patch}_{32}(P) = (V(S_{\text{sym}}) + r_{\text{addend}}) - P \pmod{2^{32}}$$

Notice the Position-Independent Execution (PIE) invariant: if both $T$ and $\text{Section}(S_{\text{sym}})$ reside inside the same executable image and shift together by random ASLR slide $\Delta$, then $(V + \Delta) - (P + \Delta) = V - P$ remains invariant, avoiding runtime text relocations!

---

## 4. Compilable Systems C Implementation: Programmatic ELF64 Header & Symbol Inspector

The following self-contained C program parses a real compiled ELF64 object file (`.o`) or executable directly from disk using POSIX `mmap(2)`/`read(2)`, validates the ELF magic number, locates `.symtab` and `.strtab`, and prints every strong, weak, and undefined symbol along with its virtual offset:

```c
/*
 * elf_sym_inspector.c - Direct ELF64 Section, Symbol & Relocation Reader
 * Compile: gcc -O2 -Wall -Wextra -pthread elf_sym_inspector.c -o elf_sym_inspector
 * Usage:   ./elf_sym_inspector /bin/ls   (or pass any compiled .o / binary)
 */

#include <elf.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *bind_name(unsigned char info) {
    switch (ELF64_ST_BIND(info)) {
        case STB_LOCAL:  return "LOCAL";
        case STB_GLOBAL: return "GLOBAL";
        case STB_WEAK:   return "WEAK";
        default:         return "OTHER";
    }
}

static const char *type_name(unsigned char info) {
    switch (ELF64_ST_TYPE(info)) {
        case STT_NOTYPE:  return "NOTYPE";
        case STT_OBJECT:  return "OBJECT";
        case STT_FUNC:    return "FUNC";
        case STT_SECTION: return "SECTION";
        case STT_FILE:    return "FILE";
        default:          return "OTHER";
    }
}

int main(int argc, char **argv) {
    const char *path = (argc > 1) ? argv[1] : argv[0];
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        perror("open");
        return 1;
    }

    struct stat st;
    if (fstat(fd, &st) < 0) {
        perror("fstat");
        close(fd);
        return 1;
    }

    uint8_t *buf = malloc((size_t)st.st_size);
    if (!buf || read(fd, buf, (size_t)st.st_size) != st.st_size) {
        perror("read");
        free(buf);
        close(fd);
        return 1;
    }
    close(fd);

    const Elf64_Ehdr *ehdr = (const Elf64_Ehdr *)buf;
    if (memcmp(ehdr->e_ident, ELFMAG, SELFMAG) != 0 ||
        ehdr->e_ident[EI_CLASS] != ELFCLASS64) {
        fprintf(stderr, "Error: %s is not a valid 64-bit ELF file\n", path);
        free(buf);
        return 1;
    }

    printf("ELF File: %s | Type: %u | Machine: %u | Entry: 0x%llx | Sections: %u\n",
           path, ehdr->e_type, ehdr->e_machine,
           (unsigned long long)ehdr->e_entry, ehdr->e_shnum);

    const Elf64_Shdr *shdrs = (const Elf64_Shdr *)(buf + ehdr->e_shoff);
    for (uint16_t i = 0; i < ehdr->e_shnum; ++i) {
        if (shdrs[i].sh_type == SHT_SYMTAB || shdrs[i].sh_type == SHT_DYNSYM) {
            const Elf64_Shdr *strtab_sh = &shdrs[shdrs[i].sh_link];
            const char *strtab = (const char *)(buf + strtab_sh->sh_offset);
            const Elf64_Sym *syms = (const Elf64_Sym *)(buf + shdrs[i].sh_offset);
            size_t count = shdrs[i].sh_size / sizeof(Elf64_Sym);

            printf("\nFound Symbol Table (entries: %zu):\n", count);
            printf("%-6s %-18s %-8s %-8s %-8s %s\n",
                   "Idx", "Value", "Bind", "Type", "Shndx", "Name");
            size_t limit = count > 15 ? 15 : count;
            for (size_t j = 0; j < limit; ++j) {
                const char *sname = strtab + syms[j].st_name;
                printf("%-6zu 0x%016llx %-8s %-8s %-8u %s\n",
                       j, (unsigned long long)syms[j].st_value,
                       bind_name(syms[j].st_info), type_name(syms[j].st_info),
                       syms[j].st_shndx, sname[0] ? sname : "<null>");
            }
        }
    }

    free(buf);
    return 0;
}
```

---

## 5. Production War Story: The Silent C++ ODR Violation & Static Archive Trap

### The Incident
A financial telemetry engineering team merged a new Prometheus histogram plugin into an ultra-low-latency C++ market data gateway (`gateway_d`). Compilation and linking succeeded with zero warnings or errors under `g++ -O2`. However, immediately after rolling out to staging, `gateway_d` exhibited bizarre behavior: every histogram observation triggered a segmentation fault inside an unrelated legacy XML parsing module!

### The Investigation
Dumping the symbol tables of the linked binary and intermediate `.a` static archives with `nm -C` and `readelf -s` revealed the culprit:
1. Both the legacy XML module (`libxml_legacy.a`) and the new Prometheus module (`libprom_metrics.a`) defined a global helper struct and initialization function with the exact same un-namespaced name `struct ConfigBuffer` and `void reset_buffer()`, **both marked `inline` or uninitialized common variables in C header files**.
2. Even worse, two different versions of an internal logging library existed as static `.a` archives. `libmetrics.a` came **before** `libcore_v2.a` on the link line, while `liblegacy.a` came after `libcore_v1.a`:
   ```text
   g++ main.o -lmetrics -lcore_v2 -llegacy -lcore_v1 -o gateway_d
   ```
3. Because GNU `ld` scans `.a` archives strictly once left-to-right, `libmetrics.a` pulled `logger_init()` from `libcore_v2.a`, while `liblegacy.a` pulled a slightly different `struct LoggerState` memory layout (32 bytes instead of 64 bytes) from `libcore_v1.a`!
4. The linker silently kept the first weak vtable/symbol definition (`libcore_v2.a`) while emitting caller code compiled against the 32-byte header layout of `libcore_v1.a` (a classic **One Definition Rule [ODR] violation**).

### The Root Cause & Remediation
1. **Eliminated Tentative Common Symbols**: Upgraded compiler flags to `-fno-common` (now default in GCC 10+) and `-Werror=odr` during LTO builds so duplicate uninitialized globals immediately fail at link time instead of merging silently.
2. **Enforced Topological Archive Discipline**: Removed `libcore_v1.a`, isolated internal symbols via `-fvisibility=hidden` and anonymous C++ namespaces, and enforced `-Wl,--warn-common` in CI link pipelines.

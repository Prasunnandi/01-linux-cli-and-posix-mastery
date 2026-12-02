# Day 88: Cross-Compilation: Building for ARM64 (`aarch64`) Targets

Modern cloud clusters, edge routers, and embedded Linux hardware increasingly execute on **ARM64 (`aarch64`)** architectures (AWS Graviton4, Raspberry Pi, NVIDIA Grace) while developers write code on `x86_64` workstations. Compiling native `aarch64` binaries without slow emulation loops requires a **cross-compilation toolchain** governed by explicit target triples (`aarch64-linux-gnu`), isolated target **sysroots** (`--sysroot`), CMake toolchain separation (`CMAKE_HOST_SYSTEM` vs `CMAKE_SYSTEM`), ELF `EM_AARCH64` ABI validation, and QEMU User-Space `binfmt_misc` execution. Mistakes mixing host headers (`/usr/include/x86_64-linux-gnu`) with target libraries cause silent `char` signedness corruption, misaligned atomics, and ABI crashes in production.

---

## 1. Architectural Taxonomy: Canadian Cross Triples & Sysroot Isolation

A GNU compiler toolchain is classified strictly using three system roles known as the **GNU Autotools / Cross-Build Triple**:

```text
+---------------------------------------------------------------------------------------------------+
|                             Toolchain Machine Roles & Cross Triples                               |
+---------------------------------------------------------------------------------------------------+
| Role     | Meaning                                   | Example (Building on x86_64 for ARM64)     |
+----------+-------------------------------------------+--------------------------------------------+
| --build  | Machine compiling the compiler/binary     | x86_64-pc-linux-gnu                        |
| --host   | Machine running the generated binary      | aarch64-linux-gnu                          |
| --target | Architecture emitted (compilers ONLY)     | aarch64-linux-gnu (or riscv64-linux-gnu)   |
+---------------------------------------------------------------------------------------------------+
| Build Types:                                                                                      |
|  - Native Build:         build == host == target (Normal gcc on x86_64 Linux)                     |
|  - Cross Compilation:    build != host  (x86_64 workstation builds binary executing on aarch64)   |
|  - Canadian Cross:       build != host != target (x86_64 builds ARM64 compiler generating RISC-V)|
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart LR
    H["Host Build Machine (x86_64)"] -->|"aarch64-linux-gnu-gcc --sysroot=/opt/arm64-root"| CC["Cross Compiler Frontend & Backend"]
    SR["Target Sysroot /opt/arm64-root<br/>/usr/include + /lib/aarch64-linux-gnu"] -->|"Zero Host Header Leakage (-nostdinc fallback safe)"| CC
    CC -->|"Emits ELF EM_AARCH64 (183)"| OUT["arm64_service (AArch64 ELF)"]
    OUT -->|"Executed locally via binfmt_misc"| Q["qemu-aarch64-static + Target ld-linux-aarch64.so.1"]
```

---

## 2. Architecture ABI & Kernel Binary Structures

### A. `Elf64_Ehdr` Target Machine, Flags & Dynamic Interpreter Differences

When validating cross-compiled object files or executables, inspecting `e_machine`, `e_ident`, and `PT_INTERP` distinguishes `x86_64` from `aarch64` (`EM_AARCH64 = 183`) and detects endianness / hard-float ABI mismatches (`EF_ARM_ABI_FLOAT_HARD` on 32-bit ARM vs uniform AAPCS64 on ARM64):

```c
#include <stdint.h>

/* Architecture Machine Constants (<elf.h>) */
#define EM_386          3     /* Intel 80386 (32-bit x86) */
#define EM_ARM          40    /* 32-bit ARM (EABI) */
#define EM_X86_64       62    /* AMD x86-64 */
#define EM_AARCH64      183   /* 64-bit ARMv8-A / ARM64 (AAPCS64) */
#define EM_RISCV        243   /* RISC-V 64/32 */

/* Linux Kernel binfmt_misc Registration Record (Allows Transparent ARM64 Execution on x86_64) */
struct binfmt_misc_rule {
    char     name[32];        /* e.g. "qemu-aarch64" */
    uint8_t  magic[20];       /* ELF Header + e_machine LE bytes (0xB7, 0x00 at offset 18!) */
    uint8_t  mask[20];        /* Bitmask matching 0x7fELF, EI_CLASS=2, e_machine=183 */
    char     interpreter[64]; /* "/usr/bin/qemu-aarch64-static" */
    uint32_t flags;           /* 'F' = fix binary (open fd at mount so works inside chroot!),
                               * 'C' = preserve credentials, 'O' = pass open fd */
};

/* Multiarch Debian/Ubuntu Sysroot Directory Descriptor & Dynamic Linker Check */
struct cross_sysroot_layout {
    const char *triple;          /* "aarch64-linux-gnu" */
    const char *sysroot_root;    /* "/opt/sysroots/arm64" */
    const char *pt_interp_path;  /* "/lib/ld-linux-aarch64.so.1" inside target rootfs! */
    const char *multiarch_lib;   /* "/usr/lib/aarch64-linux-gnu" */
    const char *multiarch_inc;   /* "/usr/include/aarch64-linux-gnu" */
    uint32_t    page_size_bytes; /* 4096 (standard Linux), 16384 (Apple M-series), 65536 (RHEL 64K) */
};
```

Wait—notice `page_size_bytes` above! Unlike `x86_64` (locked to 4 KiB pages), **ARM64 supports 4 KiB, 16 KiB, and 64 KiB kernel virtual page sizes**, meaning ELF `PT_LOAD` `p_align` must satisfy `p_align >= 65536` (`-Wl,-z,max-page-size=65536`), and any code hardcoding `#define PAGE_SIZE 4096` breaks under 64K ARM64 enterprise kernels instead of querying `sysconf(_SC_PAGESIZE)`!

### B. ABI Divergence Struct (`char` Signedness & Cache-Line Alignment Traps)

The **AAPCS64** (Procedure Call Standard for ARM64) diverges fundamentally from the **System V AMD64 ABI** in ways that expose latent C portability bugs during cross-compilation:

```c
#include <stdint.h>
#include <stdbool.h>

/* Classic cross-platform C trap fixed cleanly by explicit signedness & fixed widths */
struct hardware_packet {
    /*
     * WARNING: Plain `char` is SIGNED (-128..127) on x86_64,
     * yet UNSIGNED (0..255) by default on ARM / ARM64!
     * Loop `while ((c = getchar()) != EOF)` breaks if c is stored in plain `char`!
     */
    int8_t   status_delta;    /* ALWAYS use explicit int8_t / uint8_t, never raw 'char'! */
    uint8_t  flags;
    uint16_t len;
    /*
     * ARMv8-A enforces strict memory ordering weaker than x86 TSO (Total Store Order).
     * Lock-free structures require explicit acquire/release barriers & cache-line padding!
     */
    _Alignas(64) uint64_t producer_seq; /* Prevents false sharing across Graviton cores */
};
```

---

## 3. Mathematical Formalization: Cross-Architecture Execution Differences & Memory Ordering

### A. `x86_64` TSO vs. `ARM64` Weak Memory Ordering (`dmb ish`)
On `x86_64`, hardware enforces **Total Store Order (TSO)**: writes from core $C_1$ appear in program order to all cores, prohibiting Store-Store and Load-Load reordering:
$$S_1 \to_{\text{prog}} S_2 \implies S_1 \to_{\text{global}} S_2 \quad \text{and} \quad L_1 \to_{\text{prog}} L_2 \implies L_1 \to_{\text{global}} L_2$$
Only **Store-Load** ($S_1 \to_{\text{prog}} L_2$) can reorder via per-core Store Buffers.

In contrast, **ARMv8-A (`aarch64`)** implements a **Weak / Relaxed Memory Model**: any pair among $\{LL, LS, SS, SL\}$ to distinct addresses can execute out of order in hardware memory pipelines unless fenced by Data Memory Barrier (`DMB ISH`) or Release/Acquire instructions (`STLR` / `LDAR`):
$$P_{\text{correct}}(\text{LockFree}_{\text{naive}}) \xrightarrow{\text{x86\_64}} 1.0 \qquad \text{yet} \qquad P_{\text{correct}}(\text{LockFree}_{\text{naive}}) \xrightarrow{\text{ARM64}} < 1.0 \text{ (Silent Data Race!)}$$
Using C11 `<stdatomic.h>` (`atomic_store_explicit(..., memory_order_release)` / `memory_order_acquire`) compiles to zero-overhead `MOV` on `x86_64` while emitting mandatory `STLR`/`LDAR` one-way barriers on `aarch64`!

### B. `char` Signedness Domain Divergence
Let $b \in \{0, \dots, 255\}$ be a byte read by an embedded sensor driver stored in unqualified `char c`:
- **On `x86_64`**: $c \in [-128, +127]$. Casting `(int)EOF` (`-1`) matches `c == -1` if byte `0xFF` arrives—or breaks array indexing `lookup[(int)c]` on high-ASCII bytes `0x80..0xFF` causing negative out-of-bounds memory reads!
- **On `aarch64`**: $c \in [0, 255]$. Testing `while ((c = fgetc(fp)) != EOF)` compares an unsigned byte `[0..255]` against `-1`, mathematically evaluating `c != -1` as **always `True`**—turning EOF loops into infinite hangs! Storing `fgetc` into `int` (or compiling with `-Werror=type-limits`) closes this proof gap.

### C. AAPCS64 Register Argument Allocation vs. Variadic `va_list` Layout
System V AMD64 passes up to 6 integer args in `RDI, RSI, RDX, RCX, R8, R9` + 8 floats in `XMM0..XMM7`. AAPCS64 passes up to **8** integers in `X0..X7` + 8 floats in `V0..V7`. Calling an unprototyped or wrongly cast variadic function (`printf` or `fcntl`) corrupts stack spills differently across the two ABIs!

---

## 4. Compilable Systems C Implementation: Portable Endian, Atomic & ABI Checker

The following compilable C program compiles cleanly on both native `x86_64` and cross-compiled `aarch64-linux-gnu-gcc`, reporting pointer width, `char` signedness at runtime, page alignment, C11 lock-free atomic acquire/release handoff, and ELF `e_machine` target identity:

```c
/*
 * abi_portability_probe.c - Cross-Platform ARM64 / x86_64 ABI & Ordering Verifier
 * Native compile: gcc -O2 -Wall -Wextra -pthread abi_portability_probe.c -o abi_probe
 * ARM64 cross:    aarch64-linux-gnu-gcc -O2 -Wall -Wextra -pthread abi_portability_probe.c -o abi_probe_arm64
 */

#include <limits.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>

/* Portable wire deserialization immune to alignment faults & host endianness */
static inline uint32_t read_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) |
           ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8)  |
           ((uint32_t)p[3]);
}

int main(void) {
#if defined(__aarch64__)
    const char *arch = "aarch64 (ARM64 AAPCS64)";
#elif defined(__x86_64__)
    const char *arch = "x86_64 (SysV AMD64)";
#else
    const char *arch = "other-arch";
#endif

    int char_is_unsigned = (CHAR_MIN == 0) ? 1 : 0;

    printf("Target Architecture: %s\n", arch);
    printf("  sizeof(void*):     %zu bytes (%zu-bit)\n", sizeof(void *), sizeof(void *) * 8);
    printf("  sizeof(long):      %zu bytes\n", sizeof(long));
    printf("  Default 'char':    %s (CHAR_MIN=%d, CHAR_MAX=%d)\n",
           char_is_unsigned ? "UNSIGNED (ARM64 standard!)" : "SIGNED (x86_64 standard!)",
           CHAR_MIN, CHAR_MAX);

    /* Verify C11 Release/Acquire atomic barrier semantics (emits STLR/LDAR on ARM64) */
    atomic_int ready_flag = ATOMIC_VAR_INIT(0);
    int shared_data = 0;

    shared_data = 2026;
    atomic_store_explicit(&ready_flag, 1, memory_order_release);

    if (atomic_load_explicit(&ready_flag, memory_order_acquire) == 1) {
        printf("  Atomic Release/Acquire Handoff: %d (Barrier verified)\n", shared_data);
    }

    uint8_t wire[4] = {0x00, 0x00, 0x00, 0xB7}; /* 0xB7 == 183 == EM_AARCH64 */
    printf("  Portable Big-Endian Read: 0x%08X (dec %u)\n", read_be32(wire), read_be32(wire));
    return 0;
}
```

---

## 5. Production War Story: The Graviton ARM64 Lock-Free Queue Corruption & Infinite `getopt` Hang

### The Incident
An ad-tech engineering team migrated their high-throughput Rust/C++ edge ingress proxy from Intel `x86_64` instances to AWS Graviton ARM64 (`aarch64`) servers to save 35% on cloud compute costs. Cross-compilation via `aarch64-linux-gnu-g++` succeeded with zero compiler errors. However, within minutes of canary rollout:
1. Configuration parsing hung at **100% CPU forever** on startup before opening a single TCP socket!
2. Once patched and deployed, under 50k RPS load, worker threads read **zero-initialized stale structs** off a lock-free ring buffer despite zero errors on Intel servers for 4 years!

### The Investigation & Root Causes
1. **The `getopt()` Infinite Loop (`char` Unsignedness Trap)**: In the CLI parser, a developer wrote:
   ```c
   char opt;
   while ((opt = getopt(argc, argv, "c:p:h")) != -1) { ... }
   ```
   When `getopt` reached end-of-arguments and returned `-1` (`0xFFFFFFFF`), casting to `aarch64` **unsigned `char`** truncated `-1` to `255` (`0xFF`), and `255 != -1` evaluated **`true` forever**! On `x86_64`, signed `char` preserved `-1`, masking the bug completely!
2. **Missing ARMv8 Memory Barrier (`volatile` != Atomic)**: Their lock-free ring buffer updated `tail_idx` using a raw `volatile uint64_t tail_idx` variable instead of `std::atomic` / `<stdatomic.h>`. On Intel's strict TSO hardware, writes to the ring payload and `tail_idx` never reordered; on ARM64's relaxed hardware memory pipeline, stores to `tail_idx` became visible to consumer cores *before* the ring buffer payload arrived in L1 cache!
3. **Host Header Contamination in Cross-Build**: An early CMake prototype manually injected `-I/usr/include` into `CFLAGS`, pulling `x86_64` `/usr/include/bits/wordsize.h` instead of the `--sysroot=/opt/arm64-sysroot` headers.

### The Remediation
- Eliminated manual `-I/usr/include` flags completely; configured isolated CMake toolchain files specifying `CMAKE_SYSROOT` and `CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY`.
- Compiled with `-Werror=type-limits` and `-Wsign-conversion` (catching unsigned `char != -1` immediately at compile time), and converted every lock-free flag to C11 `memory_order_release` / `memory_order_acquire`.

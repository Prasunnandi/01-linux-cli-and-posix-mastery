# Day 83: Shared Libraries: `ldd`, `rpath`, `RUNPATH` & `LD_PRELOAD`

Static linking copies every external library function directly into every binary on disk, bloating executables and requiring full recompilation whenever a critical security flaw (like an OpenSSL buffer overflow) is patched. Modern POSIX operating systems instead rely on **Dynamic Shared Objects (`.so`)** mapped into virtual memory at launch time via the dynamic linker/loader (`ld-linux-x86-64.so.2` / `ld-linux-aarch64.so.1`). Understanding how `PT_INTERP` invokes the dynamic loader, how `DT_RPATH` vs. `DT_RUNPATH` vs. `LD_LIBRARY_PATH` resolve `.so` dependencies, why `ldd` must never be run on untrusted binaries, and how `LD_PRELOAD` hijacks global symbol interposition via the Procedure Linkage Table (PLT) and Global Offset Table (GOT) is essential for production systems debugging.

---

## 1. Architectural Anatomy of Dynamic Loading & PLT/GOT Resolution

When the Linux kernel's `execve(2)` loads an `ET_DYN` or dynamically linked ELF executable, it parses the `PT_INTERP` program header segment, maps `/lib64/ld-linux-x86-64.so.2` into the process's virtual address space, and transfers execution control to the dynamic linker *before* `main()` starts:

```text
+---------------------------------------------------------------------------------------------------+
|                        Linux Dynamic Library Discovery & Symbol Resolution                        |
+---------------------------------------------------------------------------------------------------+
| Search Priority (Modern ELF DT_RUNPATH Specification)                                             |
|  1. Binary has DT_RPATH (and NO DT_RUNPATH) ---> Deprecated! Checked BEFORE LD_LIBRARY_PATH        |
|  2. LD_LIBRARY_PATH environment variable    ---> Ignored for setuid/setgid privileged binaries    |
|  3. Binary DT_RUNPATH header ($ORIGIN/lib)  ---> Checked ONLY for direct dependencies of binary   |
|  4. /etc/ld.so.cache (parsed from ldconfig) ---> O(1) memory-mapped hash table of system paths    |
|  5. Default System Directories              ---> /lib, /lib64, /usr/lib, /usr/lib64              |
+---------------------------------------------------------------------------------------------------+
| Symbol Interposition Search Precedence (First-Match Wins across Load List)                        |
|  [ main executable ] -> [ LD_PRELOAD (.so) ] -> [ DT_NEEDED #1 ] -> [ DT_NEEDED #2 ] -> [ libc ]  |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
sequenceDiagram
    autonumber
    participant Kernel as Linux Kernel execve(2)
    participant LD as ld-linux-x86-64.so.2
    participant GOT as Global Offset Table (.got.plt)
    participant Preload as LD_PRELOAD libhook.so
    participant Libc as System libc.so.6

    Kernel->>LD: Map binary + PT_INTERP loader into VAS
    Note over LD: Parse DT_NEEDED + DT_RUNPATH + LD_PRELOAD
    LD->>Preload: mmap PT_LOAD segments (Placed BEFORE libc in symbol scope!)
    LD->>Libc: mmap PT_LOAD segments
    LD->>GOT: Initialize GOT[0..2] & lazy stub pointers
    Note over LD: Transfer control to _start -> main()
    main()->>GOT: First call to malloc@PLT
    GOT->>LD: Trampoline triggers _dl_runtime_resolve (Lazy Binding)
    LD->>Preload: Symbol lookup finds malloc in libhook.so FIRST!
    LD->>GOT: Overwrite GOT entry with Preload malloc address
    Note over GOT: Subsequent calls jump directly to hook in 1 instruction!
```

---

## 2. ELF Dynamic Segment (`Elf64_Dyn`), Program Headers & Security Guards

### A. `Elf64_Dyn` Dynamic Linking Section Tags (`<elf.h>`)

Unlike `.symtab` (which can be stripped via `strip --strip-all` without breaking execution), the `.dynamic` array (`PT_DYNAMIC`) and `.dynsym` table are mandatory at runtime and mapped into memory:

```c
#include <stdint.h>

/* 64-bit ELF Dynamic Structure Entry (Size: 16 bytes) */
typedef struct {
    int64_t  d_tag;      /* Entry discriminator tag (see DT_* constants below) */
    union {
        uint64_t d_val;  /* Integer offset into .dynstr or bitmask flag */
        uint64_t d_ptr;  /* Virtual address inside process memory */
    } d_un;
} Elf64_Dyn;

#define DT_NULL         0   /* Marks end of _DYNAMIC array */
#define DT_NEEDED       1   /* Offset in .dynstr of required shared library (e.g. "libc.so.6") */
#define DT_PLTRELSZ     2   /* Total byte size of .rela.plt relocation table */
#define DT_STRTAB       5   /* Virtual address of .dynstr string table */
#define DT_SYMTAB       6   /* Virtual address of .dynsym dynamic symbol table */
#define DT_SONAME       14  /* Shared object canonical name (e.g. "libcrypto.so.3") */
#define DT_RPATH        15  /* Legacy search path (overrides LD_LIBRARY_PATH - deprecated) */
#define DT_SYMBOLIC     16  /* Search shared object itself before global scope */
#define DT_BIND_NOW     24  /* Disable lazy binding (solve all PLT relocs before main) */
#define DT_RUNPATH      29  /* Modern search path (honors LD_LIBRARY_PATH, non-transitive) */
#define DT_FLAGS_1      0x6ffffffb
#define DF_1_NOW        0x00000001  /* Full RELRO (-Wl,-z,now): disable lazy PLT binding */
#define DF_1_PIE        0x08000000  /* Binary is a Position-Independent Executable (ASLR) */
```

### B. Dynamic Linker Kernel Auxiliary Vector (`AT_SECURE` & `AT_BASE`)

Before starting `ld-linux.so`, the kernel pushes metadata onto the initial process stack via `Elf64_auxv_t`. Crucially, if a binary has `setuid` root or Linux capabilities (`CAP_NET_RAW`), the kernel sets `AT_SECURE = 1`, instructing `ld-linux.so` to strip `LD_PRELOAD` and `LD_LIBRARY_PATH` completely so attackers cannot hijack root privileges!

```c
typedef struct {
    uint64_t a_type;     /* AT_NULL=0, AT_PHDR=3, AT_BASE=7 (ld.so load addr), AT_SECURE=23 */
    union {
        uint64_t a_val;  /* Integer value (e.g., 1 if privileged setuid/setcap process) */
    } a_un;
} Elf64_auxv_t;
```

### C. `ldconfig` Binary Cache (`struct cache_file_new`) & `dlopen` Scope Bitmasks

Scanning dozens of directories via repeated `openat(2)` system calls during every process spawn would tank shell script throughput. Running `ldconfig` pre-indexes system shared libraries into `/etc/ld.so.cache` as a single contiguous memory-mapped file:

```c
/* Header inside /etc/ld.so.cache (glibc elf/cache.c) */
struct cache_file_new {
    char     magic[17];        /* "glibc-ld.so.cache" */
    char     version[3];       /* "1.1" */
    uint32_t nlibs;            /* Total indexed shared objects */
    uint32_t len_strings;      /* Byte length of appended string pool */
    uint8_t  flags;            /* Endianness & architecture flags */
    uint8_t  unused[3];
    uint32_t extension_offset; /* Offset to extended hwcap/glibc-hwcaps metadata */
    uint32_t unused2[3];
};

/* Programmatic Runtime Loading Flags (<dlfcn.h>) */
#define RTLD_LAZY    0x00001   /* Defer PLT symbol resolution until first call */
#define RTLD_NOW     0x00002   /* Resolve all undefined symbols inside dlopen() immediately */
#define RTLD_LOCAL   0x00000   /* Symbols NOT visible to subsequently loaded modules */
#define RTLD_GLOBAL  0x00100   /* Export symbols into process-wide dynamic scope */
#define RTLD_NEXT    ((void *) -1L) /* Resolve symbol strictly after current object */
```

Additionally, the dynamic linker expands three standardized Dynamic String Tokens (DSTs) embedded inside `DT_RPATH` / `DT_RUNPATH` strings when `AT_SECURE == 0`:
- **`$ORIGIN`**: Directory containing the referencing ELF object itself (enabling relocatable application bundles like `/opt/vendor/bin/../lib`).
- **`$LIB`**: Architecture-specific library subdirectory (`lib64` on x86_64/aarch64 vs. `lib`).
- **`$PLATFORM`**: Microarchitecture identifier from `AT_PLATFORM` (e.g., `x86_64`, `haswell`, `aarch64`), allowing runtime dispatch to SIMD-tuned libraries.

---

## 3. Mathematical Formalization: PLT/GOT Latency, GNU Hash Lookup & RELRO Protection

### A. ELF Symbol Lookup Complexity: SysV Hash vs. `DT_GNU_HASH`
During startup (especially under `LD_BIND_NOW`), the dynamic loader must resolve thousands of dynamic symbols across loaded `.so` libraries.
- Legacy System V ELF `.hash` uses `elf_hash(name) % nbuckets`, requiring an average lookup cost across $L$ libraries containing $S$ average exported symbols per bucket of $\mathcal{O}(L \cdot \frac{S}{B})$ string comparisons.
- Modern GNU ELF `.gnu.hash` (`DT_GNU_HASH`) adds a **64-bit Bloom Filter** header word $W_{\text{bloom}}$ at the front of each library's hash table computed with two independent bit positions $h_1 = h \bmod 64$ and $h_2 = (h \gg \text{shift2}) \bmod 64$:
  $$\text{MayContain}(s) \iff \Big((W_{\text{bloom}} \gg h_1) \mathbin{\&} 1\Big) \land \Big((W_{\text{bloom}} \gg h_2) \mathbin{\&} 1\Big)$$
  The false-positive probability $P_{\text{fp}}$ with $k=2$ hashes per $m = 64|B_{\text{words}}|$ Bloom bits for $n$ exported symbols is:
  $$P_{\text{fp}} \approx \left(1 - e^{-2n / m}\right)^2$$
  When $\text{MayContain}(s) = \text{False}$, `ld-linux.so` immediately skips the entire `.so` library in **2 CPU cycles ($\mathcal{O}(1)$)** with zero pointer dereferences or `strcmp()` calls, cutting C++ binary startup times by over 50%.

### B. Lazy Binding Amortization vs. Full RELRO Memory Security
Let $C_{\text{resolve}}$ be the cost of `_dl_runtime_resolve` (~800 ns including string/Bloom lookup), $C_{\text{got}} \approx 1\text{ ns}$ be an indirect jump through `.got.plt`, and $K$ be the number of invocations of a dynamic library function `fn()` in a process lifetime:
- **Lazy Binding (`-Wl,-z,lazy`)**: Total cost across $K$ calls is $C_{\text{resolve}} + K \cdot C_{\text{got}}$, paying $C_{\text{resolve}}$ **only if `fn()` is actually called**, while requiring `.got.plt` pages to remain writable (`RW`) throughout runtime.
- **Full RELRO (`-Wl,-z,relro,-z,now`)**: Forces the dynamic linker to resolve all $N_{\text{plt}}$ symbols upfront ($N_{\text{plt}} \cdot C_{\text{resolve}}$ startup tax), then invokes `mprotect(got_page, size, PROT_READ)` before jumping to `main()`. Making `.got` read-only mathematically guarantees zero GOT-overwrite control-flow hijacks at runtime.

### C. Positional Interposition Order Invariant
Let the breadth-first load scope list be $\mathcal{L} = [M_0, P_1, \dots, P_r, D_1, \dots, D_k]$, where $M_0$ is the main executable, $P_i$ are `LD_PRELOAD` objects, and $D_j$ are recursive `DT_NEEDED` libraries. The global resolution mapping $\Phi(\text{sym})$ is strictly:
$$\Phi(\text{sym}) = \arg\min_{i \in \{0,\dots,|\mathcal{L}|-1\}} \Big\{ i \;\big|\; \text{sym} \in \text{Exports}(\mathcal{L}_i) \land \text{Bind}(\text{sym}, \mathcal{L}_i) \neq \text{UNDEF} \Big\}$$
Thus, `LD_PRELOAD` functions supersede identical definitions in `libc.so.6`, and `dlsym(RTLD_NEXT, "malloc")` searches the slice $\mathcal{L}[i_{\text{caller}}+1 : ]$ to chain cleanly into the real underlying implementation!

---

## 4. Compilable Systems C Implementation: `LD_PRELOAD` Memory Allocation Interceptor

The following compilable C shared library intercepts every `malloc(3)` call made by any dynamically linked binary using `LD_PRELOAD`, safely resolves the real `libc` `malloc` via `dlsym(RTLD_NEXT, ...)`, avoids recursive infinite loops inside `fprintf`, and demonstrates position-independent compilation (`-fPIC -shared`):

```c
/*
 * malloc_hook.c - Compilable LD_PRELOAD Interceptor Shared Library (.so)
 * Compile: gcc -O2 -Wall -Wextra -fPIC -shared -pthread malloc_hook.c -o libmallochook.so -ldl
 * Usage:   LD_PRELOAD=./libmallochook.so /bin/ls
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

typedef void *(*real_malloc_fn)(size_t size);

/* Thread-local guard prevents infinite recursion if dlsym/write invokes malloc */
static __thread int in_hook = 0;

void *malloc(size_t size) {
    static real_malloc_fn orig_malloc = NULL;
    if (!orig_malloc) {
        /* Search remaining DT_NEEDED libraries strictly AFTER this .so */
        orig_malloc = (real_malloc_fn)dlsym(RTLD_NEXT, "malloc");
    }

    if (in_hook || !orig_malloc) {
        return orig_malloc ? orig_malloc(size) : NULL;
    }

    in_hook = 1;
    void *ptr = orig_malloc(size);

    /* Use async-signal-safe write(2) rather than printf() to avoid stdio malloc recursion */
    char msg[128];
    int len = snprintf(msg, sizeof(msg), "[LD_PRELOAD] malloc(%zu) -> %p\n", size, ptr);
    if (len > 0) {
        ssize_t ignored = write(STDERR_FILENO, msg, (size_t)len);
        (void)ignored;
    }

    in_hook = 0;
    return ptr;
}
```

---

## 5. Production War Story: The `ldd` Code Execution Vulnerability & Transitive `DT_RUNPATH` Outage

### Incident 1: Why `ldd` Executed Malware in a CI Artifact Scanner
A container security engineering team built an automated sandbox scanner running `ldd suspicious_upload` inside a privileged build container to inspect shared library dependencies of user-uploaded ELF binaries. Within hours, an attacker uploaded a malicious ELF binary compiled with a crafted `PT_INTERP` header pointing to `/tmp/payload_runner` or an embedded `.init_array` hook triggered when `ld-linux.so` runs with `LD_TRACE_LOADED_OBJECTS=1`. Because `ldd` on glibc systems is actually a shell script that directly invokes the binary's requested dynamic interpreter (`RTLD`) with `LD_TRACE_LOADED_OBJECTS=1`, a binary specifying a malicious custom `PT_INTERP` caused the kernel to **execute attacker-controlled code** instead of tracing imports!
- **Remediation**: Replaced all `ldd` calls on untrusted binaries with static passive ELF inspection (`readelf -d binary | grep NEEDED` and `objdump -p`), which parses headers without ever invoking `execve`.

### Incident 2: Broken Third-Party C++ Plugin After Migrating from `RPATH` to `RUNPATH`
During a toolchain upgrade to Ubuntu 22.04, GNU `ld` flipped its default from `--disable-new-dtags` (`DT_RPATH`) to `--enable-new-dtags` (`DT_RUNPATH`). Immediately, an enterprise application (`app`) failed to start when loading plugin `libvision.so`, even though `app` was linked with `-Wl,-rpath=/opt/vendor/lib` containing `libcuda_helper.so`!
- **Root Cause**: `DT_RPATH` applies **transitively** to dependencies of dependencies (`app -> libvision.so -> libcuda_helper.so`), whereas `DT_RUNPATH` applies **strictly non-transitively** ONLY to direct `DT_NEEDED` libraries of the binary declaring it. Because `libvision.so` itself lacked its own `DT_RUNPATH`, `ld-linux.so` ignored `/opt/vendor/lib` when loading `libcuda_helper.so`.
- **Remediation**: Rebuilt `libvision.so` with `-Wl,-rpath,'$ORIGIN'` so relative paths resolve locally per shared library, verified cleanly via `readelf -d libvision.so`.

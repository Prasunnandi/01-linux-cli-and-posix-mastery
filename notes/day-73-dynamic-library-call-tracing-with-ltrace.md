# Day 73: Dynamic Library Call Tracing with ltrace

While `strace` monitors the boundary between user space and the Linux kernel, a significant portion of application logic, protocol parsing, memory management, and cryptographic transformations executes entirely in user space within dynamically linked shared objects (`.so` libraries, such as `libc.so`, `libssl.so`, or `libpthread.so`). The `ltrace` utility intercepts and logs these dynamic library calls. To utilize user-space tracing safely and understand modern binary execution, a systems engineer must master the mechanics of the Procedure Linkage Table (PLT), the Global Offset Table (GOT), and dynamic symbol resolution.

---

## 1. Dynamic Linking, The PLT, and The GOT

In dynamically linked Executable and Linkable Format (ELF) binaries, the compiler and linker do not hardcode absolute virtual memory addresses for external library functions (e.g. `malloc`, `printf`, `SSL_read`). Because shared libraries are loaded at randomized base addresses via Address Space Layout Randomization (ASLR), references to external functions must be resolved at runtime.

The ELF specification achieves Position Independent Execution (PIE) via two coordinated data structures:
1. **Global Offset Table (GOT)**: An array of pointers residing in a writable data segment (`.got.plt`). Each entry holds the absolute runtime address of an external function once resolved.
2. **Procedure Linkage Table (PLT)**: A sequence of small executable stubs residing in the read-only text segment (`.plt`). Each stub acts as an indirect jump springboard through the corresponding GOT entry.

### Lazy Binding Workflow (`_dl_runtime_resolve`)

By default (unless compiled with `-Wl,-z,now` for immediate full RELRO), Linux utilizes **lazy binding**, deferring symbol lookup until the very first time a function is invoked:

```text
[1st Call to puts()]
Caller ---> puts@plt:
              1. jmp *GOT[puts]  -----> Points back to puts@plt + 6
              2. push $reloc_index
              3. jmp .plt[0]     -----> Invokes dynamic linker (_dl_runtime_resolve)
                                         |
                                         V
                               Dynamic Linker searches libc.so,
                               finds absolute address of puts(),
                               and overwrites GOT[puts] with real address!

[2nd Call to puts()]
Caller ---> puts@plt:
              1. jmp *GOT[puts]  -----> Jumps directly to real puts() in libc!
```

---

## 2. Kernel & Dynamic Linker C Data Structures

The Linux dynamic linker (`ld-linux.so`) maintains an internal linked list of all loaded shared libraries using `struct link_map`, defined in `<link.h>`:

```c
#include <link.h>
#include <elf.h>
#include <stdint.h>

/*
 * struct link_map - Doubly-linked list node for loaded shared objects
 * Found in the dynamic linker's internal rendezvous structure (_r_debug)
 */
struct link_map {
    Elf64_Addr l_addr;          /* Offset:  0, Size: 8 bytes - Base address difference */
    char *l_name;               /* Offset:  8, Size: 8 bytes - Absolute library pathname */
    Elf64_Dyn *l_ld;            /* Offset: 16, Size: 8 bytes - Pointer to .dynamic section */
    struct link_map *l_next;    /* Offset: 24, Size: 8 bytes - Next loaded library */
    struct link_map *l_prev;    /* Offset: 32, Size: 8 bytes - Previous loaded library */
};

/*
 * Elf64_Rela - Relocation entry with explicit addend
 * Specifies which GOT slot requires patching by the dynamic linker
 */
typedef struct {
    Elf64_Addr r_offset;        /* Offset:  0, Size: 8 bytes - Virtual address of GOT entry */
    Elf64_Xword r_info;         /* Offset:  8, Size: 8 bytes - Relocation type and symbol index */
    Elf64_Sxword r_addend;      /* Offset: 16, Size: 8 bytes - Explicit constant addend */
} Elf64_Rela;

/*
 * Elf64_Sym - Symbol table entry in .dynsym
 */
typedef struct {
    Elf64_Word st_name;         /* Offset:  0, Size: 4 bytes - String table index */
    unsigned char st_info;      /* Offset:  4, Size: 1 byte  - Symbol type and binding */
    unsigned char st_other;     /* Offset:  5, Size: 1 byte  - Symbol visibility */
    Elf64_Section st_shndx;     /* Offset:  6, Size: 2 bytes - Section table index */
    Elf64_Addr st_value;        /* Offset:  8, Size: 8 bytes - Symbol value / offset */
    Elf64_Xword st_size;        /* Offset: 16, Size: 8 bytes - Symbol size in bytes */
} Elf64_Sym;
```

---

## 3. How ltrace Intercepts Calls: Software Breakpoints (`INT 3`)

Unlike `strace`, which traps at the kernel system call boundary, `ltrace` operates entirely in user space. How does it know when an application calls a shared library function?

`ltrace` uses the x86 `INT 3` software breakpoint instruction (opcode `0xCC`):

1. **Breakpoint Injection**: `ltrace` parses the target binary's ELF relocation table (`.rela.plt`). For every dynamic symbol it wishes to trace, it finds the entry point in the PLT stub.
2. **Opcode Replacement**: Using `ptrace(PTRACE_POKETEXT)`, `ltrace` reads the original instruction byte at the target address and overwrites it with `0xCC` (`INT 3`).
3. **Execution Trap**: When the tracee calls the function, the CPU hits `0xCC`, raises a `SIGTRAP` interrupt, and stops the tracee.
4. **Log & Step-Over**:
   - `ltrace` catches the `SIGTRAP` via `waitpid()`.
   - It decodes the function arguments from CPU registers (`rdi`, `rsi`, `rdx`, `rcx`, `r8`, `r9`).
   - It writes the original opcode byte back to memory using `PTRACE_POKETEXT`.
   - It steps the tracee forward by one instruction (`PTRACE_SINGLESTEP`).
   - It re-inserts the `0xCC` breakpoint so future invocations are trapped.
   - It resumes normal execution with `PTRACE_CONT`.

### Mathematical Derivation of Breakpoint Overhead

Let $t_{\text{call}}$ represent the time required for a native user-space function call via indirect jump:
$$t_{\text{call}} \approx 1 \text{ to } 3 \text{ nanoseconds}$$

When intercepted by `ltrace`, the cost includes:
$$t_{\text{ltrace}} = t_{\text{trap}} + t_{\text{waitpid}} + (2 \times t_{\text{poketext}}) + t_{\text{singlestep}} + (2 \times t_{\text{context\_switch}})$$
$$t_{\text{ltrace}} \approx 15 \text{ to } 35 \text{ microseconds } (15,000 - 35,000\text{ ns})$$

The slowdown ratio $S_{\text{lib}}$ is:
$$S_{\text{lib}} = \frac{t_{\text{ltrace}}}{t_{\text{call}}} \approx \frac{25,000\text{ ns}}{2.5\text{ ns}} \approx 10,000\times \text{ slowdown}$$

For functions called in tight loops (such as `strlen`, `memcpy`, or `malloc`), attaching `ltrace` causes extreme CPU overhead and process freeze.

---

## 4. Production Runbook: Tracing Dynamic Library Calls

### 1. Tracing Specific Shared Library Calls
Never trace all libraries simultaneously on high-traffic binaries. Filter by function symbol:
```bash
# Trace only memory allocation calls
ltrace -e malloc+free+calloc+realloc -p $(pgrep my_daemon)

# Trace OpenSSL cryptographic functions
ltrace -e SSL_read+SSL_write+SSL_connect -p $(pgrep my_proxy)
```

### 2. Demangling C++ Symbols (`-C`)
By default, `ltrace` displays raw mangled symbol names (e.g. `_ZN7MyClass8doActionEi`). Use `-C` to automatically demangle them into human-readable C++ signatures:
```bash
ltrace -C -p $(pgrep cpp_backend)
```

### 3. Displaying Call Execution Times (`-T`) and Summaries (`-c`)
Aggregate library call counts, errors, and time spent inside shared object functions:
```bash
ltrace -c -p $(pgrep my_daemon)
```
Sample output:
```text
% time     seconds  usecs/call     calls      function
------ ----------- ----------- --------- --------------------
 62.40    0.124800          12     10400 malloc
 28.10    0.056200           5     10400 free
  9.50    0.019000           1     15200 strlen
------ ----------- ----------- --------- --------------------
100.00    0.200000                 36000 total
```

---

## 5. Compilable C Implementation: Function Interposition via LD_PRELOAD

While `ltrace` uses `ptrace` and breakpoints, the standard production approach for high-performance dynamic library interception without context-switch overhead is **function interposition** via `LD_PRELOAD`.

The following C program compiles into a shared library that hooks `malloc()` and `free()`, measuring active memory allocation in real time:

```c
/*
 * mem_hook.c - High-performance user-space dynamic library call interceptor
 * Compile shared object with: gcc -O2 -Wall -Wextra -fPIC -shared mem_hook.c -o libmem_hook.so -ldl
 * Test execution with: LD_PRELOAD=./libmem_hook.so /bin/ls
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <dlfcn.h>
#include <unistd.h>
#include <stdint.h>

/* Function pointer types for original glibc functions */
static void *(*real_malloc)(size_t size) = NULL;
static void (*real_free)(void *ptr) = NULL;

static int in_hook = 0;
static uint64_t total_allocated_bytes = 0;
static uint64_t total_malloc_calls = 0;

/* Constructor executed upon shared object initialization */
__attribute__((constructor))
static void init_hook(void) {
    /* Resolve real glibc symbols using RTLD_NEXT */
    real_malloc = dlsym(RTLD_NEXT, "malloc");
    real_free = dlsym(RTLD_NEXT, "free");

    if (!real_malloc || !real_free) {
        char msg[] = "[-] Failed to resolve real glibc symbols!\n";
        write(STDERR_FILENO, msg, sizeof(msg) - 1);
        _exit(1);
    }
}

/* Interposed malloc hook */
void *malloc(size_t size) {
    if (!real_malloc) {
        /* Minimal temporary static buffer during early startup */
        static char temp_buf[4096];
        return temp_buf;
    }

    /* Prevent recursive hook loops */
    if (in_hook) {
        return real_malloc(size);
    }

    in_hook = 1;
    total_allocated_bytes += size;
    total_malloc_calls++;

    void *ptr = real_malloc(size);

    /* Output telemetry without calling printf (which itself calls malloc) */
    char buf[128];
    int len = snprintf(buf, sizeof(buf), "[Hook] malloc(%zu) = %p | Total Calls: %lu\n",
                       size, ptr, total_malloc_calls);
    if (len > 0) {
        write(STDERR_FILENO, buf, len);
    }

    in_hook = 0;
    return ptr;
}

/* Interposed free hook */
void free(void *ptr) {
    if (!real_free) {
        return;
    }
    real_free(ptr);
}
```

---

## 6. Production War Story: The Silent Thread-Lock Deadlock in OpenSSL

### The Incident
A distributed financial transaction validator written in C++ running across a 48-node Kubernetes cluster suffered sudden freeze events. At irregular intervals, individual worker pods stopped responding to gRPC health checks. CPU usage dropped to $0\%$, network connections hung indefinitely, and the operating system reported the processes in the sleeping interruptible state (`S`).

Attaching `strace` revealed that the process was completely silent: no system calls were being made. The process was stuck entirely in user space.

### The Investigation
Because `strace` showed no kernel interactions, an engineer attached `ltrace` to inspect user-space shared library calls:
```bash
ltrace -e "CRYPTO_*+pthread_*" -p $(pgrep validator_pod)
```

The output captured the exact instant of the hang:
```text
Thread 12: CRYPTO_THREAD_lock_new() = 0x7f9a1002
Thread 12: CRYPTO_THREAD_write_lock(0x7f9a1002) = 1
Thread 12: malloc(4096) = 0x7f9a1005
Thread 8 : CRYPTO_THREAD_write_lock(0x7f9a1002) <unfinished ...>
```

Thread 8 was stalled waiting for a write lock on OpenSSL's internal cryptographic state context (`0x7f9a1002`), which was held by Thread 12.

Further investigation into Thread 12 revealed why it never released the lock:
```text
Thread 12: malloc(4096)
Thread 12: ... glibc arena lock contention ...
Thread 12: pthread_mutex_lock(arena_lock) <unfinished ...>
```

### The Root Cause
The application had inadvertently created an **ABBA circular lock inversion** between two separate dynamic libraries:
1. Thread 8 acquired the glibc memory allocation `arena_lock`, and then called an OpenSSL function that attempted to acquire the OpenSSL `CRYPTO_THREAD_write_lock`.
2. Simultaneously, Thread 12 held the OpenSSL `CRYPTO_THREAD_write_lock`, and inside that critical section called `malloc()`, which attempted to acquire the glibc `arena_lock`.

Both threads were waiting for each other in user space. Because neither thread was blocked in a kernel system call (they were spinning/waiting on user-space fast-path futexes), `strace` saw nothing.

### The Remediation
The engineering team redesigned the transaction validator to initialize thread-local cryptographic contexts (`EVP_CIPHER_CTX_new`) outside of memory-allocation critical sections, and pre-allocated cryptographic buffers during thread bootstrap. This eliminated nested memory allocations while holding OpenSSL locks, preventing deadlock conditions.

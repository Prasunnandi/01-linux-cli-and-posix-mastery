# Day 78: Memory Leak Hunting: Valgrind & ASan

In low-level systems programming with C and C++, manual memory management grants exceptional performance and hardware control. However, it also introduces the most insidious classes of software bugs: spatial memory violations (buffer overflows, off-by-one writes), temporal memory violations (use-after-free, double-free), and gradual resource leaks (unreferenced heap allocations). To eliminate memory corruption before software reaches production, systems engineers rely on two distinct instrumentation paradigms: **AddressSanitizer (ASan)** (compiler-instrumented shadow memory) and **Valgrind Memcheck** (dynamic binary instrumentation).

---

## 1. Comparing the Detection Paradigms: ASan vs. Valgrind Memcheck

While both tools detect invalid memory dereferences and leaks, their underlying architectures, performance characteristics, and deployment workflows differ fundamentally:

| Feature | AddressSanitizer (ASan) | Valgrind Memcheck |
| :--- | :--- | :--- |
| **Instrumentation Point** | Compile-time via LLVM / GCC (`-fsanitize=address`) | Runtime via JIT Dynamic Binary Instrumentation (DBI) |
| **Binary Modification** | Requires recompilation from source code | Operates on unmodified release binaries |
| **Performance Overhead** | $\approx 2\times$ CPU slowdown, $\approx 2\times$ memory overhead | $\approx 20\times - 50\times$ CPU slowdown, $\approx 4\times$ memory overhead |
| **Primary Mechanism** | Direct Shadow Memory mapping ($8:1$) and Redzone Poisoning | Synthetic CPU emulator (VEX IR) with two-state shadow bits (V-bits & A-bits) |
| **Use Case** | Continuous Integration, unit testing, fuzzing, canary nodes | Post-mortem analysis on proprietary third-party binaries |

---

## 2. AddressSanitizer (ASan) Architecture & Shadow Memory

The core innovation of AddressSanitizer is **Shadow Memory**. Every 8 bytes of application virtual address space are mapped directly to exactly **1 byte of shadow memory**.

### Mathematical Mapping Formula

On 64-bit Linux architectures, the virtual address space is $2^{48}$ bytes ($256\text{ TB}$). ASan reserves an uninterrupted virtual memory region of $2^{45}$ bytes ($32\text{ TB}$) for shadow memory:

$$\text{Shadow Address} = (\text{Application Address} \gg 3) + \text{Offset}$$
$$\text{Where } \text{Offset} = \text{0x7fff8000} \text{ (on 32-bit)} \quad\text{or}\quad \text{0x00007fff8000} \text{ (on 64-bit)}$$

Because 8 bytes map to 1 byte, the shadow memory consumes:
$$\text{Shadow Overhead} = \frac{1}{8} = 12.5\% \text{ of virtual address space}$$

```text
[ Application Address Space (8 Bytes) ]  ----( >> 3 ) + Offset---->  [ Shadow Byte (1 Byte) ]
  Address: 0x100000000 to 0x100000007                                   Shadow: 0x20000000
```

### Shadow Byte Poison Values

The single shadow byte encodes the accessibility of the corresponding 8 application bytes:

| Shadow Byte Value | Meaning |
| :--- | :--- |
| **`0x00`** | All 8 bytes are valid, allocated, and readable/writable |
| **`0x01` - `0x07`** | First $k$ bytes are valid; the remaining $8 - k$ bytes are poisoned (e.g. unaligned allocation end) |
| **`0xFA`** | Heap Left Redzone (buffer boundary guard) |
| **`0xFB`** | Heap Right Redzone (buffer overflow guard) |
| **`0xFD`** | Freed Memory (Use-After-Free guard) |
| **`0xF1` / `0xF2` / `0xF3`** | Stack Left/Mid/Right Redzones |

### Compiler Instrumentation of Memory Accesses

When compiling with `-fsanitize=address`, the compiler transforms every memory dereference (`*ptr`):

```c
/* Original Code */
*ptr = 42;

/* ASan Instrumented Code */
char *shadow_address = (char *)(((uintptr_t)ptr >> 3) + 0x7fff8000);
if (*shadow_address != 0) {
    if (unlikely(*shadow_address <= ((uintptr_t)ptr & 7))) {
        __asan_report_error(ptr);
    }
}
*ptr = 42;
```

---

## 3. Valgrind Memcheck Architecture & VEX IR

Unlike ASan, Valgrind does not modify source code. It disassembles machine code at runtime into an architecture-neutral intermediate language called **VEX IR**, instruments memory operations, and JIT-compiles back to host machine code.

Memcheck maintains two separate shadow bitfields for every bit in the system:
1. **A-Bits (Addressability Bits)**: 1 bit per byte of memory indicating whether the address is valid to read/write. Memory allocated by `malloc()` has A-bits set to 1; unallocated memory or freed memory has A-bits set to 0.
2. **V-Bits (Value Validity Bits)**: 1 bit per bit of data indicating whether the bit has been initialized with a known value. Accessing uninitialized memory does not trigger an immediate error; rather, undefined values propagate through calculations until used in a conditional jump (`if (uninit_val)`), at which point Valgrind emits `Conditional jump or move depends on uninitialised value(s)`.

---

## 4. Kernel & Runtime C Data Structures

AddressSanitizer replaces the standard C library allocator with its own custom quarantine allocator. When `malloc(size)` is called, it surrounds the allocation with **poisoned redzones**:

```c
#include <stdint.h>
#include <stddef.h>

/*
 * struct asan_chunk_header - Metadata preceding every heap allocation
 */
struct asan_chunk_header {
    size_t   user_requested_size;   /* Offset:  0, Size: 8 bytes */
    size_t   alloc_tid;             /* Offset:  8, Size: 8 bytes - Allocating Thread ID */
    size_t   free_tid;              /* Offset: 16, Size: 8 bytes - Deallocating Thread ID */
    uint32_t alloc_stack_id;        /* Offset: 24, Size: 4 bytes - Call stack backtrace ID */
    uint32_t free_stack_id;         /* Offset: 28, Size: 4 bytes */
    uint8_t  redzone_padding[32];   /* Offset: 32, Size: 32 bytes - Poisoned boundary (0xFA) */
};

/*
 * Memory layout of an ASan Heap Allocation:
 * [ Redzone Header (32B) ][ User Payload (N Bytes) ][ Redzone Trailer (32B) ]
 *   Shadow: 0xFA 0xFA        Shadow: 0x00 ... 0x0k      Shadow: 0xFB 0xFB
 */
```

When an application reads or writes even 1 byte past `user_requested_size`, it strikes the poisoned right redzone (`0xFB`), triggering an immediate crash with an exact stack trace.

---

## 5. Production Runbook: Hunting Memory Leaks & Corruptions

### 1. Compiling and Executing with AddressSanitizer
Compile with debugging symbols and ASan flags:
```bash
gcc -O1 -g -fsanitize=address -fno-omit-frame-pointer my_server.c -o my_server
```

Configure ASan runtime options via environment variables:
```bash
# Enable memory leak detection upon process exit and quarantine freed memory
export ASAN_OPTIONS="detect_leaks=1:quarantine_size_mb=256:log_path=asan_report"
./my_server
```

Sample ASan crash report for a Buffer Overflow:
```text
=================================================================
==41201==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x602000000030
WRITE of size 4 at 0x602000000030 thread T0
    #0 0x40124a in process_data /opt/src/my_server.c:42
    #1 0x401301 in main /opt/src/my_server.c:65

0x602000000030 is located 0 bytes to the right of 32-byte region [0x602000000010,0x602000000030)
allocated by thread T0 here:
    #0 0x7f9a10 in malloc (/lib/x86_64-linux-gnu/libasan.so.5+0xe8)
    #1 0x401210 in main /opt/src/my_server.c:60

Shadow bytes around the buggy address:
  0x602000000000: fa fa 00 00 00 00 [fb] fb fb fb fb fb fb fb fb fb
Shadow byte legend (one shadow byte represents 8 application bytes):
  Addressable:           00
  Heap left redzone:     fa
  Heap right redzone:    fb
=================================================================
```

### 2. Hunting Unmodified Binaries with Valgrind Memcheck
For pre-compiled binaries or external dependencies where source code is unavailable:
```bash
valgrind --tool=memcheck --leak-check=full --show-leak-kinds=all --track-origins=yes ./my_server
```

---

## 6. Compilable C Implementation: Vulnerability Reproduction Harness

The following C program provides an automated test harness demonstrating the three classic memory corruptions: Heap Buffer Overflow, Use-After-Free, and Memory Leaks.

```c
/*
 * memory_bug_harness.c - Demonstrates ASan / Valgrind detection capabilities
 * Compile without ASan: gcc -O2 -Wall -Wextra memory_bug_harness.c -o memory_bug_harness
 * Compile with ASan   : gcc -O1 -g -fsanitize=address -fno-omit-frame-pointer memory_bug_harness.c -o memory_bug_harness_asan
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

/* Demonstrates a Heap Buffer Overflow */
static void trigger_heap_overflow(void) {
    printf("[*] Running Heap Buffer Overflow test...\n");
    int *array = malloc(10 * sizeof(int));
    if (!array) return;

    /* Off-by-one out-of-bounds write: index 10 is 4 bytes beyond allocation */
    array[10] = 999;
    printf("[+] Wrote array[10]=%d (Memory corrupted if uninstrumented)\n", array[10]);

    free(array);
}

/* Demonstrates Use-After-Free */
static void trigger_use_after_free(void) {
    printf("[*] Running Use-After-Free test...\n");
    char *buffer = malloc(64);
    if (!buffer) return;

    strncpy(buffer, "Secret Token: 0x994821", 63);
    free(buffer);

    /* Illegal read of deallocated memory */
    printf("[+] Read from freed buffer: %s (Dangling pointer)\n", buffer);
}

/* Demonstrates a Memory Leak */
static void trigger_memory_leak(void) {
    printf("[*] Running Memory Leak test...\n");
    for (int i = 0; i < 5; i++) {
        char *leak_block = malloc(1024);
        if (leak_block) {
            snprintf(leak_block, 1024, "Session #%d active", i);
            /* Lost reference without calling free() */
        }
    }
    printf("[+] Leaked 5x 1024 bytes of heap memory.\n");
}

int main(int argc, char *argv[]) {
    printf("[+] Initializing Memory Bug Harness...\n");

    if (argc < 2) {
        printf("Usage: %s <overflow|uaf|leak>\n", argv[0]);
        return 1;
    }

    if (strcmp(argv[1], "overflow") == 0) {
        trigger_heap_overflow();
    } else if (strcmp(argv[1], "uaf") == 0) {
        trigger_use_after_free();
    } else if (strcmp(argv[1], "leak") == 0) {
        trigger_memory_leak();
    } else {
        fprintf(stderr, "Unknown test: %s\n", argv[1]);
        return 1;
    }

    printf("[*] Harness test completed.\n");
    return 0;
}
```

---

## 7. Production War Story: The 50MB/Hour Nightly OOM Killer Outage

### The Incident
A high-throughput API gateway written in C and handling $80,000\text{ requests/second}$ began experiencing nightly service restarts. Every morning between 03:00 and 05:00, the Linux Out-Of-Memory (OOM) killer terminated the master process:
```text
kernel: [142018.910210] Out of memory: Kill process 12401 (api_gateway) score 920 or sacrifice child
kernel: [142018.910215] Killed process 12401 (api_gateway) total-vm:32810240kB, anon-rss:31457280kB
```

Over a 24-hour cycle, the process memory footprint grew at a steady, linear rate of **$50\text{ MB per hour}$**, culminating in process termination once the host's 32 GB RAM was exhausted.

### The Investigation
Running Valgrind in production was impossible: the $30\times$ CPU slowdown reduced throughput to unviable levels.

The team deployed a canary server compiled with AddressSanitizer and leak detection enabled:
```bash
export ASAN_OPTIONS="detect_leaks=1:leak_check_at_exit=true:log_path=/var/log/asan_leak"
```

The team routed $1\%$ of live production traffic to the canary node for 2 hours, then gracefully shut down the service to trigger the ASan leak check report.

### The Root Cause
The ASan leak report pinpointed the exact allocation call stack:
```text
Direct leak of 104857600 byte(s) in 25600 object(s) allocated from:
    #0 0x7f9a10 in malloc (/lib/x86_64-linux-gnu/libasan.so.5+0xe8)
    #1 0x408210 in parse_http_custom_headers /opt/src/http_parser.c:182
    #2 0x409110 in handle_client_request /opt/src/server.c:94
```

Looking at `http_parser.c`:
```c
char *header_val = malloc(len + 1);
strncpy(header_val, val_start, len);
if (strcmp(header_name, "X-Trace-ID") == 0) {
    record_trace_telemetry(header_val);
    /* Missing free(header_val)! */
    return;
}
```
Every incoming HTTP request containing the `X-Trace-ID` header allocated a 4 KB buffer that was never freed. With approximately 12,000 trace-enabled requests per hour, this leaked exactly:
$$12,000 \times 4\text{ KB} \approx 48\text{ MB per hour}$$

### The Remediation
The developer added `free(header_val)` before returning from the function. The canary build confirmed zero leaks, memory consumption flattened to a constant 450 MB under peak load, and the nightly OOM-killer crashes ceased permanently.

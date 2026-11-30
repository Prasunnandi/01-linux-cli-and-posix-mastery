# Day 75: eBPF Architecture: VM, Verifier & Hash Maps

Extended Berkeley Packet Filter (eBPF) represents the most significant architectural evolution of the Linux kernel in the modern era. Originally created as cBPF (classic BPF) to filter network packets for `tcpdump`, eBPF transforms the Linux kernel into a programmable runtime engine. By executing sandboxed, event-driven bytecode directly inside the kernel at native JIT-compiled speeds without changing kernel source code or loading unverified kernel modules, eBPF powers state-of-the-art networking (Cilium), observability (BCC, bpftrace, Pixie), and security enforcement (Tetragon, Falco).

---

## 1. The eBPF Execution Model & Virtual Machine

The eBPF virtual machine is a RISC-style 64-bit register machine embedded directly within the Linux kernel.

### The eBPF Register Architecture

The eBPF VM provides **eleven 64-bit general-purpose registers** (`R0` through `R10`):

| Register | Purpose | Calling Convention / Semantics |
| :--- | :--- | :--- |
| **`R0`** | Function Return Value | Stores the exit code of the eBPF program or return value of kernel helper calls |
| **`R1` - `R5`** | Function Arguments | Pass arguments into kernel helper functions; caller-saved scratch registers |
| **`R6` - `R9`** | Callee-Saved Registers | Preserved across kernel helper function invocations |
| **`R10`** | Frame Pointer | Read-only pointer to the 512-byte eBPF stack frame |

### The Kernel Execution Lifecycle

```text
[User Space]  clang / llvm  --->  eBPF Bytecode (.o ELF)
                                          |
                                    sys_bpf(BPF_PROG_LOAD)
                                          |
[Kernel Space]                            V
                              +-----------------------+
                              |   eBPF In-Kernel      |  Rejects unbounded loops,
                              |      Verifier         |  uninitialized memory,
                              +-----------------------+  and out-of-bounds pointers
                                          | Passes verification
                                          V
                              +-----------------------+
                              |   eBPF JIT Compiler   |  Translates eBPF bytecode
                              +-----------------------+  to native machine code (x86_64)
                                          |
                                          V
                              [ Hook Attachment Point ]  kprobes, tracepoints,
                                          |              XDP, cgroups, tc
                                          V
                              +-----------------------+
                              |    eBPF Maps          |  Bidirectional shared state
                              | (Hash, Array, RingBuf)|  between kernel and user space
                              +-----------------------+
```

---

## 2. Kernel C Data Structures & Binary Instruction Encoding

All interactions with eBPF programs and maps occur through the single multiplexed `bpf(2)` system call (`__NR_bpf`).

### `struct bpf_insn` (8-Byte Instruction Format)

Every eBPF instruction is exactly 8 bytes (64 bits) wide, defined in `<linux/bpf.h>`:

```c
#include <linux/bpf.h>
#include <stdint.h>

/*
 * struct bpf_insn - 64-bit eBPF instruction encoding
 * Memory layout:
 * [ opcode: 8 bits ][ dst_reg: 4 bits ][ src_reg: 4 bits ][ off: 16 bits ][ imm: 32 bits ]
 */
struct bpf_insn {
    uint8_t  code;              /* Offset: 0, Size: 1 byte  - Operation code (class, mode, size) */
    uint8_t  dst_reg:4,         /* Offset: 1, Bits: 0..3    - Destination register (R0..R10) */
             src_reg:4;         /* Offset: 1, Bits: 4..7    - Source register (R0..R10) */
    int16_t  off;               /* Offset: 2, Size: 2 bytes - Signed offset for memory/jump */
    int32_t  imm;               /* Offset: 4, Size: 4 bytes - 32-bit signed immediate constant */
}; /* Total Size: 8 bytes */
```

### `union bpf_attr` (System Call Command Attributes)

When calling `bpf(int cmd, union bpf_attr *attr, unsigned int size)`, user space passes `union bpf_attr`:

```c
union bpf_attr {
    /* Used for BPF_MAP_CREATE */
    struct {
        uint32_t map_type;      /* BPF_MAP_TYPE_HASH, BPF_MAP_TYPE_ARRAY, etc. */
        uint32_t key_size;      /* Key size in bytes */
        uint32_t value_size;    /* Value size in bytes */
        uint32_t max_entries;   /* Maximum number of elements */
        uint32_t map_flags;     /* BPF_F_NO_PREALLOC, etc. */
    };

    /* Used for BPF_PROG_LOAD */
    struct {
        uint32_t     prog_type;     /* BPF_PROG_TYPE_KPROBE, BPF_PROG_TYPE_XDP */
        uint32_t     insn_cnt;      /* Number of instructions */
        uint64_t     insns;         /* Pointer to struct bpf_insn array */
        uint64_t     license;       /* Pointer to license string (e.g. "GPL") */
        uint32_t     log_level;     /* Verifier log verbosity */
        uint32_t     log_size;      /* Size of user verifier log buffer */
        uint64_t     log_buf;       /* Pointer to user verifier log buffer */
        uint32_t     kern_version;  /* Kernel version */
    };

    /* Used for BPF_MAP_LOOKUP_ELEM / BPF_MAP_UPDATE_ELEM */
    struct {
        uint32_t map_fd;
        uint64_t key;
        union {
            uint64_t value;
            uint64_t next_key;
        };
        uint64_t flags;
    };
};
```

---

## 3. Mathematical Foundations: The eBPF Verifier & Directed Acyclic Graphs

The Linux kernel cannot allow arbitrary, unverified machine code to execute in ring-0 kernel context. A rogue program could trigger a kernel panic, leak sensitive memory, or enter an infinite loop that locks the CPU core.

### State Space Exploration via Directed Acyclic Graphs (DAG)

The eBPF Verifier parses the program as a Control Flow Graph (CFG). To guarantee termination, the verifier requires the CFG to be a **Directed Acyclic Graph (DAG)** or contain bounded loops whose termination can be mathematically proven.

Let $V$ represent the set of basic blocks and $E$ represent the conditional and unconditional branch jumps. The verifier traverses all execution paths:
$$\text{Path Complexity} \le 1,000,000 \text{ verified instructions (Kernel 5.2+)}$$

For every basic block and register $R_i$, the verifier tracks abstract intervals of possible values:
$$R_i \in [\text{min\_val}, \text{max\_val}], \quad R_i.\text{type} \in \{\text{SCALAR}, \text{PTR\_TO\_STACK}, \text{PTR\_TO\_MAP\_VALUE}, \text{PTR\_TO\_CTX}\}$$

### Memory Safety & Pointer Arithmetic Verification

When an instruction performs pointer arithmetic (e.g. accessing a map value):
$$\text{Target Pointer} = \text{Base Pointer} + \text{Offset}$$

The verifier checks whether the computed offset lies strictly within the allocated bounds $[0, S_{\text{value}}]$:
$$\forall \text{ offset } \in [o_{\min}, o_{\max}], \quad 0 \le \text{Target Pointer} \le S_{\text{value}} - \text{Access Size}$$

If an execution path exists where the upper bound $o_{\max} + \text{Access Size} > S_{\text{value}}$, the verifier rejects the entire program with an error (e.g. `invalid access to map value, off=64 size=8`).

---

## 4. eBPF Maps: Shared State Between Kernel and User Space

eBPF programs cannot call standard C library functions or allocate arbitrary heap memory. To store state and communicate with user-space monitoring daemons, eBPF programs use **eBPF Maps**:

| Map Type (`bpf_map_type`) | Time Complexity | Memory Behavior | Common Use Cases |
| :--- | :--- | :--- | :--- |
| **`BPF_MAP_TYPE_HASH`** | $O(1)$ amortized lookup | Dynamic or pre-allocated hash table | Keyed metrics, session tracking, IP rate-limiting |
| **`BPF_MAP_TYPE_ARRAY`** | $O(1)$ constant time | Pre-allocated fixed-size contiguous array | Global configuration, dense ID tables, per-CPU stats |
| **`BPF_MAP_TYPE_RINGBUF`** | $O(1)$ lockless circular | Lockless multi-producer single-consumer ring buffer | High-frequency event streaming to user space |

### Kernel Helper APIs

Inside eBPF C code, maps are accessed using kernel helper functions:
- `void *bpf_map_lookup_elem(struct bpf_map *map, const void *key);`
- `long bpf_map_update_elem(struct bpf_map *map, const void *key, const void *value, uint64_t flags);`
- `long bpf_map_delete_elem(struct bpf_map *map, const void *key);`

---

## 5. Compilable C Implementation: Raw eBPF Program Loader & Map Manager

The following compilable C program demonstrates how to create a BPF hash map, load a raw eBPF program into the kernel using `sys_bpf`, and read map state without high-level external frameworks.

```c
/*
 * ebpf_raw_loader.c - Standalone eBPF Program and Map Manager
 * Compile with: gcc -O2 -Wall -Wextra -pthread ebpf_raw_loader.c -o ebpf_raw_loader
 * Execute with: sudo ./ebpf_raw_loader
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdint.h>
#include <sys/syscall.h>
#include <linux/bpf.h>
#include <errno.h>

/* Wrapper for sys_bpf system call */
static int sys_bpf(int cmd, union bpf_attr *attr, unsigned int size) {
    return (int)syscall(__NR_bpf, cmd, attr, size);
}

int main(void) {
    printf("[+] Initializing raw eBPF Map and Virtual Machine Program...\n");

    /* Step 1: Create an eBPF Hash Map (Key: uint32_t, Value: uint64_t, Max: 1024) */
    union bpf_attr map_attr;
    memset(&map_attr, 0, sizeof(map_attr));
    map_attr.map_type = BPF_MAP_TYPE_HASH;
    map_attr.key_size = sizeof(uint32_t);
    map_attr.value_size = sizeof(uint64_t);
    map_attr.max_entries = 1024;

    int map_fd = sys_bpf(BPF_MAP_CREATE, &map_attr, sizeof(map_attr));
    if (map_fd < 0) {
        if (errno == EPERM) {
            fprintf(stderr, "[-] Note: Creating eBPF maps requires root or CAP_BPF.\n");
            return 1;
        }
        perror("[-] BPF_MAP_CREATE failed");
        return 1;
    }
    printf("[+] Created eBPF Hash Map (fd=%d)\n", map_fd);

    /* Step 2: Populate an element in the map from user space */
    uint32_t key = 42;
    uint64_t initial_val = 1000;
    union bpf_attr update_attr;
    memset(&update_attr, 0, sizeof(update_attr));
    update_attr.map_fd = map_fd;
    update_attr.key = (uint64_t)&key;
    update_attr.value = (uint64_t)&initial_val;
    update_attr.flags = BPF_ANY;

    if (sys_bpf(BPF_MAP_UPDATE_ELEM, &update_attr, sizeof(update_attr)) < 0) {
        perror("[-] BPF_MAP_UPDATE_ELEM failed");
        close(map_fd);
        return 1;
    }
    printf("[+] Updated Map Element: Key=%u -> Value=%lu\n", key, initial_val);

    /* Step 3: Define a minimal eBPF program in raw bytecode
     * Instruction 0: R0 = 0 (Exit code 0)
     * Instruction 1: exit
     */
    struct bpf_insn prog[] = {
        /* BPF_MOV64_IMM(R0, 0): code=0xb7, dst=0, src=0, off=0, imm=0 */
        { .code = 0xb7, .dst_reg = 0, .src_reg = 0, .off = 0, .imm = 0 },
        /* BPF_EXIT_INSN(): code=0x95, dst=0, src=0, off=0, imm=0 */
        { .code = 0x95, .dst_reg = 0, .src_reg = 0, .off = 0, .imm = 0 }
    };

    char log_buf[4096];
    memset(log_buf, 0, sizeof(log_buf));

    union bpf_attr prog_attr;
    memset(&prog_attr, 0, sizeof(prog_attr));
    prog_attr.prog_type = BPF_PROG_TYPE_SOCKET_FILTER;
    prog_attr.insn_cnt = sizeof(prog) / sizeof(struct bpf_insn);
    prog_attr.insns = (uint64_t)prog;
    prog_attr.license = (uint64_t)"GPL";
    prog_attr.log_buf = (uint64_t)log_buf;
    prog_attr.log_size = sizeof(log_buf);
    prog_attr.log_level = 1;

    int prog_fd = sys_bpf(BPF_PROG_LOAD, &prog_attr, sizeof(prog_attr));
    if (prog_fd < 0) {
        fprintf(stderr, "[-] eBPF Verifier Error Log:\n%s\n", log_buf);
        perror("[-] BPF_PROG_LOAD failed");
        close(map_fd);
        return 1;
    }
    printf("[+] eBPF Program verified and loaded successfully (prog_fd=%d)!\n", prog_fd);

    /* Step 4: Verify element lookup from user space */
    uint64_t read_val = 0;
    union bpf_attr lookup_attr;
    memset(&lookup_attr, 0, sizeof(lookup_attr));
    lookup_attr.map_fd = map_fd;
    lookup_attr.key = (uint64_t)&key;
    lookup_attr.value = (uint64_t)&read_val;

    if (sys_bpf(BPF_MAP_LOOKUP_ELEM, &lookup_attr, sizeof(lookup_attr)) < 0) {
        perror("[-] BPF_MAP_LOOKUP_ELEM failed");
    } else {
        printf("[+] Looked up Map Element from User Space: Key=%u -> Value=%lu\n", key, read_val);
    }

    close(prog_fd);
    close(map_fd);
    printf("[*] Raw eBPF demonstration completed successfully.\n");
    return 0;
}
```

---

## 6. Production War Story: The Verifier Rejection Outage

### The Incident
A cloud-native telecommunications provider was rolling out an updated eBPF-based packet firewall to their production Kubernetes ingress nodes. The deployment involved rolling restarts across 120 bare-metal cluster gateways. 

During the rollout, newly spun-up pods failed to initialize. Network traffic to half the ingress nodes was dropped, triggering an emergency outage affecting millions of subscribers.

### The Investigation
The ingress controller daemon logs showed that the application died during initialization:
```text
FATAL: Failed to load eBPF XDP program: Operation not permitted (error loading BPF program)
```

The engineering team inspected the Linux kernel verifier log by dumping `/dev/kmsg` and captured the verifier reject message:
```text
124: (61) r2 = *(u32 *)(r1 + 0)
125: (67) r2 <<= 2
126: (0f) r3 += r2
127: (79) r4 = *(u64 *)(r3 + 0)
invalid access to packet, off=0 size=8, R3(id=0,off=0,r=0,umin_value=0,umax_value=60,var_off=(0x0; 0x3c))
R3 min value is negative or exceeds packet boundary
verification time 148123 usec
stack depth 64
processed 812 insns (limit 1000000) max_states_per_insn 2
```

### The Root Cause
The updated eBPF firewall program attempted to parse optional IPv4 header extensions:
```c
struct iphdr *iph = (struct iphdr *)(data + sizeof(struct ethhdr));
uint32_t ihl_bytes = iph->ihl * 4;
void *options = (void *)iph + sizeof(struct iphdr);
uint32_t opt_val = *(uint32_t *)options; // CRASH!
```

Although the developer had validated that `(void *)iph + sizeof(struct iphdr) <= data_end`, they forgot to instruct the verifier that the variable `ihl_bytes` could point beyond `data_end`. In eBPF, the verifier treats any pointer arithmetic involving variable scalars as untrusted unless explicitly bounded by a conditional check immediately prior to the memory dereference.

Because the variable offset `ihl_bytes` had an abstract range $[20, 60]$, the verifier could not guarantee that `data + 14 + ihl_bytes + 4 <= data_end`. By mathematical design, the verifier safely rejected the program to protect the kernel from an out-of-bounds memory fault.

### The Remediation
The developer added an explicit boundary assertion:
```c
if ((void *)iph + ihl_bytes > data_end) {
    return XDP_DROP; // Drop malformed packets exceeding packet boundary
}
```

With this boundary proof in place, the verifier confirmed that all memory accesses fell strictly within the valid packet buffer. The program passed verification across all nodes, restoring connectivity.

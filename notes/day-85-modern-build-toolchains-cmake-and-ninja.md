# Day 85: Modern Build Toolchains: CMake & Ninja

GNU Make scales poorly on repositories containing 50,000+ targets: evaluating recursive string functions, wildcard globs, and implicit pattern rules on every invocation can take 10–30 seconds *before* launching a single compiler command—even when zero files changed (the "null-build latency" problem). Modern systems C/C++ architectures solve this by decoupling **configuration** from **execution** using a two-tier architecture: **CMake** (a cross-platform meta-build generator managing library targets, transitive properties, and compiler introspection) emits low-level, zero-wildcard `.ninja` manifests consumed by **Ninja**, a hyper-minimalist parallel build executor modeled after assembly language for builds.

---

## 1. Architectural Separation: Meta-Build Generator vs. Execution Engine

CMake evaluates toolchain discovery (`find_package`), compiler feature detection, and target dependency propagation once during the configuration phase (`cmake -B build -G Ninja`), outputting a flat `build.ninja` graph. Ninja executes strictly static rules with zero conditionals or wildcard searches:

```text
+---------------------------------------------------------------------------------------------------+
|                           Two-Tier Modern Build Pipeline (CMake + Ninja)                          |
+---------------------------------------------------------------------------------------------------+
| TIER 1: Configuration Phase (CMakeLists.txt -> cmake -B build -G Ninja)                           |
|  - Discovers compilers (CC/CXX), sysroots, and libraries (find_package).                          |
|  - Propagates Target Usage Requirements cleanly: PRIVATE, INTERFACE, PUBLIC.                      |
|  - Emits flat build.ninja + compile_commands.json (for clangd IDE indexing).                      |
+---------------------------------------------------------------------------------------------------+
| TIER 2: Execution Phase (cmake --build build  ==>  ninja -C build)                                |
|  - Reads flat build.ninja in < 100 ms (~100,000 edges/sec parser).                                |
|  - Hashes full command-line string into .ninja_log (catches CFLAG changes automatically!).       |
|  - Supports restat=1 (prunes downstream relinks if codegen output timestamp unchanged).           |
|  - Parses .d depfiles asynchronously; pools heavy link steps (job_pool link_pool = 2).            |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart LR
    A["CMakeLists.txt"] -->|"cmake -B build -G Ninja"| B["build.ninja + CMakeCache.txt"]
    B -->|"ninja -C build -j 16"| C{"Check Edge Dirty?"}
    C -->|"mtime stale OR cmd_hash != .ninja_log"| D["Run Rule via posix_spawn()"]
    D -->|"restat=1 and output unchanged"| E["Prune Downstream Transitive Edges!"]
    D -->|"output modified"| F["Rebuild Downstream Targets"]
```

### CMake Target Visibility Transitivity (`PUBLIC` / `PRIVATE` / `INTERFACE`)

Instead of polluting global compiler flags via legacy `include_directories()`, modern target-based CMake isolates propagation per library target $T$:

| Visibility Keyword | Applied When Building $T$ Itself? | Propagated to Consumers Linking $T$? | Typical Systems Use Case |
| :--- | :---: | :---: | :--- |
| **`PRIVATE`** | Yes | **No** | Internal `src/` headers, private `-DINTERNAL_DBG`, helper `.a` internals |
| **`INTERFACE`** | No (Header-only) | **Yes** | Header-only C++ templates, compile features (`cxx_std_20`), `-pthread` |
| **`PUBLIC`** | **Yes** | **Yes** | Public API `include/` headers (`-I`), ABI defines (`-DFOO_STATIC`) |

---

## 2. Systems C Data Structures: `posix_spawn` & Ninja's `.ninja_deps` / `.ninja_log`

### A. `.ninja_deps` Binary Header & Record Layout (`src/deps_log.cc`)

Unlike GNU Make—which includes hundreds of text `.d` files slowing startup parsing—Ninja intercepts compiler `-MD -MF` outputs immediately after each compilation edge completes and appends binary records into a single compact `.ninja_deps` binary file loaded via sequential `read(2)`:

```c
#include <stdint.h>

/* Ninja Binary Deps Log File Signature & Version */
#define NINJA_DEPS_SIGNATURE "# ninjadeps\n"
#define NINJA_DEPS_VERSION   4U

/* Header written once at byte 0 of .ninja_deps */
struct ninja_deps_header {
    char     signature[12];     /* "# ninjadeps\n" */
    uint32_t version;           /* Format version (4) */
};

/*
 * Variable-length binary record inside .ninja_deps:
 * Bit 31 == 0 -> Path Entry Record: assigns integer path_id sequentially
 * Bit 31 == 1 -> Deps Dependency Record: maps target_path_id -> array of header path_ids
 */
struct ninja_deps_record_hdr {
    uint32_t size_and_flag;     /* Bits 0..30: byte length of payload (padded to 4-byte align)
                                 * Bit  31   : 0 = Path definition string, 1 = Dependency array */
};

struct ninja_deps_edge_payload {
    uint32_t target_id;         /* Path ID of compiled object (e.g. build/net.o) */
    uint32_t mtime_low;         /* Lower 32 bits of target nanosecond mtime */
    uint32_t mtime_high;        /* Upper 32 bits of target nanosecond mtime */
    uint32_t dep_path_ids[];    /* Array of header path IDs (e.g. include/net.h) */
};
```

### B. `posix_spawn` / `vfork` Worker Scheduling Attributes (`<spawn.h>`)

Launching 10,000 compiler processes via standard `fork()` requires duplicating multi-megabyte page tables on every single spawn, introducing kernel lock contention across cores. Ninja uses `posix_spawn()` (implemented over `clone(CLONE_VM | CLONE_VFORK)` in modern glibc) plus `posix_spawn_file_actions_t` to pipe stdout/stderr directly into memory buffers without interleaved terminal garble:

```c
#include <spawn.h>

/* Lightweight spawn configuration bridging Ninja worker pool to OS kernel */
struct build_worker_proc {
    pid_t                      pid;
    int                        pipe_fd[2];       /* Captures compiler stdout/stderr cleanly */
    uint64_t                   start_ns;         /* Recorded in .ninja_log */
    uint64_t                   cmd_hash;         /* 64-bit FNV-1a hash of expanded command */
    const char                *pool_name;        /* e.g. "link_pool" restricting RAM contention */
    posix_spawn_file_actions_t file_actions;
};
```

---

## 3. Mathematical Formalization: Null-Build Speedup, Command Hashing & `restat` Pruning

### A. Command-Line Hash Invariant in `.ninja_log`
GNU Make misses build flag updates! If a developer edits `Makefile` changing `-O2` to `-O0 -fsanitize=address` without touching `main.c`, GNU Make compares $\tau(\text{main.c}) \le \tau(\text{main.o})$ and **skips recompiling**, creating lethal ABI corruption. Ninja eliminates this bug mathematically: every edge stores a 64-bit FNV-1a hash $H(\text{cmd})$ of its exact expanded shell command line inside `.ninja_log`:
$$H_{\text{cmd}} = \text{FNV1a}_{64}\big(\text{expand}(\text{command\_str})\big)$$
An edge $e$ generating output $o$ from inputs $I(e) = \{i_1, \dots, i_k\}$ plus recorded depfile headers $D(o)$ is marked **Dirty** if and only if:
$$\text{Dirty}(e) \iff \tau(o) = \bot \;\lor\; H_{\text{logged}}(o) \neq H_{\text{cmd}}(e) \;\lor\; \exists x \in I(e) \cup D(o) : \tau(x) > \tau(o)$$

### B. Restat Edge Pruning Probability (`restat = 1`)
Consider a code generator or IDL compiler (e.g., `protoc` or `flex/bison`) triggered by changing a comment inside `schema.proto`. The edge regenerates `schema.pb.h`, yet produces **identical byte content**, or skips touching the timestamp when output bytes match. With `restat = 1`, after edge $e$ finishes, Ninja re-invokes `stat(2)` on output $o$:
$$\text{SkipDownstream}(o) \iff \tau_{\text{after}}(o) == \tau_{\text{before}}(o)$$
If an edge $o$ fans out to $F$ downstream C++ files (say $F = 800$ `.cpp` objects), pruning the dirty propagation eliminates $800 \times C_{\text{cxx}}$ seconds of unnecessary recompilation!

### C. Pool Concurrency Bound for High-Memory Link Steps
While compiling `.cpp` files consumes little memory ($\sim 150\text{ MB}$ per `cc1plus`), linking huge LTO ELF binaries can require $8\text{ GiB}$ RAM each. Running `ninja -j 64` across 64 cores triggers instant Linux OOM-Killer termination (`512 GiB` RAM demand!). Defining a Ninja resource pool `pool link_pool` with depth $D_{\text{pool}}$ clamps concurrent pool tasks $N_{\text{active}}(p)$ strictly while keeping remaining $P - N_{\text{active}}(p)$ CPU cores busy compiling other targets:
$$N_{\text{active}}(p) \le D_{\text{pool}} \qquad \text{and} \qquad \sum_{p} N_{\text{active}}(p) \le P$$

---

## 4. Compilable Systems C Implementation: Fast `posix_spawn` Buffered Command Runner

The following compilable C program demonstrates Ninja's core worker execution pattern: launching a subprocess via `posix_spawn` (avoiding costly `fork()` page-table duplication), redirecting both `stdout` and `stderr` cleanly into a non-interleaved pipe buffer, and timing execution duration with nanosecond monotonic clocks:

```c
/*
 * ninja_spawn_runner.c - Buffered posix_spawn Executor with Monotonic Timing
 * Compile: gcc -O2 -Wall -Wextra -pthread ninja_spawn_runner.c -o ninja_spawn_runner
 */

#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <spawn.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;

static uint64_t mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)(ts.tv_nsec / 1000000ULL);
}

static uint64_t fnv1a_64(const char *s) {
    uint64_t h = 0xcbf29ce484222325ULL;
    while (*s) {
        h ^= (uint8_t)*s++;
        h *= 0x100000001b3ULL;
    }
    return h;
}

int main(void) {
    int pipefd[2];
    if (pipe(pipefd) != 0) {
        perror("pipe");
        return 1;
    }

    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_addclose(&actions, pipefd[0]);
    posix_spawn_file_actions_adddup2(&actions, pipefd[1], STDOUT_FILENO);
    posix_spawn_file_actions_adddup2(&actions, pipefd[1], STDERR_FILENO);
    posix_spawn_file_actions_addclose(&actions, pipefd[1]);

    char *argv_cmd[] = {"/bin/sh", "-c", "echo 'Compiling unit.c -> unit.o (buffered)'", NULL};
    uint64_t t_start = mono_ms();

    pid_t pid = 0;
    int rc = posix_spawn(&pid, "/bin/sh", &actions, NULL, argv_cmd, environ);
    posix_spawn_file_actions_destroy(&actions);
    close(pipefd[1]);

    if (rc != 0) {
        fprintf(stderr, "posix_spawn failed: %s\n", strerror(rc));
        close(pipefd[0]);
        return 1;
    }

    char capture[512];
    ssize_t n = read(pipefd[0], capture, sizeof(capture) - 1);
    close(pipefd[0]);

    int status = 0;
    waitpid(pid, &status, 0);
    uint64_t t_end = mono_ms();

    if (n > 0) {
        capture[n] = '\0';
        printf("Captured Edge Output: %s", capture);
    }
    printf("Ninja Log Entry: start=%llu ms | end=%llu ms | exit=%d | cmd_hash=0x%016llx\n",
           (unsigned long long)t_start, (unsigned long long)t_end,
           WIFEXITED(status) ? WEXITSTATUS(status) : -1,
           (unsigned long long)fnv1a_64(argv_cmd[2]));
    return 0;
}
```

---

## 5. Production War Story: The CI OOM-Killer Storm & `CMake` Flag Leak Incident

### The Incident
An autonomous robotics company migrated their monorepo build from Make to CMake + Ninja on 96-core CI runners (`128 GiB` RAM). Build times dropped from 22 minutes down to 90 seconds—until release candidates hit the linker stage. Suddenly, 40% of CI jobs died mid-build with `collect2: fatal error: ld terminated with signal 9 [Killed]`. Simultaneously, an unrelated Python binding module broke with missing symbols due to `-fno-rtti` unexpectedly applying to every downstream library!

### The Investigation & Root Causes
1. **Unbounded Parallel LTO Linking**: All 18 microservices and test binaries finished compiling `.o` files within 1 second of each other. Ninja launched all **18 ThinLTO `lld` link processes concurrently**! Each LTO link required `9 GiB` of peak virtual memory ($18 \times 9 = 162\text{ GiB} > 128\text{ GiB}$ RAM), triggering the Linux OOM-Killer (`SIGKILL`).
2. **Global Flag Pollution (`PUBLIC` vs `PRIVATE`)**: A library author had declared `target_compile_options(sensor_core PUBLIC -fno-exceptions -fno-rtti)` instead of `PRIVATE`. Because `sensor_core` used `PUBLIC`, CMake propagated `-fno-rtti` transitively across every target linking `sensor_core`—including C++ libraries using `dynamic_cast<>` and Pybind11!

### The Remediation
1. **Added CMake `JOB_POOLS` for Linking**: Set `set_property(GLOBAL PROPERTY JOB_POOLS link_heavy=4)` and `set(CMAKE_JOB_POOL_LINK link_heavy)` globally so Ninja clamps concurrent linkers to $\le 4$ while keeping all 96 CPU cores compiling non-link steps cleanly.
2. **Enforced `PRIVATE` Visibility Discipline**: Audited `CMakeLists.txt` files so internal compiler flags (`-fno-exceptions`, warning suppression) stay strictly `PRIVATE` while only true ABI flags (`-DFMT_HEADER_ONLY`, public `include/`) use `PUBLIC`/`INTERFACE`.

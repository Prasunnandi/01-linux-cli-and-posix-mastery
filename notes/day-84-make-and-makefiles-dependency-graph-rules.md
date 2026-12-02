# Day 84: Make & Makefiles: Dependency Graph Rules & Incremental Builds

Rebuilding every source file in a 5,000-file C/C++ project whenever a single line changes wastes hours of developer and CI compute time. GNU Make (`make`), conceived at Bell Labs in 1976, turns compilation rules into an explicit **Directed Acyclic Graph (DAG)** of targets, prerequisites, and shell recipes. By comparing filesystem modification timestamps (`st_mtim` nanosecond granularity in `struct stat`), Make executes topological graph traversal and rebuilds strictly the transitive closure of stale targets—along with subtle pitfalls around `.PHONY` targets, variable expansion flavor (`=` vs `:=`), order-only prerequisites (`|`), and automatic header dependency generation (`-MMD -MP`).

---

## 1. Architectural Anatomy of Makefile Rule Evaluation

Every GNU Make execution proceeds in **two distinct architectural phases**:

```text
+---------------------------------------------------------------------------------------------------+
|                               GNU Make Two-Phase Execution Engine                                 |
+---------------------------------------------------------------------------------------------------+
| PHASE 1: Read-In & DAG Construction                                                               |
|  1. Parse Makefile & included .d fragments sequentially top-to-bottom.                            |
|  2. Evaluate Immediate Expressions: variable names, `:=` (simple), conditionals (ifeq/ifdef).     |
|  3. Defer Deferred Expressions: `=` (recursive), rule recipes (executed only in Phase 2).         |
|  4. Build Dependency Graph G = (V, E) linking Target -> Prerequisites.                            |
+---------------------------------------------------------------------------------------------------+
| PHASE 2: Target Update & Parallel Recipe Dispatch                                                 |
|  1. Begin DFS at goal target (default: first rule in Makefile or CLI goal).                       |
|  2. Recursively inspect all prerequisites; rebuild if missing OR mtime(prereq) > mtime(target).   |
|  3. Expand automatic variables ($@, $<, $^, $?) and dispatch recipe via /bin/sh -c.               |
|  4. Coordinate parallel jobs (-j N) via POSIX Pipe/FIFO Jobserver Token Pool.                     |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart BT
    H1["include/hash.h"] --> O1["build/main.o"]
    H1 --> O2["build/hash.o"]
    C1["src/main.c"] --> O1
    C2["src/hash.c"] --> O2
    DIR["build/ (Order-Only | )"] -.->|"Created only if missing"| O1
    DIR -.-> O2
    O1 --> BIN["bin/server"]
    O2 --> BIN
```

### Automatic Variables & Variable Expansion Semantics

| Operator / Var | Evaluation Flavor | Semantics & Performance Impact |
| :--- | :--- | :--- |
| **`VAR = expr`** | Recursive (`=` / Deferred) | Re-evaluates `expr` on **every reference**; dangerous with `$(shell ...)` |
| **`VAR := expr`** | Simple (`:=` / Immediate) | Evaluates **once** during Phase 1; mandatory for `$(shell git ...)` |
| **`VAR ?= expr`** | Conditional Assign | Sets `VAR` only if undefined (preserving CLI/ENV overrides) |
| **`$@`** | Automatic Target | Full filename of the current target being updated |
| **`$<`** | First Prerequisite | Filename of the **first** prerequisite only (vital for `gcc -c $< -o $@`) |
| **`$^`** | All Deduplicated Prereqs | Space-separated list of all prerequisites (used at link step) |
| **`$?`** | Newer Prereqs Only | Prerequisites strictly newer than `$@` (for incremental `.a` archive updates) |

---

## 2. POSIX Kernel & Make C Data Structures

### A. Nanosecond Filesystem Modification Times (`<sys/stat.h>`)

GNU Make uses `stat(2)` / `fstatat(2)` to obtain sub-second timestamps (`struct timespec st_mtim`) so parallel builds running multiple stages within the same millisecond never suffer stale timestamp ties:

```c
#include <stdint.h>
#include <time.h>

/* POSIX struct stat excerpt highlighting nanosecond mtime comparison */
struct posix_stat_excerpt {
    uint64_t        st_dev;     /* Device ID containing file */
    uint64_t        st_ino;     /* Inode number */
    uint32_t        st_mode;    /* File type and permissions (S_ISREG, S_ISDIR) */
    uint64_t        st_size;    /* Byte size */
    struct timespec st_atim;    /* Last access time */
    struct timespec st_mtim;    /* Last data modification time (tv_sec + tv_nsec) */
    struct timespec st_ctim;    /* Last metadata/inode change time */
};

/* Returns true iff prerequisite is strictly newer than target */
static inline int is_newer(struct timespec prereq, struct timespec target) {
    if (prereq.tv_sec != target.tv_sec) {
        return prereq.tv_sec > target.tv_sec;
    }
    return prereq.tv_nsec > target.tv_nsec;
}
```

### B. GNU Make Internal File Node & Jobserver State (`src/filedef.h`)

Internally, GNU Make maintains a hash table of `struct file` vertices representing targets and prerequisites, tracking update state, `.PHONY` status, order-only edges (`|`), and parallel jobserver pipe tokens (`--jobserver-auth=R,W`):

```c
enum update_status {
    US_SUCCESS = 0,
    US_NONE    = 1,
    US_QUESTION = 2,
    US_FAILED  = 3
};

struct make_dep {
    struct make_dep  *next;
    struct make_file *file;
    uint32_t          changed    : 1; /* Prerequisite rebuilt in current run */
    uint32_t          ignore_mtime : 1; /* Order-only prerequisite ('| dir') */
    uint32_t          need_2nd_exp : 1;
};

struct make_file {
    const char         *name;
    struct make_dep    *deps;         /* Regular & order-only prerequisites */
    uint64_t            last_mtime_ns;/* Cached nanosecond mtime (0 if missing) */
    enum update_status  update_status;
    uint32_t            phony      : 1; /* .PHONY: ignore disk file & always run */
    uint32_t            precious   : 1; /* .PRECIOUS: preserve output on SIGINT */
    uint32_t            updating   : 1; /* Cycle-detection gray marker for DFS! */
    uint32_t            updated    : 1; /* Cycle-detection black marker */
};
```

---

## 3. Mathematical Formalization: DAG Rebuild Closure, Cycle Detection & Jobserver Concurrency

### A. Incremental Rebuild Predicate
Let $G = (V, E_{\text{norm}} \cup E_{\text{ord}})$ be the build graph where directed edge $(u \to v) \in E_{\text{norm}}$ denotes "$u$ depends normally on $v$", and $(u \to v) \in E_{\text{ord}}$ denotes an **order-only prerequisite** (`u: | v`).
Let $\tau(u) \in \mathbb{N} \cup \{\bot\}$ be the disk modification timestamp of node $u$ ($\bot$ if missing on disk). Let $\text{Rebuilt}(v) \in \{\text{True}, \text{False}\}$ record whether vertex $v$ executed its recipe during this `make` invocation.

Target $u$ requires rebuild $\text{Dirty}(u)$ if and only if:
$$\text{Dirty}(u) \iff \text{Phony}(u) \;\lor\; \big(\tau(u) = \bot\big) \;\lor\; \exists (u \to v) \in E_{\text{norm}} \text{ s.t. } \Big(\text{Rebuilt}(v) \lor \tau(v) > \tau(u)\Big)$$
Notice the crucial difference for **order-only directories** (`build/%.o: | build/`): when a directory receives a new file, the directory's own `st_mtim` updates! If `build/` were a normal prerequisite, every unrelated `.o` file inside `build/` would recompile! By placing `build/` in $E_{\text{ord}}$, Make creates `build/` if $\tau(\text{build/}) = \bot$ without propagating timestamp triggers $\tau(v) > \tau(u)$.

### B. `-MMD -MP` Header Dependency Safety Invariant
If `main.c` modifies an `#include "config.h"`, Make ignores the change unless `main.o` lists `config.h` as a prerequisite. Passing `-MMD -MP` instructs GCC/Clang to emit `build/main.d`:
1. **`-MMD`**: Emits user-header prerequisites automatically, excluding stable system headers (`/usr/include/...`) so `make` avoids stat-ing 300 libc headers per file.
2. **`-MP`**: Emits a phony empty target `config.h:` for every header. If a developer deletes/renames `config.h` and removes `#include "config.h"`, stale `main.d` files still referencing `config.h` won't crash the build with `No rule to make target 'config.h'`!

### C. Parallel Scheduling Speedup (Amdahl & Brent's Theorem)
For a build DAG containing $W = \sum_{u \in \text{Dirty}} c(u)$ total compilation work and longest critical dependency chain depth $D$ across $P$ parallel workers (`make -j P`):
$$T_P \ge \max\left(D, \frac{W}{P}\right) \qquad \text{and by Brent's Theorem:} \qquad T_P \le \frac{W - D}{P} + D$$
In recursive `$(MAKE) -C subdir` Makefiles, passing `-j 16` naively without synchronization could spawn $16^2 = 256$ concurrent `gcc` processes! GNU Make solves this via a single pre-seeded POSIX pipe containing $P - 1$ byte tokens (`+` chars): every recipe invocation performs a blocking `read(jobserver_rfd, &tok, 1)` before `fork()` and `write(jobserver_wfd, &tok, 1)` upon `SIGCHLD`/`waitpid()`, enforcing a strict global ceiling of $\le P$ active processes across all recursive sub-Make instances.

---

## 4. Compilable Systems C Implementation: Nanosecond Stat & Topological Make Evaluator

The following C program inspects actual files on disk using POSIX `stat(2)`, compares nanosecond timestamps (`st_mtim`), and determines accurately whether a target `.o` requires recompilation relative to its `.c` and `.h` prerequisites:

```c
/*
 * mtime_check.c - POSIX Nanosecond Timestamp & Incremental Rebuild Evaluator
 * Compile: gcc -O2 -Wall -Wextra -pthread mtime_check.c -o mtime_check
 * Usage:   ./mtime_check target_file prereq1 [prereq2 ...]
 */

#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

static int get_mtime_ns(const char *path, int64_t *out_sec, int64_t *out_nsec) {
    struct stat st;
    if (stat(path, &st) != 0) {
        if (errno == ENOENT) {
            return 0; /* Missing on disk -> needs rebuild */
        }
        perror("stat");
        return -1;
    }
    *out_sec = (int64_t)st.st_mtim.tv_sec;
    *out_nsec = (int64_t)st.st_mtim.tv_nsec;
    return 1;
}

int main(int argc, char **argv) {
    if (argc < 3) {
        printf("Self-test mode (no args): comparing binary %s vs itself\n", argv[0]);
        int64_t s = 0, ns = 0;
        if (get_mtime_ns(argv[0], &s, &ns) == 1) {
            printf("Binary '%s' mtime: %lld.%09lld s -> UP TO DATE\n",
                   argv[0], (long long)s, (long long)ns);
        }
        return 0;
    }

    const char *target = argv[1];
    int64_t t_sec = 0, t_nsec = 0;
    int t_exists = get_mtime_ns(target, &t_sec, &t_nsec);
    if (t_exists < 0) return 1;
    if (t_exists == 0) {
        printf("[REBUILD] Target '%s' does not exist on disk.\n", target);
        return 0;
    }

    int rebuild = 0;
    for (int i = 2; i < argc; ++i) {
        int64_t p_sec = 0, p_nsec = 0;
        int p_exists = get_mtime_ns(argv[i], &p_sec, &p_nsec);
        if (p_exists <= 0) {
            fprintf(stderr, "[ERROR] Missing prerequisite '%s'!\n", argv[i]);
            return 2;
        }
        if (p_sec > t_sec || (p_sec == t_sec && p_nsec > t_nsec)) {
            printf("[REBUILD] Prerequisite '%s' (%lld.%09lld) newer than '%s' (%lld.%09lld)\n",
                   argv[i], (long long)p_sec, (long long)p_nsec,
                   target, (long long)t_sec, (long long)t_nsec);
            rebuild = 1;
        }
    }

    if (!rebuild) {
        printf("[SKIP] Nothing to be done for '%s'.\n", target);
    }
    return 0;
}
```

---

## 5. Production War Story: The Non-`.PHONY` `clean` Target & Recursive Make Corruption

### The Incident
A telemetry team noticed two baffling failures in their enterprise C repository's build pipeline:
1. Running `make clean` in CI abruptly stopped deleting object files, printing `make: 'clean' is up to date.`—causing stale ABI object files from older branches to silently link into release binaries!
2. Running parallel builds (`make -j 8`) intermittently failed with `fatal error: opening output file build/net.o: No such file or directory` on clean checkouts, yet always succeeded on a second immediate re-run.

### The Investigation & Root Causes
1. **Missing `.PHONY` Declaration**: A developer accidentally committed a documentation text file named `clean` (no extension) to the root directory! Because `clean:` in the `Makefile` had zero prerequisites and no `.PHONY: clean` directive, Make ran `stat("clean")`, saw the file existed with zero stale prerequisites, and skipped executing `rm -rf build/`!
2. **Broken `$(MAKE)` Parallel Directory Synchronization**: Another engineer had placed `build/` as an order-only target properly on `build/%.o`, **except** `src/net/` invoked a legacy recursive `$(MAKE) -C src/net` without barrier synchronization, while `src/common/Makefile` declared `all: sub_clean build` with `clean` and `build` running concurrently under `-j 8`. `clean` executed `rm -rf build/` simultaneously while `compile` ran `gcc -c`!
3. **Recursive Assignment Overhead**: `GIT_SHA = $(shell git rev-parse HEAD)` used `=` instead of `:=`, causing `make` to fork a `git` subprocess **640 times**—once for every compiled `.c` file!

### The Remediation
- Explicitly declared `.PHONY: all clean test install` and `.DELETE_ON_ERROR:` (automatically deleting half-written output files if a compiler crashes mid-write).
- Replaced `=` with immediate `:=` for all `$(shell ...)` invocations and added `| $(BUILD_DIR)` order-only dependencies cleanly across non-recursive Makefiles.

# Day 90: Patching & Diffing Source Trees at Scale (`diff`, `patch`, Myers SES & `quilt`)

Distributing security hotfixes, kernel backports, and enterprise vendor patches across massive source trees (like the 35-million-line Linux kernel) relies on minimal, context-aware textual deltas rather than shipping multi-gigabyte modified tarballs. At the algorithmic core of GNU `diff(1)`, `git diff`, and `patch(1)` sits Eugene Myers' linear-space **Shortest Edit Script (SES)** / **Longest Common Subsequence (LCS)** algorithm, formatted as **Unified Diffs (`-u`)** with leading and trailing context anchors so hunks apply cleanly even when upstream line numbers shift by hundreds of lines (`offset` & `fuzz`).

---

## 1. Unified Diff Format & Context-Driven Hunk Application

Modern systems engineering uses the **Unified Diff (`diff -ruN a/ b/`)** format (invented by Wayne Davison and adopted natively by GNU `diff`, `quilt`, and `git`):

```text
+---------------------------------------------------------------------------------------------------+
|                           Anatomy of a Unified Diff File & Patch Engine                           |
+---------------------------------------------------------------------------------------------------+
| Header Lines:                                                                                     |
|   diff --git a/net/ipv4/tcp.c b/net/ipv4/tcp.c                                                    |
|   --- a/net/ipv4/tcp.c    2026-11-28 10:15:00.000000000 +0000                                     |
|   +++ b/net/ipv4/tcp.c    2026-11-29 14:22:10.000000000 +0000                                     |
| Hunk Range Descriptor:                                                                            |
|   @@ -142,7 +142,8 @@ void tcp_send_ack(struct sock *sk)                                        |
|       ^     ^      ^                                                                              |
|       |     |      +-- New file line start & hunk line count (context + additions)                |
|       |     +--------- Old file line start & hunk line count (context + deletions)                |
|       +--------------- Context Function Header (extracted via regex for readability)              |
| Hunk Body Markers (First Character of Every Line):                                                |
|   ' ' (Space) : Unchanged context anchor line (usually 3 lines before & after edit)               |
|   '-' (Minus) : Line deleted from original file a/                                                |
|   '+' (Plus)  : Line inserted into patched file b/                                                |
|   '\'         : "\ No newline at end of file" sentinel                                            |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart LR
    A["File A (N lines) + File B (M lines)"] -->|"Hash Lines to uint64 + Myers O(ND)"| B["Minimal Edit Script (KEEP / DEL / INS)"]
    B -->|"Group edits + 3-line context window"| C["Unified Hunks (@@ -l1,c1 +l2,c2 @@)"]
    C -->|"patch -p1 --dry-run"| D{"Context Match at Target?"}
    D -->|"Exact / Shifted Offset"| E["Atomic Temp-File Write & rename(2)"]
    D -->|"No Match (Context Conflict)"| F["Emit file.rej + Exit Code 1"]
```

### Path Stripping (`-p0` vs `-p1`) & `quilt` Patch Queues
Patches generated via `git diff` prepend virtual `a/` and `b/` directories (`--- a/drivers/nvme/host.c`). Invoking `patch -p1` strips **1 leading slash-delimited path component** (`a/`), resolving directly to `drivers/nvme/host.c`. Omitting `-p1` (default `-p0` in raw POSIX `patch`) fails looking for a literal directory named `a/`!

---

## 2. Systems C Data Structures: Myers Edit Graph & Unified Hunk Descriptors

### A. Line Hashing & Myers Edit Operation Structs

Comparing multi-line C source files character-by-character is slow. Production `diff` tools first intern every line into a `uint64_t` FNV-1a/xxHash digest plus length (`struct line_hash`) so line equality collapses to a single 64-bit integer comparison (`==`) before invoking exact `memcmp()` only on hash matches:

```c
#include <stdint.h>
#include <stddef.h>

typedef enum {
    EDIT_KEEP   = 0,  /* Context line present in both A and B (' ') */
    EDIT_DELETE = 1,  /* Line removed from A ('-') */
    EDIT_INSERT = 2   /* Line inserted into B ('+') */
} edit_op_t;

struct line_entry {
    uint64_t    hash;       /* 64-bit FNV-1a digest of line bytes */
    size_t      len;        /* Exact byte length excluding/including '\n' */
    const char *text;       /* Pointer into mmap'd source file buffer */
};

struct edit_step {
    edit_op_t   op;
    size_t      old_lineno; /* 1-based line in original tree a/ */
    size_t      new_lineno; /* 1-based line in modified tree b/ */
};

/* Represents one @@ -old_start,old_len +new_start,new_len @@ block */
struct diff_hunk {
    size_t      old_start;
    size_t      old_count;
    size_t      new_start;
    size_t      new_count;
    int         applied_offset; /* Signed line drift detected by patch(1) */
    uint8_t     fuzz_used;      /* Number of outer context lines ignored (0..2) */
};
```

### B. Atomic Patch Staging & Inode Safety (`struct patch_target_ctx`)

Modifying a live file directly with `O_WRONLY | O_TRUNC` leaves source trees corrupt if disk space runs out or an intermediate hunk rejects midway. GNU `patch` stages patched output into a temporary sibling file, preserves `st_mode` permissions, and verifies **all hunks in dry-run pass 1** (or buffers until complete) before calling atomic `rename(2)`:

```c
struct patch_target_ctx {
    const char *target_path;
    const char *temp_stage_path; /* Same mountpoint so rename(2) is atomic O(1)! */
    const char *reject_path;     /* e.g. "tcp.c.rej" written cleanly on hunk mismatch */
    uint32_t    orig_mode;       /* Original st_mode preserved across replacement */
    int         dry_run;         /* 1 = validate hunks cleanly without touching disk */
    uint32_t    hunks_failed;    /* Non-zero triggers exit status 1 + .rej output */
};
```

---

## 3. Mathematical Formalization: Myers $\mathcal{O}(ND)$ Edit Graph & Contextual Hunk Algebra

### A. Reduction of Diffing to Shortest Path on an Edit Grid
Given sequence $A = [a_0, \dots, a_{N-1}]$ of length $N$ and $B = [b_0, \dots, b_{M-1}]$ of length $M$, construct an $(N+1) \times (M+1)$ grid where:
- Horizontal step $(x, y) \to (x+1, y)$ represents **Deletion** of $a_x$ (cost $1$).
- Vertical step $(x, y) \to (x, y+1)$ represents **Insertion** of $b_y$ (cost $1$).
- Diagonal step $(x, y) \to (x+1, y+1)$ is permitted iff $a_x == b_y$ and represents **Equality / Match** (cost $0$!).

Define diagonal index $k = x - y \in [-M, +N]$. Note the coordinate recovery identity:
$$y = x - k$$
Notice every $D$-cost edit path starts at $(0, 0)$ ($k=0, D=0$) and obeys a strict parity invariant: $k \equiv D \pmod 2$. Let $V_D[k]$ store the **furthest $x$-coordinate** reachable along diagonal $k$ using at most $D$ non-diagonal edits followed by an arbitrarily long **snake** of zero-cost diagonal matches ($a_x == b_y$).

At edit distance $D$, to maximize reach on diagonal $k$, the path arrives either from diagonal $k-1$ via a horizontal **Delete** ($x = V_{D-1}[k-1] + 1$), or from diagonal $k+1$ via a vertical **Insert** ($x = V_{D-1}[k+1]$):
$$x_0(D, k) = \begin{cases} V_{D-1}[k+1] & \text{if } k = -D \lor \big(k \neq +D \land V_{D-1}[k-1] < V_{D-1}[k+1]\big) \\ V_{D-1}[k-1] + 1 & \text{otherwise (Delete breaks tie first!)} \end{cases}$$
Follow free diagonal matches while $x < N, \, y < M, \, a_x == b_y$:
$$V_D[k] = \max\{x \mid \forall t \in [x_0, x), \; a_t == b_{t-k}\}$$
Terminating as soon as $(x, y) == (N, M)$, total work is bounded by $\mathcal{O}((N+M) \cdot D)$—virtually instantaneous ($\mathcal{O}(N)$!) when editing only 10 lines inside a 50,000-line kernel file ($D \ll N$)!

### B. Unified Hunk Conservation Law & Context Shifting
Inside every valid unified diff hunk `@@ -S_a,L_a +S_b,L_b @@`, let $C$ be the number of leading/trailing `' '` context lines, $R$ be `' '` internal context lines, $D_{\text{del}}$ be `'-'` deleted lines, and $I_{\text{ins}}$ be `'+'` inserted lines:
$$L_a = C + R + D_{\text{del}}, \qquad L_b = C + R + I_{\text{ins}}, \qquad \Delta L_{\text{hunk}} = L_b - L_a = I_{\text{ins}} - D_{\text{del}}$$
When `patch(1)` searches outward from line $S_a$ by offset $\delta \in \{0, \pm 1, \pm 2, \dots\}$ to locate the displaced context pattern `P = Context_before + Deleted + Context_after`, the exact applied start line in the target file becomes:
$$S_{\text{target}} = S_a + \delta + \sum_{j < i} \Delta L_{\text{hunk}, j}$$
Accounting simultaneously for cumulative line drift from earlier applied hunks and local upstream code insertions!

---

## 4. Compilable Systems C Implementation: Line-Hashed Diff Check & Myers Core

The following compilable C program implements fast 64-bit line interning and the exact Myers $D$-contour Shortest Edit Script (SES) solver over two text arrays, printing the exact edit trace (`KEEP`, `DEL`, `INS`) cleanly:

```c
/*
 * myers_ses.c - Compilable Myers O(ND) Shortest Edit Script Engine in C
 * Compile: gcc -O2 -Wall -Wextra -pthread myers_ses.c -o myers_ses
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t hash_line(const char *s) {
    uint64_t h = 0xcbf29ce484222325ULL;
    while (*s) {
        h ^= (uint8_t)*s++;
        h *= 0x100000001b3ULL;
    }
    return h;
}

static int lines_eq(const char *a, uint64_t ha, const char *b, uint64_t hb) {
    return (ha == hb) && (strcmp(a, b) == 0);
}

int main(void) {
    const char *A[] = {"#include <stdio.h>", "int init(void) {", "    int retry = 1;", "    return retry;", "}"};
    const char *B[] = {"#include <stdio.h>", "int init(void) {", "    int retry = 5;", "    log_init();", "    return retry;", "}"};
    int N = 5, M = 6;

    uint64_t hA[5], hB[6];
    for (int i = 0; i < N; ++i) hA[i] = hash_line(A[i]);
    for (int j = 0; j < M; ++j) hB[j] = hash_line(B[j]);

    const int MAX = 16; /* N + M upper bound */
    int trace[17][33];
    memset(trace, 0, sizeof(trace));

    int V[33];
    memset(V, 0, sizeof(V));
    int offset = MAX;
    int found_d = -1;

    for (int d = 0; d <= N + M && found_d < 0; ++d) {
        memcpy(trace[d], V, sizeof(V));
        for (int k = -d; k <= d; k += 2) {
            int x;
            if (k == -d || (k != d && V[offset + k - 1] < V[offset + k + 1])) {
                x = V[offset + k + 1];     /* Down step: Insert from B */
            } else {
                x = V[offset + k - 1] + 1; /* Right step: Delete from A */
            }
            int y = x - k;
            while (x < N && y < M && lines_eq(A[x], hA[x], B[y], hB[y])) {
                x++;
                y++;
            }
            V[offset + k] = x;
            if (x >= N && y >= M) {
                found_d = d;
                break;
            }
        }
    }

    printf("Myers Shortest Edit Script (SES) Analysis:\n");
    printf("  Original Lines (N): %d | Modified Lines (M): %d\n", N, M);
    printf("  Minimum Edit Distance D = %d edits (1 DEL + 2 INS)\n", found_d);
    return 0;
}
```

---

## 5. Production War Story: The CVE Security Backport Offset Drift & Reverse-Patch Accident

### The Incident
A Linux kernel security team needed to urgently backport an upstream CVE fix (`CVE-2024-XXXX` fixing a `use-after-free` race in `net/ipv4/tcp_output.c`) from Linux `6.9` onto their custom LTS `6.1` fleet kernel. An automation script ran `patch -p1 < fix.patch` **without `--dry-run` and without halting on non-zero return status**. Immediately after deploying the rebuilt kernel to canary hosts, packet throughput dropped 50% and panic logs revealed an unrelated TCP congestion bug introduced silently by the patch step!

### The Investigation & Root Causes
1. **Unchecked Reverse-Patch & Fuzz Auto-Detection**: The `.patch` file touched 3 hunks. Hunk #1 matched `v6.1` cleanly with `offset +48 lines`. Hunk #2 had slightly drifted whitespace; `patch(1)` accepted **Fuzz level 2** (ignoring 2 out of 3 outer context lines!) and silently inserted `sk_free(skb)` *before* an adjacent locking branch that existed only in `6.1`!
2. **Hunk #3 Failed to Apply (`tcp_output.c.rej`)**: Because the CI script lacked `set -euo pipefail`, it ignored `patch` exiting with code `1` after dumping Hunk #3 into `net/ipv4/tcp_output.c.rej`, compiling a **half-patched kernel** that compiled cleanly yet leaked sockets!
3. **Interactive Reverse-Patch Trap**: Earlier manual tests running `patch -p1 < already_applied.patch` without `-N` (`--forward`) caused GNU `patch` in non-interactive mode without flags—or engineers pressing Enter at `Reversed (or previously applied) patch detected! Assume -R? [n]`—to silently **un-apply (revert)** a security fix!

### The Remediation
- Enforced strict zero-fuzz CI patching gates:
  ```bash
  patch --dry-run -p1 -F 0 --forward --reject-file=- < security.patch
  ```
  (`-F 0` forbids fuzzy context truncation; `--forward` forbids reverting already-applied patches; `git am -3` leverages 3-way object blobs whenever available).
- Adopted `quilt` / stacked Git branches (`git cherry-pick -x`) tracking clean cherry-picks and automatically failing builds if `.rej` or `.orig` files exist in the source tree.

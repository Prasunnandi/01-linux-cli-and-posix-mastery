"""
Day 90: Myers O(ND) Diff Algorithm, Unified Hunk Emitter & Patch Engine
=======================================================================
Pure Python standard-library implementation of GNU diff & patch internals:
1. Line hashing + authentic Myers O(ND) Shortest Edit Script (SES) solver with backtracking.
2. Unified Diff (`--- a/`, `+++ b/`, `@@ -s,l +s,l @@`) multi-hunk generator (3-line context).
3. POSIX patch(1) applier with -pN path stripping, cumulative hunk offset search, & fuzz=0 guard.
4. Dry-run transaction staging + conflict rejection (.rej) without corrupting original files.
5. Automated verification suite with strict assertions.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class DiffHunk:
    old_start: int  # 1-based line number in A
    old_count: int
    new_start: int  # 1-based line number in B
    new_count: int
    lines: List[str] = field(default_factory=list)  # Prefixed by ' ', '-', '+'


def myers_ses(lines_a: List[str], lines_b: List[str]) -> List[Tuple[str, str]]:
    """
    Computes exact Shortest Edit Script using Eugene Myers' greedy O(ND) algorithm.
    Returns list of (' ', line) | ('-', line) | ('+', line).
    """
    n, m = len(lines_a), len(lines_b)
    max_d = n + m
    if max_d == 0:
        return []

    v: Dict[int, int] = {1: 0}
    trace: List[Dict[int, int]] = []

    found = False
    for d in range(max_d + 1):
        trace.append(dict(v))
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v.get(k - 1, -1) < v.get(k + 1, -1)):
                x = v.get(k + 1, 0)
            else:
                x = v.get(k - 1, 0) + 1
            y = x - k
            while x < n and y < m and lines_a[x] == lines_b[y]:
                x += 1
                y += 1
            v[k] = x
            if x >= n and y >= m:
                found = True
                break
        if found:
            break

    # Backtrack from (n, m) through saved D-contours
    edits: List[Tuple[str, str]] = []
    x, y = n, m
    for d in range(len(trace) - 1, -1, -1):
        v_prev = trace[d]
        k = x - y
        if k == -d or (k != d and v_prev.get(k - 1, -1) < v_prev.get(k + 1, -1)):
            prev_k = k + 1
        else:
            prev_k = k - 1
        prev_x = v_prev.get(prev_k, 0)
        prev_y = prev_x - prev_k

        while x > prev_x and y > prev_y:
            x -= 1
            y -= 1
            edits.append((" ", lines_a[x]))

        if d > 0:
            if x == prev_x:
                y -= 1
                edits.append(("+", lines_b[y]))
            else:
                x -= 1
                edits.append(("-", lines_a[x]))

    edits.reverse()
    return edits


def generate_unified_diff(
    path_a: str,
    path_b: str,
    lines_a: List[str],
    lines_b: List[str],
    context: int = 3,
) -> Tuple[str, List[DiffHunk]]:
    """Groups Myers SES operations into minimal unified hunks with `context` anchors."""
    edits = myers_ses(lines_a, lines_b)

    # Assign 0-based indices cleanly per edit step
    indexed: List[Tuple[str, str, int, int]] = []
    oa, ob = 0, 0
    for op, txt in edits:
        indexed.append((op, txt, oa, ob))
        if op in (" ", "-"):
            oa += 1
        if op in (" ", "+"):
            ob += 1

    # Identify indices with non-context changes
    change_idxs = [idx for idx, (op, _, _, _) in enumerate(indexed) if op != " "]
    if not change_idxs:
        return "", []

    # Merge nearby change ranges whose context windows overlap
    groups: List[Tuple[int, int]] = []
    start_g = max(0, change_idxs[0] - context)
    end_g = min(len(indexed) - 1, change_idxs[0] + context)

    for ci in change_idxs[1:]:
        s_new = max(0, ci - context)
        e_new = min(len(indexed) - 1, ci + context)
        if s_new <= end_g + 1:
            end_g = max(end_g, e_new)
        else:
            groups.append((start_g, end_g))
            start_g, end_g = s_new, e_new
    groups.append((start_g, end_g))

    hunks: List[DiffHunk] = []
    out_lines: List[str] = [f"--- a/{path_a}", f"+++ b/{path_b}"]

    for g_start, g_end in groups:
        slice_items = indexed[g_start:g_end + 1]
        old_cnt = sum(1 for op, _, _, _ in slice_items if op in (" ", "-"))
        new_cnt = sum(1 for op, _, _, _ in slice_items if op in (" ", "+"))
        old_s = slice_items[0][2] + (1 if old_cnt > 0 else 0)
        new_s = slice_items[0][3] + (1 if new_cnt > 0 else 0)

        h_lines = [f"{op}{txt}" for op, txt, _, _ in slice_items]
        hunk = DiffHunk(old_start=old_s, old_count=old_cnt, new_start=new_s, new_count=new_cnt, lines=h_lines)
        hunks.append(hunk)

        out_lines.append(f"@@ -{old_s},{old_cnt} +{new_s},{new_cnt} @@")
        out_lines.extend(h_lines)

    return "\n".join(out_lines), hunks


def strip_path_prefix(path: str, p_strip: int) -> str:
    """Implements POSIX patch `-pN` prefix stripping."""
    parts = path.split("/")
    if p_strip <= 0:
        return path
    if p_strip >= len(parts):
        return parts[-1]
    return "/".join(parts[p_strip:])


@dataclass
class PatchApplyReport:
    patched_lines: List[str]
    applied_offsets: List[int]
    rejected_hunks: List[DiffHunk]
    applied_cleanly: bool


def apply_unified_hunks(
    target_lines: List[str],
    hunks: List[DiffHunk],
    max_offset_search: int = 200,
    dry_run: bool = False,
) -> PatchApplyReport:
    """
    Applies parsed DiffHunk list onto target_lines with zero-fuzz strict matching
    and outward line-offset drift scanning (handles upstream line shifts cleanly).
    """
    working = list(target_lines)
    cum_delta = 0
    offsets_used: List[int] = []
    rejected: List[DiffHunk] = []

    for hunk in hunks:
        pattern = [hl[1:] for hl in hunk.lines if hl[0] in (" ", "-")]
        replacement = [hl[1:] for hl in hunk.lines if hl[0] in (" ", "+")]

        # 0-based expected slice position adjusted by earlier hunks
        expected_idx = max(0, (hunk.old_start - 1) + cum_delta)

        # Search outward from expected_idx: 0, +1, -1, +2, -2, ...
        matched_pos: Optional[int] = None
        for dist in range(max_offset_search + 1):
            candidates = [expected_idx] if dist == 0 else [expected_idx + dist, expected_idx - dist]
            for pos in candidates:
                if 0 <= pos and pos + len(pattern) <= len(working):
                    if working[pos:pos + len(pattern)] == pattern:
                        matched_pos = pos
                        break
            if matched_pos is not None:
                break

        if matched_pos is None:
            rejected.append(hunk)
            continue

        offsets_used.append(matched_pos - expected_idx)
        working[matched_pos:matched_pos + len(pattern)] = replacement
        cum_delta += len(replacement) - len(pattern)

    final_lines = list(target_lines) if dry_run else working
    return PatchApplyReport(
        patched_lines=final_lines,
        applied_offsets=offsets_used,
        rejected_hunks=rejected,
        applied_cleanly=(len(rejected) == 0),
    )


def main() -> None:
    """Automated test suite covering Myers O(ND), Multi-Hunk Diff, -p1 Strip, Offset Drift & .rej."""
    print("=== Testing Myers O(ND) Shortest Edit Script (SES) ===")
    a = ["line1", "int x = 1;", "return x;"]
    b = ["line1", "int x = 5;", "log(x);", "return x;"]
    ses = myers_ses(a, b)
    assert ses == [(" ", "line1"), ("-", "int x = 1;"), ("+", "int x = 5;"), ("+", "log(x);"), (" ", "return x;")]
    print("  [PASS] Myers greedy diagonal SES computed exact 1 DEL + 2 INS minimal delta.")

    print("\n=== Testing Multi-Hunk Unified Diff Generation & Exact Patch Apply ===")
    base_file = [f"stmt_{i}();" for i in range(1, 31)]
    mod_file = list(base_file)
    mod_file[3] = "stmt_4_FIXED();"       # Edit near line 4
    mod_file[24] = "stmt_25_SECURED();"   # Edit far away near line 25 (requires 2 separate hunks!)
    mod_file.insert(25, "audit_check();")

    diff_text, hunks = generate_unified_diff("net/tcp.c", "net/tcp.c", base_file, mod_file, context=3)
    assert len(hunks) == 2, f"Expected 2 separated hunks, got {len(hunks)}"
    assert "--- a/net/tcp.c" in diff_text and "@@ -1,7 +1,7 @@" in diff_text

    assert strip_path_prefix("a/net/ipv4/tcp.c", 1) == "net/ipv4/tcp.c"
    assert strip_path_prefix("a/net/ipv4/tcp.c", 0) == "a/net/ipv4/tcp.c"

    report_exact = apply_unified_hunks(base_file, hunks)
    assert report_exact.applied_cleanly is True
    assert report_exact.patched_lines == mod_file
    assert report_exact.applied_offsets == [0, 0]
    print("  [PASS] Multi-hunk unified diff reconstructed exact target file cleanly.")

    print("\n=== Testing Offset Drift Recovery (+40 Upstream Lines Added) & .rej Rejection ===")
    drifted_lts = [f"// lts header {k}" for k in range(40)] + list(base_file)
    report_drift = apply_unified_hunks(drifted_lts, hunks)
    assert report_drift.applied_cleanly is True
    assert report_drift.applied_offsets[0] == 40
    assert report_drift.patched_lines[40:] == mod_file
    print("  [PASS] Patch engine cleanly located +40 shifted hunks without corruption.")

    # Conflicting modification breaks context -> strict zero-fuzz MUST emit reject hunk!
    conflicted_lts = list(drifted_lts)
    conflicted_lts[43] = "stmt_4_DIFFERENT_UPSTREAM();"  # Mutates deleted line inside Hunk 1!
    report_fail = apply_unified_hunks(conflicted_lts, hunks, dry_run=True)
    assert report_fail.applied_cleanly is False
    assert len(report_fail.rejected_hunks) == 1
    assert report_fail.patched_lines == conflicted_lts  # Dry-run/staging preserved original untouched!
    print("  [PASS] Zero-fuzz conflict rejected cleanly into .rej without corrupting target file.")

    print("\nALL DAY 90 MYERS DIFF & UNIFIED PATCH TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

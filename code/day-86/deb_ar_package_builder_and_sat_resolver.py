"""
Day 86: Debian Packaging: .deb ar(1) Archive Builder & Version / 3-Way Conffile Engine
======================================================================================
Pure Python standard-library implementation of core Debian packaging internals:
1. POSIX ar(1) binary packager constructing authentic .deb archives with 60-byte headers & even-byte padding.
2. dpkg --compare-versions engine enforcing epoch, upstream, revision, and tilde (~) precedence (< everything).
3. dpkg 3-way conffile upgrade conflict matrix (base_md5 vs disk_md5 vs new_md5).
4. apt Boolean dependency/conflict solver resolving package selections cleanly.
5. Automated verification test suite with strict assertions.
"""

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import re
from typing import Dict, List, Optional, Set, Tuple


AR_GLOBAL_MAGIC = b"!<arch>\n"
AR_HEADER_MAGIC = b"`\n"


class DebArchiveBuilder:
    """Packs and parses authentic 3-member .deb POSIX ar(1) binary containers."""

    @staticmethod
    def pack_member(name: str, payload: bytes, mtime: int = 1700000000) -> bytes:
        """Builds a 60-byte ASCII ar(1) header + payload + even-byte newline alignment."""
        if len(name) > 16:
            raise ValueError(f"ar member name exceeds 16 bytes: {name}")
        hdr = (
            f"{name:<16}"
            f"{mtime:<12}"
            f"{'0':<6}"
            f"{'0':<6}"
            f"{'100644':<8}"
            f"{len(payload):<10}"
        ).encode("ascii") + AR_HEADER_MAGIC
        assert len(hdr) == 60
        pad = b"\n" if (len(payload) % 2 == 1) else b""
        return hdr + payload + pad

    @classmethod
    def build_deb(cls, control_tar_bytes: bytes, data_tar_bytes: bytes, control_ext: str = ".tar.zst") -> bytes:
        """Packs mandatory 3 ordered members: debian-binary -> control.tar.* -> data.tar.*"""
        out = bytearray(AR_GLOBAL_MAGIC)
        out.extend(cls.pack_member("debian-binary", b"2.0\n"))
        out.extend(cls.pack_member(f"control{control_ext}", control_tar_bytes))
        out.extend(cls.pack_member(f"data{control_ext}", data_tar_bytes))
        return bytes(out)

    @classmethod
    def parse_deb(cls, raw_deb: bytes) -> List[Tuple[str, bytes]]:
        """Parses a .deb ar(1) binary stream and returns list of (member_name, payload)."""
        if not raw_deb.startswith(AR_GLOBAL_MAGIC):
            raise ValueError("Invalid .deb global magic (expected '!<arch>\\n')")
        members: List[Tuple[str, bytes]] = []
        offset = len(AR_GLOBAL_MAGIC)
        while offset + 60 <= len(raw_deb):
            hdr = raw_deb[offset:offset + 60]
            if hdr[58:60] != AR_HEADER_MAGIC:
                raise ValueError(f"Corrupt ar header magic at offset {offset}")
            name = hdr[0:16].decode("ascii").rstrip(" /")
            size = int(hdr[48:58].decode("ascii").strip())
            offset += 60
            if offset + size > len(raw_deb):
                raise ValueError(f"Truncated payload for ar member {name}")
            payload = raw_deb[offset:offset + size]
            members.append((name, payload))
            offset += size
            if size % 2 == 1:
                offset += 1  # Skip mandatory alignment byte
        return members


def _debian_char_rank(ch: str) -> int:
    """
    Debian Policy Section 5.6.12 ordering:
    '~' sorts strictly BEFORE everything (including end-of-string / empty)!
    """
    if ch == "~":
        return -1
    if ch == "":
        return 0
    if ch.isalpha():
        return ord(ch)
    return 256 + ord(ch)


def _compare_deb_part(a: str, b: str) -> int:
    """Alternates comparing non-digit runs and numeric integer runs."""
    i, j = 0, 0
    while i < len(a) or j < len(b):
        # 1. Compare non-digit segment character by character
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ca = a[i] if (i < len(a) and not a[i].isdigit()) else ""
            cb = b[j] if (j < len(b) and not b[j].isdigit()) else ""
            ra, rb = _debian_char_rank(ca), _debian_char_rank(cb)
            if ra != rb:
                return -1 if ra < rb else 1
            if ca != "":
                i += 1
            if cb != "":
                j += 1

        # 2. Extract decimal digits and compare numerically
        num_a_start = i
        while i < len(a) and a[i].isdigit():
            i += 1
        num_b_start = j
        while j < len(b) and b[j].isdigit():
            j += 1

        na = int(a[num_a_start:i]) if i > num_a_start else 0
        nb = int(b[num_b_start:j]) if j > num_b_start else 0
        if na != nb:
            return -1 if na < nb else 1

    return 0


def compare_debian_versions(v1: str, v2: str) -> int:
    """
    Implements dpkg --compare-versions (< 0 if v1 < v2, 0 if equal, > 0 if v1 > v2).
    Format: [epoch:]upstream[-revision]
    """
    def split_ver(v: str) -> Tuple[int, str, str]:
        if ":" in v:
            ep_str, rest = v.split(":", 1)
            epoch = int(ep_str)
        else:
            epoch, rest = 0, v
        if "-" in rest:
            upstream, rev = rest.rsplit("-", 1)
        else:
            upstream, rev = rest, ""
        return epoch, upstream, rev

    e1, u1, r1 = split_ver(v1)
    e2, u2, r2 = split_ver(v2)
    if e1 != e2:
        return -1 if e1 < e2 else 1
    cmp_u = _compare_deb_part(u1, u2)
    if cmp_u != 0:
        return cmp_u
    return _compare_deb_part(r1, r2)


class ConffileDecision(Enum):
    KEEP_LOCAL = "KEEP_LOCAL"
    INSTALL_NEW = "INSTALL_NEW"
    BOTH_UNMODIFIED = "BOTH_UNMODIFIED"
    CONFLICT_PROMPT = "CONFLICT_PROMPT"


def resolve_conffile_upgrade(base_content: bytes, disk_content: bytes, new_content: bytes) -> ConffileDecision:
    """Implements dpkg's 3-way MD5 conffile prompt matrix preserving local edits safely."""
    h_base = hashlib.md5(base_content).hexdigest()
    h_disk = hashlib.md5(disk_content).hexdigest()
    h_new = hashlib.md5(new_content).hexdigest()

    if h_disk == h_new:
        return ConffileDecision.BOTH_UNMODIFIED
    if h_new == h_base:
        return ConffileDecision.KEEP_LOCAL
    if h_disk == h_base:
        return ConffileDecision.INSTALL_NEW
    return ConffileDecision.CONFLICT_PROMPT


@dataclass
class DebPackageMeta:
    name: str
    version: str
    depends: List[Tuple[str, str, str]] = field(default_factory=list)  # (pkg, op, min_ver)
    conflicts: Set[str] = field(default_factory=set)
    owned_files: Set[str] = field(default_factory=set)
    replaces: Set[str] = field(default_factory=set)


class AptSolver:
    """Checks satisfiability, version bounds, and file-ownership collisions before unpack."""

    def __init__(self, repo: List[DebPackageMeta]):
        self.repo = repo

    def _matches(self, ver: str, op: str, target: str) -> bool:
        c = compare_debian_versions(ver, target)
        if op == ">=":
            return c >= 0
        if op == "<<":
            return c < 0
        if op == "=":
            return c == 0
        raise ValueError(f"Unsupported op {op}")

    def resolve_install(self, wanted: str, already_installed: Dict[str, DebPackageMeta]) -> List[DebPackageMeta]:
        candidates = [p for p in self.repo if p.name == wanted]
        candidates.sort(key=lambda p: (0, p.version), reverse=False)
        # Pick highest valid candidate via compare_debian_versions
        best = None
        for c in candidates:
            if best is None or compare_debian_versions(c.version, best.version) > 0:
                best = c
        if not best:
            raise RuntimeError(f"E: Unable to locate package {wanted}")

        plan: List[DebPackageMeta] = []
        # Resolve dependencies recursively
        for dep_name, op, min_ver in best.depends:
            inst = already_installed.get(dep_name)
            if inst and self._matches(inst.version, op, min_ver):
                continue
            dep_cands = [p for p in self.repo if p.name == dep_name and self._matches(p.version, op, min_ver)]
            if not dep_cands:
                raise RuntimeError(f"E: Unmet dependency {dep_name} ({op} {min_ver}) for {best.name}")
            chosen_dep = dep_cands[0]
            for dc in dep_cands:
                if compare_debian_versions(dc.version, chosen_dep.version) > 0:
                    chosen_dep = dc
            plan.append(chosen_dep)

        plan.append(best)

        # Verify zero Conflicts or undocumented file ownership overlaps
        for pkg in plan:
            for c_pkg in pkg.conflicts:
                if c_pkg in already_installed:
                    raise RuntimeError(f"dpkg: conflict detected between {pkg.name} and {c_pkg}")
            for inst_name, inst_pkg in already_installed.items():
                overlap = pkg.owned_files & inst_pkg.owned_files
                if overlap and inst_name not in pkg.replaces:
                    raise RuntimeError(f"dpkg: trying to overwrite '{sorted(overlap)[0]}' owned by {inst_name}")

        return plan


def main() -> None:
    """Automated test suite covering .deb ar(1) packing, ~ versioning, 3-way conffiles, and apt conflicts."""
    print("=== Testing .deb POSIX ar(1) Binary Packing & Odd-Byte Padding ===")
    ctrl_tar = b"ODD_CONTROL_BYTES"  # 17 bytes (odd length!) -> needs 1-byte '\n' padding
    data_tar = b"EVEN_DATA_TAR_ARCHIVE!"  # 22 bytes
    deb_bytes = DebArchiveBuilder.build_deb(ctrl_tar, data_tar)
    assert deb_bytes[:8] == b"!<arch>\n"

    parsed = DebArchiveBuilder.parse_deb(deb_bytes)
    assert len(parsed) == 3
    assert parsed[0] == ("debian-binary", b"2.0\n")
    assert parsed[1] == ("control.tar.zst", ctrl_tar)
    assert parsed[2] == ("data.tar.zst", data_tar)
    print("  [PASS] Valid 3-member .deb ar(1) archive packed & unpacked with odd-byte padding.")

    print("\n=== Testing dpkg --compare-versions (~ vs + vs Epoch) ===")
    assert compare_debian_versions("2.1.0~rc1", "2.1.0") < 0, "~rc1 must sort BEFORE 2.1.0"
    assert compare_debian_versions("2.1.0~hotfix1", "2.1.0") < 0, "~hotfix1 sorts BELOW 2.1.0!"
    assert compare_debian_versions("2.1.0+hotfix1", "2.1.0") > 0, "+hotfix1 sorts ABOVE 2.1.0"
    assert compare_debian_versions("1.2", "1.10") < 0, "Numeric comparison: 2 < 10"
    assert compare_debian_versions("1:1.0", "99.0") > 0, "Epoch 1 supersedes epoch 0"
    print("  [PASS] Tilde (~), plus (+), numeric chunking, and epoch precedence verified.")

    print("\n=== Testing dpkg 3-Way Conffile Preservation Matrix ===")
    base = b"workers = 2\n"
    user_edited = b"workers = 8\n"
    new_upstream = b"workers = 4\ntimeout = 30\n"

    assert resolve_conffile_upgrade(base, user_edited, base) == ConffileDecision.KEEP_LOCAL
    assert resolve_conffile_upgrade(base, base, new_upstream) == ConffileDecision.INSTALL_NEW
    assert resolve_conffile_upgrade(base, user_edited, new_upstream) == ConffileDecision.CONFLICT_PROMPT
    assert resolve_conffile_upgrade(base, new_upstream, new_upstream) == ConffileDecision.BOTH_UNMODIFIED
    print("  [PASS] 3-way conffile matrix safely protects sysadmin edits.")

    print("\n=== Testing apt Dependency Selection & File-Overlap Guard ===")
    installed = {
        "corp-base": DebPackageMeta("corp-base", "1.4.0", owned_files={"/etc/corp/rules.yaml"})
    }
    repo = [
        DebPackageMeta("libssl3", "3.0.11"),
        DebPackageMeta("corp-agent", "2.1.0+hotfix1", depends=[("libssl3", ">=", "3.0.0")],
                       owned_files={"/etc/corp/rules.yaml", "/usr/bin/corp-agent"}),
    ]
    solver = AptSolver(repo)
    try:
        solver.resolve_install("corp-agent", installed)
        assert False, "Must abort on unowned file collision without Replaces:"
    except RuntimeError as e:
        assert "trying to overwrite '/etc/corp/rules.yaml'" in str(e)

    repo[1].replaces.add("corp-base")
    plan = solver.resolve_install("corp-agent", installed)
    assert [p.name for p in plan] == ["libssl3", "corp-agent"]
    print("  [PASS] File ownership collision detected cleanly; resolved once Replaces: added.")

    print("\nALL DAY 86 DEBIAN PACKAGING TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

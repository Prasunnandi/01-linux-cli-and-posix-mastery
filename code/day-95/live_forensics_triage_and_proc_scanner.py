"""
Day 95: Live Linux Incident Forensics, Cross-View PID & Timestomp Scanner
=========================================================================
Pure Python standard-library forensic triage engine:
1. Cross-view rootkit detection: compares hooked readdir(/proc) vs direct kill(pid, 0) probe sets.
2. Fileless / unlinked ELF detector flagging '(deleted)' and '/memfd:' executables pinned in RAM.
3. Shannon byte entropy calculator (0.0..8.0 bits/byte) isolating packed/encrypted droppers (>7.15).
4. MACB filesystem inode timestomping detector comparing mtime against kernel immutable ctime/btime.
5. Automated verification test suite with strict assertions.
"""

from collections import Counter
from dataclasses import dataclass
from enum import Enum
import math
from typing import Dict, List, Optional, Set, Tuple


class ArtifactRisk(Enum):
    CLEAN = "CLEAN"
    TIMESTOMPED = "TIMESTOMPED"
    PACKED_OR_ENCRYPTED = "PACKED_OR_ENCRYPTED"
    FILELESS_MEMFD_OR_DELETED = "FILELESS_MEMFD_OR_DELETED"
    HIDDEN_ROOTKIT_PID = "HIDDEN_ROOTKIT_PID"


def shannon_entropy_bits(data: bytes) -> float:
    """Computes Shannon entropy H(X) in bits per byte [0.0 .. 8.0]."""
    if not data:
        return 0.0
    total = len(data)
    counts = Counter(data)
    entropy = 0.0
    for c in counts.values():
        p = c / total
        entropy -= p * math.log2(p)
    return entropy


@dataclass
class ForensicInodeMetadata:
    path: str
    i_nlink: int
    i_count: int
    mtime_epoch: int     # User-modifiable via utimensat(2) / touch -r
    ctime_epoch: int     # Kernel immutable metadata timestamp
    btime_epoch: int     # Filesystem birth/creation timestamp (statx)
    payload_sample: bytes = b""


@dataclass
class ProcessSnapshotEntry:
    pid: int
    exe_target: str
    visible_in_ps_readdir: bool
    responsive_to_kill_0: bool


class LiveForensicsEngine:
    """Runs RFC 3227 Order-of-Volatility triage across processes and VFS inodes."""

    def __init__(self, entropy_threshold: float = 7.15):
        self.entropy_threshold = entropy_threshold

    def detect_hidden_rootkit_pids(
        self, proc_table: List[ProcessSnapshotEntry]
    ) -> List[int]:
        """Cross-view check: V_probe (kill 0) minus V_user (readdir /proc)."""
        hidden: List[int] = []
        for entry in proc_table:
            if entry.responsive_to_kill_0 and not entry.visible_in_ps_readdir:
                hidden.append(entry.pid)
        return sorted(hidden)

    def detect_fileless_or_deleted_execs(
        self, proc_table: List[ProcessSnapshotEntry]
    ) -> List[ProcessSnapshotEntry]:
        suspects: List[ProcessSnapshotEntry] = []
        for entry in proc_table:
            if "(deleted)" in entry.exe_target or entry.exe_target.startswith("/memfd:"):
                suspects.append(entry)
        return suspects

    def inspect_inode_forensics(self, meta: ForensicInodeMetadata) -> Tuple[List[ArtifactRisk], Dict[str, object]]:
        findings: List[ArtifactRisk] = []

        # 1. Detect unlinked file still pinned in RAM by active fd/process (i_nlink=0, i_count>0)
        if meta.i_nlink == 0 and meta.i_count > 0:
            findings.append(ArtifactRisk.FILELESS_MEMFD_OR_DELETED)

        # 2. Detect touch -r / utimensat(2) Timestomping: mtime backdated before creation btime or far behind ctime!
        if meta.mtime_epoch < meta.btime_epoch or (meta.ctime_epoch - meta.mtime_epoch > 86400 * 30 and meta.btime_epoch >= meta.ctime_epoch - 3600):
            findings.append(ArtifactRisk.TIMESTOMPED)

        # 3. Check Shannon Entropy for packed/encrypted shellcode/miners
        ent = shannon_entropy_bits(meta.payload_sample)
        if len(meta.payload_sample) >= 64 and ent >= self.entropy_threshold:
            findings.append(ArtifactRisk.PACKED_OR_ENCRYPTED)

        if not findings:
            findings.append(ArtifactRisk.CLEAN)
        return findings, {"entropy": round(ent, 3), "recoverable_from_proc": meta.i_count > 0}


def main() -> None:
    """Automated test suite covering Shannon Entropy, Timestomping, memfd & Cross-View Rootkits."""
    engine = LiveForensicsEngine(entropy_threshold=7.15)

    print("=== Testing Cross-View PID Rootkit & Fileless memfd_create Detection ===")
    procs = [
        ProcessSnapshotEntry(1, "/usr/lib/systemd/systemd", True, True),
        ProcessSnapshotEntry(842, "/usr/sbin/sshd", True, True),
        ProcessSnapshotEntry(18402, "/memfd:kworker (deleted)", visible_in_ps_readdir=False, responsive_to_kill_0=True),
        ProcessSnapshotEntry(19005, "/tmp/dropper (deleted)", visible_in_ps_readdir=True, responsive_to_kill_0=True),
    ]
    hidden_pids = engine.detect_hidden_rootkit_pids(procs)
    assert hidden_pids == [18402], f"Expected hidden rootkit PID 18402, got {hidden_pids}"

    unlinked = engine.detect_fileless_or_deleted_execs(procs)
    assert [p.pid for p in unlinked] == [18402, 19005]
    print("  [PASS] Cross-view kill(0) exposed hidden rootkit PID 18402 & fileless memfd binary.")

    print("\n=== Testing Shannon Entropy Classifier (Normal ELF vs Packed/Encrypted Dropper) ===")
    normal_text = b"int main() { printf(\"hello world\"); return 0; }\n" * 16
    packed_blob = bytes([(i * 131 + 17) % 256 for i in range(1024)])  # Uniform pseudo-random 256-byte spread (~8.0 bits/B)
    ent_normal = shannon_entropy_bits(normal_text)
    ent_packed = shannon_entropy_bits(packed_blob)
    assert ent_normal < 5.0
    assert ent_packed > 7.9
    print(f"  [PASS] Normal code entropy={ent_normal:.2f} bits/B vs Packed blob entropy={ent_packed:.2f} bits/B.")

    print("\n=== Testing MACB Inode Timestomping & i_nlink=0 RAM Recovery ===")
    # Scenario A: Legitimate 2022 system binary (mtime == btime == ctime in 2022)
    clean_bin = ForensicInodeMetadata(
        path="/usr/bin/curl", i_nlink=1, i_count=0,
        mtime_epoch=1650000000, ctime_epoch=1650000000, btime_epoch=1650000000,
        payload_sample=normal_text,
    )
    risks_clean, _ = engine.inspect_inode_forensics(clean_bin)
    assert risks_clean == [ArtifactRisk.CLEAN]

    # Scenario B: Attacker used `touch -r /usr/bin/curl` on newly created packed binary in 2026 -> unlinked!
    suspect_bin = ForensicInodeMetadata(
        path="/tmp/.sysd", i_nlink=0, i_count=1,
        mtime_epoch=1650000000,   # Forged back to 2022!
        ctime_epoch=1796000000,   # Kernel 2026 metadata clock CANNOT be backdated!
        btime_epoch=1796000000,   # Kernel 2026 inode birth time!
        payload_sample=packed_blob,
    )
    risks_bad, info_bad = engine.inspect_inode_forensics(suspect_bin)
    assert ArtifactRisk.FILELESS_MEMFD_OR_DELETED in risks_bad
    assert ArtifactRisk.TIMESTOMPED in risks_bad
    assert ArtifactRisk.PACKED_OR_ENCRYPTED in risks_bad
    assert info_bad["recoverable_from_proc"] is True
    print("  [PASS] Caught touch -r timestomp + packed entropy + i_nlink=0 RAM-recoverable ELF.")

    print("\nALL DAY 95 LIVE INCIDENT FORENSICS TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

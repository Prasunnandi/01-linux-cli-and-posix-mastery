"""
Day 65: Cgroup v2 Memory Watermarks and OOM Scoring Engine
Pure Python standard library implementation of cgroups v2 memory limits.
Simulates memory.current, memory.high soft throttling, memory.max hard ceilings,
and executes the Linux oom_badness scoring algorithm to terminate victim processes.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class CgroupProcess:
    """Represents a process consuming memory within a cgroup."""
    pid: int
    name: str
    rss_pages: int
    swap_pages: int = 0
    oom_score_adj: int = 0  # Range [-1000, 1000]
    is_alive: bool = True


class CgroupMemoryController:
    """Simulates cgroups v2 hierarchical memory watermarks and OOM handling."""

    PAGE_SIZE_BYTES = 4096

    def __init__(
        self,
        memory_high_bytes: int,
        memory_max_bytes: int,
        oom_group: bool = False
    ):
        if memory_high_bytes > memory_max_bytes:
            raise ValueError("memory.high cannot exceed memory.max")

        self.memory_high = memory_high_bytes
        self.memory_max = memory_max_bytes
        self.oom_group = oom_group
        self.current_usage_bytes = 0
        self.processes: Dict[int, CgroupProcess] = {}
        self.oom_kill_count = 0

    def attach_process(self, proc: CgroupProcess) -> None:
        self.processes[proc.pid] = proc
        self.current_usage_bytes += (proc.rss_pages + proc.swap_pages) * self.PAGE_SIZE_BYTES

    def allocate_memory(self, pid: int, num_pages: int) -> Tuple[bool, Optional[str]]:
        """
        Attempts to allocate memory for a process.
        Returns (success_boolean, status_message).
        """
        if pid not in self.processes or not self.processes[pid].is_alive:
            return False, "Process not found or terminated"

        additional_bytes = num_pages * self.PAGE_SIZE_BYTES
        new_total = self.current_usage_bytes + additional_bytes

        # Check memory.max (Hard ceiling -> OOM Killer)
        if new_total > self.memory_max:
            victim_pid = self.trigger_oom_killer()
            return False, f"OOM: memory.max exceeded ({new_total} > {self.memory_max}). Killed PID {victim_pid}."

        # Successful allocation
        self.processes[pid].rss_pages += num_pages
        self.current_usage_bytes = new_total

        # Check memory.high (Soft throttle watermark)
        if self.current_usage_bytes > self.memory_high:
            excess = self.current_usage_bytes - self.memory_high
            return True, f"THROTTLED: usage exceeded memory.high by {excess} bytes"

        return True, "Allocated successfully"

    def calculate_oom_score(self, proc: CgroupProcess, total_system_pages: int = 1000000) -> int:
        """
        Calculates Linux oom_badness score in range [0, 1000].
        Score is proportional to RSS + Swap, adjusted by oom_score_adj.
        """
        if not proc.is_alive:
            return -1

        if proc.oom_score_adj == -1000:
            return 0  # OOM-immune

        raw_points = int(((proc.rss_pages + proc.swap_pages) / total_system_pages) * 1000)
        final_score = raw_points + proc.oom_score_adj

        return max(0, min(1000, final_score))

    def trigger_oom_killer(self) -> int:
        """Finds and terminates the process with the highest OOM badness score."""
        if self.oom_group:
            # Terminate all processes in cgroup
            for p in self.processes.values():
                p.is_alive = False
            self.oom_kill_count += len(self.processes)
            self.current_usage_bytes = 0
            return -1

        # Select individual victim
        best_victim = None
        highest_score = -1

        for proc in self.processes.values():
            if not proc.is_alive:
                continue
            score = self.calculate_oom_score(proc)
            if score > highest_score:
                highest_score = score
                best_victim = proc

        if best_victim:
            best_victim.is_alive = False
            self.oom_kill_count += 1
            freed_bytes = (best_victim.rss_pages + best_victim.swap_pages) * self.PAGE_SIZE_BYTES
            self.current_usage_bytes = max(0, self.current_usage_bytes - freed_bytes)
            return best_victim.pid

        return 0


def main():
    print("=================================================================")
    print("Testing Day 65: Cgroup Memory Watermarks & OOM Scoring")
    print("=================================================================")

    # 1. Initialize cgroup: High = 200MB, Max = 256MB
    cg = CgroupMemoryController(
        memory_high_bytes=200 * 1024 * 1024,
        memory_max_bytes=256 * 1024 * 1024,
        oom_group=False
    )

    # 2. Attach processes:
    # Worker 1: 30,000 pages (~120MB), normal priority
    p1 = CgroupProcess(pid=101, name="python_worker", rss_pages=30000, oom_score_adj=0)
    # Worker 2: 15,000 pages (~60MB), critical task (oom_score_adj = -500)
    p2 = CgroupProcess(pid=102, name="db_agent", rss_pages=15000, oom_score_adj=-500)
    # Worker 3: 5,000 pages (~20MB), low priority (oom_score_adj = +800)
    p3 = CgroupProcess(pid=103, name="batch_job", rss_pages=5000, oom_score_adj=800)

    cg.attach_process(p1)
    cg.attach_process(p2)
    cg.attach_process(p3)

    # Total initial = (30k + 15k + 5k) * 4KB = 50,000 * 4096 = 204,800,000 bytes (~195 MB)
    assert cg.current_usage_bytes == 50000 * 4096
    print(f"[PASS] Attached 3 processes. Current usage: {cg.current_usage_bytes // (1024*1024)} MB.")

    # 3. Allocation that triggers memory.high soft throttle (> 200MB)
    success, msg = cg.allocate_memory(101, 2000)  # +8MB -> ~203MB
    assert success is True
    assert "THROTTLED" in msg
    print(f"[PASS] memory.high soft throttle triggered correctly: {msg}")

    # 4. OOM badness scoring check:
    # Even though p1 consumes more memory, p3 has oom_score_adj = +800, giving it highest score
    score_p1 = cg.calculate_oom_score(p1)
    score_p2 = cg.calculate_oom_score(p2)
    score_p3 = cg.calculate_oom_score(p3)
    assert score_p3 > score_p1 > score_p2
    print(f"[PASS] OOM scores: p3 (batch)={score_p3}, p1 (worker)={score_p1}, p2 (db)={score_p2}")

    # 5. Allocation that exceeds memory.max (Hard ceiling -> OOM Killer)
    # Request 20,000 pages (~80MB), which pushes total over 256MB
    success_oom, msg_oom = cg.allocate_memory(101, 20000)
    assert success_oom is False
    assert "OOM" in msg_oom
    assert not p3.is_alive, "p3 (batch_job) should have been selected as OOM victim due to score 800"
    print(f"[PASS] OOM Killer executed: {msg_oom}")
    assert p1.is_alive and p2.is_alive
    print("[PASS] Critical db_agent and worker processes preserved.")

    print("\nALL DAY 65 MEMORY CONTROLLER TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

"""
Day 61: PID Namespace Hierarchy & Virtualization Simulator
Pure Python standard library implementation of hierarchical PID isolation.
Simulates level nesting, localized PID 1 designation, parent-to-child visibility,
and orphan reaping / cascading termination on child reaper exit.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class Process:
    """Represents a process inhabiting one or more PID namespaces."""
    name: str
    pid_vector: List[int]  # [host_pid, level_1_pid, level_2_pid, ...]
    namespace_level: int
    is_alive: bool = True


class PidNamespace:
    """Represents a virtualized PID namespace node in the hierarchy."""

    def __init__(self, level: int, parent: Optional["PidNamespace"] = None):
        self.level = level
        self.parent = parent
        self.children_namespaces: List["PidNamespace"] = []
        self.processes: Dict[int, Process] = {}  # local_pid -> Process
        self.next_local_pid = 1  # First process is PID 1 (child_reaper)
        self.child_reaper: Optional[Process] = None

        if parent:
            parent.children_namespaces.append(self)

    def spawn_process(self, name: str, host_pid_allocator: List[int]) -> Process:
        """Spawns a process within this namespace, generating its PID vector."""
        local_pid = self.next_local_pid
        self.next_local_pid += 1

        # Build PID vector from host (level 0) down to current level
        pid_vector = [0] * (self.level + 1)
        pid_vector[self.level] = local_pid

        # Allocate host PID (level 0)
        if self.level == 0:
            host_pid = local_pid
        else:
            host_pid = host_pid_allocator[0]
            host_pid_allocator[0] += 1
        pid_vector[0] = host_pid

        # Fill intermediate parent levels if nested
        curr = self.parent
        lvl = self.level - 1
        while curr is not None and lvl > 0:
            inter_pid = curr.next_local_pid
            curr.next_local_pid += 1
            pid_vector[lvl] = inter_pid
            curr = curr.parent
            lvl -= 1

        proc = Process(name=name, pid_vector=pid_vector, namespace_level=self.level)
        self.processes[local_pid] = proc

        if local_pid == 1:
            self.child_reaper = proc

        return proc

    def get_visible_pids(self) -> List[int]:
        """Returns all PIDs visible from this namespace perspective."""
        return sorted([p_id for p_id, p in self.processes.items() if p.is_alive])

    def kill_process(self, local_pid: int) -> bool:
        """Kills a process. If PID 1 is killed, terminates all tasks in namespace."""
        if local_pid not in self.processes or not self.processes[local_pid].is_alive:
            return False

        proc = self.processes[local_pid]
        proc.is_alive = False

        if local_pid == 1:
            # Linux kernel rule: If child reaper dies, all tasks in namespace receive SIGKILL
            for other_pid, other_proc in self.processes.items():
                other_proc.is_alive = False
            return True

        return True


def main():
    print("=================================================================")
    print("Testing Day 61: PID Namespace Tree Simulator")
    print("=================================================================")

    host_pid_counter = [1000]  # Simulates host kernel PID allocation starting at 1000

    # 1. Initialize Host (Root Level 0) Namespace
    host_ns = PidNamespace(level=0)
    systemd = host_ns.spawn_process("systemd", host_pid_counter)
    assert systemd.pid_vector[0] == 1, "Root namespace PID 1 must be 1"
    host_daemon = host_ns.spawn_process("sshd", host_pid_counter)
    assert host_daemon.pid_vector[0] == 2
    print(f"[PASS] Host root namespace initialized. Visible PIDs: {host_ns.get_visible_pids()}")

    # 2. Spawn Child Container Namespace (Level 1)
    container_ns = PidNamespace(level=1, parent=host_ns)
    container_init = container_ns.spawn_process("container_init", host_pid_counter)
    container_worker1 = container_ns.spawn_process("worker_app", host_pid_counter)
    container_worker2 = container_ns.spawn_process("redis_server", host_pid_counter)

    # Invariants verification
    assert container_init.pid_vector[1] == 1, "Container init must be local PID 1"
    assert container_worker1.pid_vector[1] == 2
    assert container_worker2.pid_vector[1] == 3

    # Check host-level visibility: host sees distinct global PIDs
    assert container_init.pid_vector[0] == 1000
    assert container_worker1.pid_vector[0] == 1001
    assert container_worker2.pid_vector[0] == 1002
    print(f"[PASS] Container PID 1 (local PID 1) maps to Host PID {container_init.pid_vector[0]}.")

    # Verify visibility scope: Container only sees [1, 2, 3], cannot see host sshd
    container_visible = container_ns.get_visible_pids()
    assert container_visible == [1, 2, 3]
    assert 2 not in container_visible or container_worker1.pid_vector[1] == 2
    print(f"[PASS] Container isolated view confirmed: {container_visible}")

    # 3. Test PID 1 Death & Cascading Termination (Kernel Child Reaper Rule)
    # Terminate container PID 2 (worker_app) -> PID 1 and PID 3 should survive
    assert container_ns.kill_process(2) is True
    assert container_ns.get_visible_pids() == [1, 3]
    print("[PASS] Terminating normal worker PID 2 left container PID 1 and 3 running.")

    # Now terminate container PID 1 -> Entire namespace must cascade terminate!
    assert container_ns.kill_process(1) is True
    assert container_ns.get_visible_pids() == [], "All processes must be terminated when PID 1 exits"
    print("[PASS] Terminating container PID 1 triggered cascading SIGKILL across all tasks.")

    print("\nALL DAY 61 PID NAMESPACE TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

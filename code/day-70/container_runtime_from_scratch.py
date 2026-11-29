"""
Day 70: Milestone 2: Complete Container Runtime Engine Simulator
Pure Python standard library implementation of an end-to-end container engine.
Synthesizes:
1. Namespaces (PID, Mount, UTS, Net, User)
2. Control Groups v2 (CPU CFS quota, Memory watermark limits)
3. OverlayFS layered root filesystem
4. Pivot_root containment jail
5. Seccomp-BPF syscall whitelist filtering
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class ContainerConfig:
    """Full container runtime specification."""
    container_id: str
    hostname: str
    cpu_quota_usec: int
    cpu_period_usec: int
    memory_max_bytes: int
    allowed_syscalls: List[str]
    rootfs_layers: List[Dict[str, str]]


class ContainerRuntime:
    """End-to-end container isolation and execution pipeline."""

    def __init__(self, config: ContainerConfig):
        self.config = config
        self.state = "CREATED"
        self.host_pid = 1050  # Allocated on host
        self.container_pid = 1 # Local PID 1 in container PID namespace

        # Subsystems initialized
        self.namespaces_active = False
        self.cgroup_configured = False
        self.overlayfs_mounted = False
        self.pivot_root_locked = False
        self.seccomp_installed = False

        self.execution_log: List[str] = []

    def step1_configure_cgroups(self) -> None:
        """Configures cgroups v2 resource ceilings."""
        self.cgroup_configured = True
        self.execution_log.append(
            f"CGROUPS_V2: cpu.max={self.config.cpu_quota_usec}/{self.config.cpu_period_usec}, "
            f"memory.max={self.config.memory_max_bytes}"
        )

    def step2_unshare_namespaces(self) -> None:
        """Unshares PID, Mount, UTS, Net, and User namespaces."""
        self.namespaces_active = True
        self.execution_log.append(
            f"NAMESPACES: Unshared PID(local=1, host={self.host_pid}), UTS(name={self.config.hostname}), "
            "MOUNT(MS_PRIVATE), NET, USER"
        )

    def step3_mount_overlayfs(self) -> None:
        """Assembles read-only lower layers and read-write upper layer."""
        self.overlayfs_mounted = True
        self.execution_log.append(
            f"OVERLAYFS: Merged {len(self.config.rootfs_layers)} lower layers with upper read-write layer"
        )

    def step4_execute_pivot_root(self) -> None:
        """Executes atomic pivot_root and permanently detaches old host root."""
        self.pivot_root_locked = True
        self.execution_log.append("PIVOT_ROOT: Old host root unmounted via umount2(MNT_DETACH)")

    def step5_install_seccomp(self) -> None:
        """Attaches Seccomp-BPF syscall whitelist filter."""
        self.seccomp_installed = True
        self.execution_log.append(
            f"SECCOMP_BPF: Whitelisted {len(self.config.allowed_syscalls)} syscalls; blocked dangerous syscalls"
        )

    def run(self) -> bool:
        """Executes the full 5-stage container lifecycle pipeline."""
        self.step1_configure_cgroups()
        self.step2_unshare_namespaces()
        self.step3_mount_overlayfs()
        self.step4_execute_pivot_root()
        self.step5_install_seccomp()

        self.state = "RUNNING"
        self.execution_log.append(f"EXECVE: Container {self.config.container_id} PID 1 running workload /bin/sh")
        return True

    def execute_syscall(self, syscall_name: str) -> Tuple[bool, str]:
        """Validates if a syscall attempted by the container workload is allowed."""
        if not self.seccomp_installed:
            return True, "Allowed (Seccomp not active)"

        if syscall_name in self.config.allowed_syscalls:
            return True, f"PERMITTED: {syscall_name} executed"
        else:
            return False, f"BLOCKED: {syscall_name} rejected with EPERM by Seccomp BPF"


def main():
    print("=================================================================")
    print("Testing Day 70: Milestone 2: Complete Container Runtime Engine")
    print("=================================================================")

    # 1. Define container configuration
    cfg = ContainerConfig(
        container_id="box-c01",
        hostname="production-worker-node",
        cpu_quota_usec=100000,     # 1.0 core
        cpu_period_usec=100000,
        memory_max_bytes=256 * 1024 * 1024,  # 256 MB
        allowed_syscalls=["read", "write", "openat", "close", "fstat", "exit", "exit_group"],
        rootfs_layers=[{"bin/sh": "binary", "etc/os-release": "Alpine Linux"}]
    )

    # 2. Instantiate and launch container
    runtime = ContainerRuntime(cfg)
    assert runtime.state == "CREATED"

    success = runtime.run()
    assert success is True
    assert runtime.state == "RUNNING"
    assert runtime.cgroup_configured is True
    assert runtime.namespaces_active is True
    assert runtime.overlayfs_mounted is True
    assert runtime.pivot_root_locked is True
    assert runtime.seccomp_installed is True

    print(f"[PASS] Container {cfg.container_id} pipeline initialized successfully.")
    for entry in runtime.execution_log:
        print(f"  -> {entry}")

    # 3. Test syscall filtering inside container
    # Allowed syscalls
    ok_read, msg_read = runtime.execute_syscall("read")
    assert ok_read is True
    ok_write, msg_write = runtime.execute_syscall("write")
    assert ok_write is True
    print("[PASS] Whitelisted syscalls (read, write) executed without restriction.")

    # Blocked dangerous syscalls (reboot, ptrace, bpf)
    blocked_reboot, msg_reboot = runtime.execute_syscall("reboot")
    assert blocked_reboot is False
    assert "EPERM" in msg_reboot
    blocked_bpf, msg_bpf = runtime.execute_syscall("bpf")
    assert blocked_bpf is False
    print(f"[PASS] Dangerous syscalls correctly intercepted: {msg_reboot}")

    print("\nALL DAY 70 MILESTONE 2 CONTAINER RUNTIME TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

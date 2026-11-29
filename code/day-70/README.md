# Day 70: Milestone 2: Complete Container Runtime Engine

## 1. What Are We Building & Why Does It Matter?
Modern container engines (such as Docker, Podman, and containerd/runc) are often viewed as complex black boxes. In reality, a Linux container is not an emulation or virtual machine; it is simply a standard Linux process executing with specific kernel boundaries configured.

In this milestone capstone, we synthesize every kernel primitive mastered over the past 10 days into a unified, production-grade container runtime:
1. **Linux Namespaces**: PID, Mount, UTS, Network, and User namespaces isolate process tables, mount points, hostnames, network interfaces, and user IDs.
2. **Control Groups v2**: CPU bandwidth quotas (`cpu.max`) and Memory watermarks (`memory.max`) prevent resource starvation.
3. **OverlayFS**: Merges read-only image layers with an ephemeral read-write upper layer using Copy-on-Write (CoW).
4. **Pivot_Root Jail**: Atomically swaps the mount namespace root and permanently unmounts the host filesystem via `umount2(MNT_DETACH)`.
5. **Seccomp-BPF**: Attaches an in-kernel bytecode filter whitelisting safe system calls and blocking dangerous syscalls (like `reboot` or `ptrace`).

In this lab, we build an end-to-end container runtime simulator that executes this multi-stage initialization pipeline.

## 2. Python Concepts for Beginners
Here are the foundational Python concepts demonstrated in this project:

- **Pipeline Design Pattern**:
  Executing a series of distinct configuration stages sequentially to transition system state:
  ```python
  def run(self):
      self.step1_configure_cgroups()
      self.step2_unshare_namespaces()
      self.step3_mount_overlayfs()
      self.step4_execute_pivot_root()
      self.step5_install_seccomp()
  ```
- **State Machine Tracking**:
  Managing container lifecycle transitions (`CREATED` $	o$ `RUNNING` $	o$ `STOPPED`).
- **Comprehensive Audit Logging**:
  Storing execution telemetry in an audit list (`execution_log`) for operational verification.

## 3. Step-by-Step Code Walkthrough
1. **`ContainerConfig` Dataclass**: Captures container ID, hostname, CPU CFS limits, memory ceilings, allowed syscalls, and rootfs layers.
2. **`ContainerRuntime` Class**:
   - Manages state, host PID allocation, and container local PID 1.
   - `step1_configure_cgroups()`: Sets resource limits.
   - `step2_unshare_namespaces()`: Virtualizes PID, UTS, Mount, Net, and User domains.
   - `step3_mount_overlayfs()`: Merges lower image layers with upper read-write storage.
   - `step4_execute_pivot_root()`: Traps the workload inside the rootfs.
   - `step5_install_seccomp()`: Attaches BPF syscall filters.
   - `execute_syscall()`: Simulates in-kernel seccomp filtering during execution.

## 4. How to Run & Expected Output
Execute the test script directly from your terminal:
```bash
python code/day-70/container_runtime_from_scratch.py
```

Expected terminal output:
```text
=================================================================
Testing Day 70: Milestone 2: Complete Container Runtime Engine
=================================================================
[PASS] Container box-c01 pipeline initialized successfully.
  -> CGROUPS_V2: cpu.max=100000/100000, memory.max=268435456
  -> NAMESPACES: Unshared PID(local=1, host=1050), UTS(name=production-worker-node), MOUNT(MS_PRIVATE), NET, USER
  -> OVERLAYFS: Merged 1 lower layers with upper read-write layer
  -> PIVOT_ROOT: Old host root unmounted via umount2(MNT_DETACH)
  -> SECCOMP_BPF: Whitelisted 7 syscalls; blocked dangerous syscalls
  -> EXECVE: Container box-c01 PID 1 running workload /bin/sh
[PASS] Whitelisted syscalls (read, write) executed without restriction.
[PASS] Dangerous syscalls correctly intercepted: BLOCKED: reboot rejected with EPERM by Seccomp BPF

ALL DAY 70 MILESTONE 2 CONTAINER RUNTIME TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **Skipping Initialization Steps**:
  *Cause*: Attempting to execute `pivot_root` before mounting the OverlayFS rootfs.
  *Fix*: Maintain the strict 5-stage order: Cgroups $	o$ Namespaces $	o$ OverlayFS $	o$ Pivot_root $	o$ Seccomp $	o$ Exec.
- **Syscall Filter False Positives**:
  *Cause*: Forgetting to whitelist fundamental runtime syscalls like `fstat` or `exit_group`.
  *Fix*: Base application whitelists on standard POSIX minimum runtime profiles (~150 syscalls).
- **Incomplete Isolation State**:
  *Cause*: Failure to flag `pivot_root_locked` or `namespaces_active`.
  *Fix*: Assert that every subsystem flag is set to `True` before launching the workload.

## 6. Beginner Exercises & Challenges
1. **Interactive Shell Simulator**: Implement a mock terminal loop where users type commands inside the simulated container and the engine checks permissions.
2. **Multi-Container Pod Network**: Connect two `ContainerRuntime` instances via a virtual ethernet pair and verify inter-container pinging.
3. **Rootless User Map Extension**: Integrate the Day 63 user namespace UID mapping engine so container root maps to an unprivileged host UID.

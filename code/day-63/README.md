# Day 63: User Namespace UID/GID Mapping Engine

## 1. What Are We Building & Why Does It Matter?
In traditional container setups without user namespaces, running as UID 0 (`root`) inside the container means running as UID 0 on the host kernel. If a container breakout vulnerability occurs (such as a flaw in `runc`, Docker, or the Linux kernel VFS), the attacker escapes directly with full root privileges over the entire physical server.

User namespaces (`CLONE_NEWUSER`) eliminate this threat by decoupling inside-container identities from outside-host identities. Through the `/proc/[pid]/uid_map` and `gid_map` interfaces, the kernel establishes a bidirectional translation table:
- Inside the container, a process operates as UID 0 (`root`), allowing it to install packages, bind low network ports, and manage local processes.
- Outside on the host, the kernel maps that same process to an unprivileged user (e.g. Host UID 1000) or subordinate UID (e.g. 100000).

If the process attempts to write to host files owned by true host root (UID 0), the kernel denies access with `EACCES`. In this lab, we build an RFC/kernel-compliant UID translation and permission validation engine.

## 2. Python Concepts for Beginners
Here are the essential Python techniques used in this project:

- **Range Boundary Arithmetic**:
  Checking if a given identifier falls within an extent range and calculating its translated offset:
  ```python
  if ext.inside_start <= uid < ext.inside_start + ext.length:
      offset = uid - ext.inside_start
      return ext.outside_start + offset
  ```
- **State Locking Flags**:
  Simulating kernel "write-once" file locks using boolean flags:
  ```python
  if self.is_locked:
      raise PermissionError("EPERM: cannot modify locked mapping")
  self.is_locked = True
  ```
- **Sentinel Overflow Values**:
  Using class-level constants for kernel overflow values (e.g. `OVERFLOW_UID = 65534` representing `nobody`).
- **Tuple Unpacking in Dataclass Instantiation**:
  Cleanly converting configuration tuples into structured objects:
  ```python
  self.extents = [UidExtent(*line) for line in map_lines]
  ```

## 3. Step-by-Step Code Walkthrough
1. **`UidExtent`**: Dataclass representing a single mapping entry containing `inside_start`, `outside_start`, and `length`.
2. **`UserNamespaceUidMap`**:
   - Manages the active translation table.
   - Enforces the kernel invariant that mappings can be written exactly once.
   - Implements `translate_to_host()` to compute host identity.
   - Implements `translate_to_container()` to map host ownership back to container users.
   - Falls back to `OVERFLOW_UID` (65534 / `nobody`) for any unmapped identity.
3. **`can_access_host_resource()`**: Simulates kernel DAC (Discretionary Access Control) checks, confirming that container root cannot modify host root files.

## 4. How to Run & Expected Output
Execute the test script directly from your terminal:
```bash
python code/day-63/user_namespace_uid_map_engine.py
```

Expected terminal output:
```text
=================================================================
Testing Day 63: User Namespace UID Map Engine
=================================================================
[PASS] Kernel write-once lock enforced on uid_map.
[PASS] Container root (UID 0) correctly maps to Host UID 1000.
[PASS] Subordinate UID bidirectional translation verified.
[PASS] Unmapped host root (UID 0) maps to safe overflow UID 65534.
[PASS] Rootless security invariant validated: Container root denied access to host root files.

ALL DAY 63 USER NAMESPACE TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **`PermissionError: EPERM`**:
  *Cause*: Attempting to call `write_map()` multiple times on the same namespace.
  *Fix*: The Linux kernel allows writing to `uid_map` only once per namespace lifecycle.
- **Off-by-One Range Errors**:
  *Cause*: Using `<=` instead of `<` on the upper range boundary (`ext.inside_start + ext.length`).
  *Fix*: A range of length $L$ starting at $S$ spans $[S, S + L - 1]$.
- **Inadvertent Root Escalation**:
  *Cause*: Mapping container UID 0 to host UID 0.
  *Fix*: In rootless containers, container UID 0 must always map to an unprivileged host UID $\ge 1000$.
- **`ValueError: Too many extents`**:
  *Cause*: Providing more than 5 mapping extents without setuid helper binaries like `newuidmap`.
  *Fix*: Consolidate mapping ranges into continuous chunks.

## 6. Beginner Exercises & Challenges
1. **Multi-User Subgid Mapper**: Extend the engine to handle `/etc/subgid` and verify that group permissions map correctly alongside user IDs.
2. **Overlap Detector**: Add validation in `write_map()` that rejects conflicting or overlapping mapping ranges, matching kernel VFS verification logic.
3. **Capability Filter Simulator**: Implement a check verifying that `CAP_SYS_ADMIN` held inside the user namespace grants no capabilities against resources owned by host root.
4. **File Ownership Transition Simulator**: Write a function that takes a simulated file inode and checks how `chown` behaves when invoked by an unprivileged container user.

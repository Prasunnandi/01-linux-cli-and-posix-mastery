# Day 67: Chroot Jailbreak & Pivot_Root Validator

## 1. What Are We Building & Why Does It Matter?
Filesystem containment is the earliest pillar of Linux process isolation. The `chroot(2)` (change root) system call was introduced to restrict a process to a designated directory subtree.

However, `chroot` was never designed as a complete security boundary. If a process holding root privileges retains or acquires an open file descriptor pointing outside its root, it can execute the classic **chroot breakout**:
1. Open a file descriptor to the current jail directory: `fd = open(".", O_RDONLY)`.
2. Chroot into a deeper subdirectory: `chroot("sub_dir")`.
3. Jump back using `fchdir(fd)`. Now the process's working directory is an *ancestor* of its new root!
4. Climb upward with `chdir("..")` until the true host root is reached.

Modern container runtimes (such as runc and containerd) abandon `chroot` in favor of `pivot_root(2)`, which atomically detaches the host filesystem from the container's mount namespace. In this lab, we build an exact Virtual Filesystem (VFS) traversal model, demonstrate the chroot jailbreak exploit, and prove why `pivot_root` makes escape mathematically impossible.

## 2. Python Concepts for Beginners
Here are the foundational Python concepts demonstrated in this project:

- **Tree Node Representation**:
  Modeling filesystem directories as linked nodes with references to `parent` and a dictionary of `children`:
  ```python
  @dataclass
  class VfsNode:
      name: str
      parent: Optional["VfsNode"]
      children: dict = field(default_factory=dict)
  ```
- **Simulating Kernel Path Resolution**:
  Implementing the exact Linux VFS check: `..` is blocked if and only if `fs_pwd == fs_root`:
  ```python
  if self.fs_pwd == self.fs_root:
      return  # Block upward traversal
  self.fs_pwd = self.fs_pwd.parent
  ```
- **Atomic Pointer Detachment**:
  Simulating `pivot_root` + `umount2(MNT_DETACH)` by setting `node.parent = None`.
- **File Descriptor Tables in Userspace**:
  Modeling the kernel file descriptor table as a simple integer-to-object dictionary:
  ```python
  self.open_fds: dict[int, VfsNode] = {}
  ```

## 3. Step-by-Step Code Walkthrough
1. **`VfsNode` Class**: Represents an individual directory inode, tracking its name, parent directory, and child entries.
2. **`VfsProcessContext` Class**:
   - Manages the process's active `fs_root`, `fs_pwd`, and open directory file descriptors (`open_fds`).
   - `traverse_upward()`: Simulates resolving `..` in the kernel VFS.
   - `fchdir()`: Changes working directory to the node referenced by an open file descriptor.
   - `pivot_root()`: Severing the connection to parent host inodes and setting the container directory as the ultimate root.

## 4. How to Run & Expected Output
Execute the test script directly from your terminal:
```bash
python code/day-67/chroot_jailbreak_and_pivot_root_validator.py
```

Expected terminal output:
```text
=================================================================
Testing Day 67: Chroot Jailbreak & Pivot_Root Validator
=================================================================
[PASS] Normal relative traversal is confined within chroot.
[PASS] Chroot jailbreak successfully reproduced! Escaped to host root: /
[PASS] pivot_root atomic detachment verified: escape mathematically impossible.

ALL DAY 67 CHROOT & PIVOT_ROOT TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **Infinite Recursion on Path Resolution**:
  *Cause*: Global root nodes having `parent == self`, causing `while curr.parent:` to loop infinitely.
  *Fix*: Check `while curr.parent is not None and curr.parent != curr`.
- **False Escape in Simulator**:
  *Cause*: Forgetting to verify `fs_pwd == fs_root` inside `traverse_upward()`.
  *Fix*: Ensure the root identity check runs prior to parent navigation.
- **Dangling Open File Descriptors**:
  *Cause*: Failing to clear `open_fds` during `pivot_root`.
  *Fix*: A secure container runtime must close all inherited file descriptors pointing outside the container rootfs.
- **`KeyError` when Opening Missing Directories**:
  *Cause*: Calling `open_dir()` on invalid child keys.
  *Fix*: Validate existence before accessing `children[name]`.

## 6. Beginner Exercises & Challenges
1. **Multi-Step Breakout**: Write an automated loop that detects how many levels deep a chroot is and issues the exact number of `..` traversals needed to reach host root.
2. **Read-Only Root Filesystem Enforcer**: Implement a permission check that blocks any write operations (`O_WRONLY` / `O_CREAT`) when the rootfs is mounted with `MS_RDONLY`.
3. **Mount Namespace Propagation Simulator**: Extend the simulator to model `MS_SHARED` vs `MS_PRIVATE` mount event broadcasts across nested namespaces.
4. **Symlink Escape Detector**: Implement path resolution that follows symbolic links and detects if a symlink traverses outside `fs_root`.

"""
Day 67: Chroot Jailbreak & Pivot_Root Filesystem Containment Validator
Pure Python standard library implementation of filesystem isolation security.
Simulates VFS directory tree traversal, demonstrates why raw chroot is vulnerable
to fchdir / .. breakout attacks, and validates pivot_root atomic root eviction.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class VfsNode:
    """Represents an inode in the Virtual Filesystem directory tree."""
    name: str
    parent: Optional["VfsNode"]
    children: Dict[str, "VfsNode"] = field(default_factory=dict)
    is_mount_point: bool = False

    def get_path(self) -> str:
        """Computes absolute path from global root."""
        if self.parent is None or self.parent == self:
            return "/"
        path_components = []
        curr = self
        while curr.parent is not None and curr.parent != curr:
            path_components.append(curr.name)
            curr = curr.parent
        return "/" + "/".join(reversed(path_components))


class VfsProcessContext:
    """Simulates a process resolving paths within the Linux Virtual Filesystem."""

    def __init__(self, global_root: VfsNode):
        self.global_root = global_root
        self.fs_root = global_root  # Current root directory ('/')
        self.fs_pwd = global_root   # Current working directory
        self.open_fds: Dict[int, VfsNode] = {}
        self.next_fd = 3

    def open_dir(self, node: VfsNode) -> int:
        fd = self.next_fd
        self.next_fd += 1
        self.open_fds[fd] = node
        return fd

    def chroot(self, target_node: VfsNode) -> None:
        """Alters the process root pointer (fs_root)."""
        self.fs_root = target_node

    def chdir(self, target_node: VfsNode) -> None:
        """Alters the process working directory (fs_pwd)."""
        self.fs_pwd = target_node

    def fchdir(self, fd: int) -> bool:
        """Restores working directory from an open directory file descriptor."""
        if fd in self.open_fds:
            self.fs_pwd = self.open_fds[fd]
            return True
        return False

    def traverse_upward(self) -> None:
        """
        Simulates resolving '..' in the VFS.
        Crucial VFS Rule: '..' is blocked if and only if self.fs_pwd == self.fs_root.
        """
        if self.fs_pwd == self.fs_root:
            # Reached root; '..' cannot climb higher
            return

        if self.fs_pwd.parent is not None:
            self.fs_pwd = self.fs_pwd.parent

    def pivot_root(self, new_root: VfsNode) -> None:
        """
        Simulates atomic pivot_root in an isolated Mount namespace.
        Permanently detaches the old host root, making escape impossible.
        """
        new_root.parent = None  # Detaches old host filesystem entirely
        self.fs_root = new_root
        self.fs_pwd = new_root
        self.open_fds.clear()  # Drop all outside file descriptors


def build_sample_filesystem() -> Tuple[VfsNode, VfsNode, VfsNode]:
    """
    Constructs a sample directory hierarchy:
    / (root)
      ├── etc
      ├── var
      └── jail_dir
           └── sub_dir
    """
    root = VfsNode(name="", parent=None)
    root.parent = root  # Root is self-referential parent

    etc = VfsNode(name="etc", parent=root)
    var = VfsNode(name="var", parent=root)
    jail = VfsNode(name="jail_dir", parent=root)
    sub = VfsNode(name="sub_dir", parent=jail)

    root.children["etc"] = etc
    root.children["var"] = var
    root.children["jail_dir"] = jail
    jail.children["sub_dir"] = sub

    return root, jail, sub


def main():
    print("=================================================================")
    print("Testing Day 67: Chroot Jailbreak & Pivot_Root Validator")
    print("=================================================================")

    # 1. Setup sample filesystem
    root_node, jail_node, sub_node = build_sample_filesystem()

    # 2. Demonstrate the classical Chroot Jailbreak
    ctx = VfsProcessContext(global_root=root_node)

    # Process is placed inside jail_node
    ctx.chroot(jail_node)
    ctx.chdir(jail_node)
    assert ctx.fs_root == jail_node
    assert ctx.fs_pwd == jail_node

    # Normal traversal blocked: climbing '..' remains at jail_node
    ctx.traverse_upward()
    assert ctx.fs_pwd == jail_node, "Normal '..' must not escape chroot"
    print("[PASS] Normal relative traversal is confined within chroot.")

    # THE EXPLOIT:
    # Step A: Open a file descriptor to current directory inside the jail
    saved_fd = ctx.open_dir(ctx.fs_pwd)

    # Step B: Chroot into a deeper nested subdirectory
    ctx.chroot(sub_node)
    assert ctx.fs_root == sub_node

    # Step C: Use fchdir(saved_fd) to jump to jail_node (which is now OUTSIDE sub_node!)
    assert ctx.fchdir(saved_fd) is True
    assert ctx.fs_pwd == jail_node
    assert ctx.fs_pwd != ctx.fs_root

    # Step D: Now climb '..' repeatedly! Because fs_pwd != fs_root, VFS allows traversal upward!
    ctx.traverse_upward()  # Climbs from jail_node up to true host root!
    assert ctx.fs_pwd == root_node
    ctx.chroot(ctx.fs_pwd)  # Redefine root to true host root!
    assert ctx.fs_root == root_node
    print(f"[PASS] Chroot jailbreak successfully reproduced! Escaped to host root: {ctx.fs_root.get_path()}")

    # 3. Validate Secure Containment via pivot_root
    # Rebuild filesystem and isolate via pivot_root
    fresh_root, fresh_jail, _ = build_sample_filesystem()
    secure_ctx = VfsProcessContext(global_root=fresh_root)

    # Execute pivot_root onto fresh_jail
    secure_ctx.pivot_root(fresh_jail)
    assert secure_ctx.fs_root == fresh_jail
    assert secure_ctx.fs_pwd == fresh_jail

    # Verify that parent is completely severed
    assert fresh_jail.parent is None
    secure_ctx.traverse_upward()
    assert secure_ctx.fs_pwd == fresh_jail, "Cannot climb past detached root"
    print("[PASS] pivot_root atomic detachment verified: escape mathematically impossible.")

    print("\nALL DAY 67 CHROOT & PIVOT_ROOT TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

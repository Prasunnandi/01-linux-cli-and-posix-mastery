"""
Day 63: User Namespace UID/GID Mapping Engine
Pure Python standard library implementation of Linux user namespace translation.
Parses /proc/[pid]/uid_map extents, performs bidirectional UID translation,
and enforces security invariants (rootless container privilege reduction).
"""

from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class UidExtent:
    """Represents a single range mapping line from /proc/[pid]/uid_map."""
    inside_start: int
    outside_start: int
    length: int


class UserNamespaceUidMap:
    """Implements kernel UID/GID mapping and translation tables."""

    OVERFLOW_UID = 65534  # Linux standard 'nobody' / overflow UID

    def __init__(self, owner_uid: int):
        self.owner_uid = owner_uid
        self.extents: List[UidExtent] = []
        self.is_locked = False  # uid_map can only be written once!

    def write_map(self, map_lines: List[Tuple[int, int, int]]) -> None:
        """
        Configures mapping extents (format: inside_uid, outside_uid, count).
        Enforces kernel rule: map can be written exactly once.
        """
        if self.is_locked:
            raise PermissionError("EPERM: uid_map has already been written and is locked")

        if len(map_lines) > 5:
            # Linux kernel limit for unprivileged user namespaces without newuidmap
            raise ValueError("Too many extents: maximum 5 extents without helper binary")

        self.extents = [UidExtent(*line) for line in map_lines]
        self.is_locked = True

    def translate_to_host(self, inside_uid: int) -> int:
        """Translates an internal container UID to the corresponding host UID."""
        for ext in self.extents:
            if ext.inside_start <= inside_uid < ext.inside_start + ext.length:
                offset = inside_uid - ext.inside_start
                return ext.outside_start + offset
        return self.OVERFLOW_UID

    def translate_to_container(self, host_uid: int) -> int:
        """Translates a host UID to the corresponding internal container UID."""
        for ext in self.extents:
            if ext.outside_start <= host_uid < ext.outside_start + ext.length:
                offset = host_uid - ext.outside_start
                return ext.inside_start + offset
        return self.OVERFLOW_UID

    def can_access_host_resource(self, inside_uid: int, target_host_owner: int) -> bool:
        """
        Verifies if an action inside the container can modify a host file.
        Security Invariant: Even if inside_uid == 0 (root), it only has access
        if its mapped host UID matches target_host_owner.
        """
        effective_host_uid = self.translate_to_host(inside_uid)
        return effective_host_uid == target_host_owner


def main():
    print("=================================================================")
    print("Testing Day 63: User Namespace UID Map Engine")
    print("=================================================================")

    # Setup: Developer has Host UID 1000 and subuid range 100000..165535
    engine = UserNamespaceUidMap(owner_uid=1000)

    # Configure mapping:
    # 1. Container UID 0 (root) -> Host UID 1000 (developer)
    # 2. Container UIDs 1..65535 -> Host UIDs 100000..165534
    map_rules = [
        (0, 1000, 1),           # Root in container is unprivileged user on host
        (1, 100000, 65535)      # Subordinate user range
    ]
    engine.write_map(map_rules)

    # Test 1: Write once enforcement
    try:
        engine.write_map([(0, 2000, 1)])
        assert False, "Should raise PermissionError on second write"
    except PermissionError:
        print("[PASS] Kernel write-once lock enforced on uid_map.")

    # Test 2: Internal Root translates to Developer on Host
    assert engine.translate_to_host(0) == 1000
    print(f"[PASS] Container root (UID 0) correctly maps to Host UID {engine.translate_to_host(0)}.")

    # Test 3: Subordinate range translation
    assert engine.translate_to_host(1) == 100000
    assert engine.translate_to_host(100) == 100099
    assert engine.translate_to_container(100099) == 100
    print("[PASS] Subordinate UID bidirectional translation verified.")

    # Test 4: Unmapped UID falls back to overflow UID (nobody / 65534)
    assert engine.translate_to_host(999999) == 65534
    assert engine.translate_to_container(0) == 65534  # Host root has no container mapping!
    print(f"[PASS] Unmapped host root (UID 0) maps to safe overflow UID {engine.translate_to_container(0)}.")

    # Test 5: Privilege containment check
    # Container root attempts to modify /etc/shadow owned by Host UID 0
    assert not engine.can_access_host_resource(inside_uid=0, target_host_owner=0),         "Container root MUST NOT be able to modify host root resources!"
    # Container root CAN modify files owned by developer (Host UID 1000)
    assert engine.can_access_host_resource(inside_uid=0, target_host_owner=1000)
    print("[PASS] Rootless security invariant validated: Container root denied access to host root files.")

    print("\nALL DAY 63 USER NAMESPACE TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

"""
Shadow Memory & Memory Leak Detector Simulator
Pure Python standard library implementation modeling AddressSanitizer (ASan) shadow memory (Addr >> 3),
redzone poisoning, Heap Buffer Overflow detection, Use-After-Free guards, and leak tracking.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# Shadow Byte Poison Values (matching LLVM ASan)
SHADOW_VALID = 0x00
SHADOW_HEAP_LEFT_REDZONE = 0xFA
SHADOW_HEAP_RIGHT_REDZONE = 0xFB
SHADOW_FREED_MEMORY = 0xFD


@dataclass
class AllocationMetadata:
    user_address: int
    requested_size: int
    allocated_block_start: int
    total_block_size: int
    is_freed: bool = False


class AsanSimulator:
    """Simulates compile-time shadow memory mapping and redzone memory safety verification."""

    def __init__(self, redzone_size: int = 16):
        self.redzone_size = redzone_size
        self.heap_memory: bytearray = bytearray(1048576)  # 1 MB simulated heap
        self.shadow_memory: Dict[int, int] = {}           # Shadow address -> poison byte
        self.allocations: Dict[int, AllocationMetadata] = {}
        self._next_heap_offset = 0x1000  # Start at virtual address 0x1000

    def _mem_to_shadow(self, mem_addr: int) -> int:
        """Calculates shadow memory address via ASan formula: Addr >> 3."""
        return mem_addr >> 3

    def _set_shadow_range(self, start_addr: int, byte_len: int, poison_val: int):
        """Poisons or unpoisons the shadow memory covering a memory range."""
        start_shadow = self._mem_to_shadow(start_addr)
        end_shadow = self._mem_to_shadow(start_addr + byte_len - 1)
        for s_addr in range(start_shadow, end_shadow + 1):
            self.shadow_memory[s_addr] = poison_val

    def malloc(self, size: int) -> int:
        """
        Allocates memory flanked by poisoned redzones:
        [ Left Redzone (16B) ][ User Payload (N Bytes) ][ Right Redzone (16B) ]
        """
        # Round up user payload to 8-byte alignment
        aligned_payload_size = (size + 7) & ~7
        total_block_size = self.redzone_size + aligned_payload_size + self.redzone_size

        block_start = self._next_heap_offset
        user_addr = block_start + self.redzone_size
        self._next_heap_offset += total_block_size

        # 1. Poison Left Redzone
        self._set_shadow_range(block_start, self.redzone_size, SHADOW_HEAP_LEFT_REDZONE)

        # 2. Mark User Payload as VALID (0x00)
        self._set_shadow_range(user_addr, aligned_payload_size, SHADOW_VALID)

        # 3. Poison Right Redzone
        self._set_shadow_range(user_addr + aligned_payload_size, self.redzone_size, SHADOW_HEAP_RIGHT_REDZONE)

        # Record allocation metadata
        self.allocations[user_addr] = AllocationMetadata(
            user_address=user_addr,
            requested_size=size,
            allocated_block_start=block_start,
            total_block_size=total_block_size,
            is_freed=False
        )
        return user_addr

    def free(self, user_addr: int):
        """Frees an allocation and poisons the entire payload with 0xFD (freed memory)."""
        if user_addr not in self.allocations:
            raise ValueError(f"CRITICAL ERROR: Attempted to free unallocated pointer 0x{user_addr:x}")

        meta = self.allocations[user_addr]
        if meta.is_freed:
            raise ValueError(f"CRITICAL ERROR: Double-free detected on address 0x{user_addr:x}!")

        meta.is_freed = True
        # Poison user payload with SHADOW_FREED_MEMORY (0xFD)
        self._set_shadow_range(meta.allocated_block_start, meta.total_block_size, SHADOW_FREED_MEMORY)

    def access_memory(self, mem_addr: int, is_write: bool = False) -> int:
        """
        Instruments a memory read or write:
        Inspects shadow memory byte before permitting access.
        """
        shadow_addr = self._mem_to_shadow(mem_addr)
        poison = self.shadow_memory.get(shadow_addr, SHADOW_FREED_MEMORY)

        op = "WRITE" if is_write else "READ"

        if poison == SHADOW_VALID:
            return self.heap_memory[mem_addr]

        elif poison == SHADOW_HEAP_RIGHT_REDZONE:
            raise RuntimeError(f"ASAN ERROR: heap-buffer-overflow during {op} at address 0x{mem_addr:x} (Right Redzone)")

        elif poison == SHADOW_HEAP_LEFT_REDZONE:
            raise RuntimeError(f"ASAN ERROR: heap-buffer-underflow during {op} at address 0x{mem_addr:x} (Left Redzone)")

        elif poison == SHADOW_FREED_MEMORY:
            raise RuntimeError(f"ASAN ERROR: heap-use-after-free during {op} at address 0x{mem_addr:x} (Freed Memory)")

        else:
            raise RuntimeError(f"ASAN ERROR: invalid-memory-access (poison=0x{poison:02x}) at 0x{mem_addr:x}")

    def detect_memory_leaks(self) -> List[Tuple[int, int]]:
        """Scans allocation registry at exit to detect unfreed memory blocks."""
        leaks = []
        for addr, meta in self.allocations.items():
            if not meta.is_freed:
                leaks.append((addr, meta.requested_size))
        return leaks


def main():
    print("[+] Initializing AddressSanitizer (ASan) Shadow Memory Simulator...")
    asan = AsanSimulator(redzone_size=16)

    # Test 1: Valid Allocation and Access
    buf_addr = asan.malloc(32)
    print(f"[*] Allocated 32 bytes at user virtual address: 0x{buf_addr:x}")
    # Write to first and last valid byte
    asan.access_memory(buf_addr, is_write=True)
    asan.access_memory(buf_addr + 31, is_write=True)
    print("[+] Valid memory reads and writes verified successfully.")

    # Test 2: Heap Buffer Overflow (Out of bounds write past right redzone)
    overflow_caught = False
    try:
        # Access 1 byte beyond allocated 32-byte boundary
        asan.access_memory(buf_addr + 32, is_write=True)
    except RuntimeError as e:
        overflow_caught = True
        print(f"[+] Caught buffer overflow: {e}")
    assert overflow_caught, "Heap buffer overflow must trigger ASan exception"

    # Test 3: Use-After-Free Detection
    asan.free(buf_addr)
    uaf_caught = False
    try:
        # Read from deallocated memory
        asan.access_memory(buf_addr, is_write=False)
    except RuntimeError as e:
        uaf_caught = True
        print(f"[+] Caught use-after-free: {e}")
    assert uaf_caught, "Use-After-Free must trigger ASan exception"

    # Test 4: Double-Free Detection
    double_free_caught = False
    try:
        asan.free(buf_addr)
    except ValueError as e:
        double_free_caught = True
        print(f"[+] Caught double-free: {e}")
    assert double_free_caught, "Double-free must trigger exception"

    # Test 5: Memory Leak Detection
    leak1 = asan.malloc(1024)
    leak2 = asan.malloc(2048)
    # leak1 and leak2 are never freed
    leaks = asan.detect_memory_leaks()
    print(f"\n[*] Memory Leaks Detected at Program Exit: {len(leaks)} unfreed allocations")
    for addr, size in leaks:
        print(f"    - Leaked {size} bytes at 0x{addr:x}")

    assert len(leaks) == 2, "Must detect exactly 2 memory leaks"
    assert sum(size for _, size in leaks) == 3072, "Total leaked bytes must equal 3072"

    print("\n[*] All Shadow Memory & Memory Leak Detector test assertions passed successfully!")


if __name__ == "__main__":
    main()

# Day 78: Shadow Memory & Memory Leak Detector Simulator

Welcome to Day 78 of the Linux CLI & POSIX Mastery track! In today's lab, we build a pure Python memory safety engine that simulates the architecture of AddressSanitizer (ASan), implementing 8-to-1 shadow memory address translation, redzone poisoning, heap buffer overflow detection, use-after-free guards, and memory leak analysis.

---

## 1. What Are We Building & Why Does It Matter?

In C and C++ systems programming, manual memory management (`malloc` and `free`) is notorious for catastrophic memory corruption bugs:
1. **Spatial Violations (Buffer Overflows)**: Writing past the allocated boundary of an array or buffer, corrupting adjacent heap structures or function return pointers.
2. **Temporal Violations (Use-After-Free)**: Accessing a pointer after its memory has been released, reading stale data or allowing arbitrary code execution.
3. **Resource Exhaustion (Memory Leaks)**: Forgetting to free memory allocations, causing an application's RAM usage to steadily climb until the Linux OOM (Out-of-Memory) killer abruptly terminates the service.

**AddressSanitizer (ASan)** eliminates these bugs by surrounding every heap allocation with poisoned **redzones** and mapping application memory to an in-memory **Shadow Memory** table using the bitwise formula $\text{Shadow} = \text{Address} \gg 3$. If an application dereferences memory whose shadow byte indicates a redzone or freed block, ASan halts execution immediately.

In this lab, we build an end-to-end simulator that models this shadow memory architecture and detects memory violations.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python programming techniques used in today's implementation:

### 1. 8-to-1 Bitwise Right Shift (`>> 3`)
Because 1 byte of shadow memory tracks 8 bytes of application memory, dividing by 8 is implemented via bitwise right shift:
```python
def _mem_to_shadow(self, mem_addr: int) -> int:
    # Right-shifting by 3 bits divides the address by 8: 8 bytes -> 1 shadow byte
    return mem_addr >> 3
```

### 2. Alignment Bitmasking
In low-level allocators, payload sizes are rounded up to the nearest multiple of 8 using bitwise NOT (`~`) and bitwise AND (`&`):
```python
# Round size up to multiple of 8 (e.g. 10 -> 16, 32 -> 32)
aligned_size = (size + 7) & ~7
```

### 3. Allocation Metadata Tracking
To detect memory leaks upon application exit, we record all active allocations in a dictionary and verify that their `is_freed` flag is `True`:
```python
# Memory leak occurs if allocation remains un-freed at termination
leaks = [meta for meta in self.allocations.values() if not meta.is_freed]
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `shadow_memory_and_leak_detector.py` contains the following architecture:

1. **Poison Constants**: Matches standard ASan poison bytes: `0x00` (valid memory), `0xFA` (heap left redzone), `0xFB` (heap right redzone), and `0xFD` (freed memory).
2. **`AllocationMetadata`**: Dataclass recording user virtual addresses, requested payload size, block start, and lifecycle status (`is_freed`).
3. **`AsanSimulator`**:
   - `malloc(size)`: Surrounds the requested buffer with 16-byte left and right redzones, poisons the redzones in shadow memory (`0xFA` and `0xFB`), and marks the user payload as valid (`0x00`).
   - `free(user_addr)`: Marks the block as deallocated and repoisons the entire payload with `0xFD` (freed memory), preventing use-after-free and detecting double-free errors.
   - `access_memory(mem_addr, is_write)`: Translates `mem_addr` to its shadow memory location (`mem_addr >> 3`) and inspects the poison byte before permitting access. Raises runtime exceptions if a redzone or freed block is accessed.
   - `detect_memory_leaks()`: Scans the allocation registry to flag blocks that were never freed before termination.
4. **`main()`**: Executes positive tests for valid reads/writes, demonstrates rejection of heap buffer overflows, catches use-after-free and double-free attempts, and detects uncollected memory leaks.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-78/shadow_memory_and_leak_detector.py
```

Expected terminal output:
```text
[+] Initializing AddressSanitizer (ASan) Shadow Memory Simulator...
[*] Allocated 32 bytes at user virtual address: 0x1010
[+] Valid memory reads and writes verified successfully.
[+] Caught buffer overflow: ASAN ERROR: heap-buffer-overflow during WRITE at address 0x1030 (Right Redzone)
[+] Caught use-after-free: ASAN ERROR: heap-use-after-free during READ at address 0x1010 (Freed Memory)
[+] Caught double-free: CRITICAL ERROR: Double-free detected on address 0x1010!

[*] Memory Leaks Detected at Program Exit: 2 unfreed allocations
    - Leaked 1024 bytes at 0x1050
    - Leaked 2048 bytes at 0x1470

[*] All Shadow Memory & Memory Leak Detector test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`ValueError: Attempted to free unallocated pointer`**:
   - *Cause*: Calling `free()` with a pointer address that was never returned by `malloc()`.
   - *Fix*: Ensure pointers passed to `free()` match the exact address returned by `malloc()`.
2. **`AssertionError: Total leaked bytes must equal 3072`**:
   - *Cause*: Allocation sizes being overwritten or corrupted during tracking.
   - *Fix*: Record `requested_size` explicitly in `AllocationMetadata` during `malloc()`.
3. **`KeyError: shadow_addr not found`**:
   - *Cause*: Accessing memory outside the initialized shadow map.
   - *Fix*: Use `self.shadow_memory.get(shadow_addr, SHADOW_FREED_MEMORY)` to default unallocated memory to poisoned.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Stack Buffer Overflow Guard**: Extend `AsanSimulator` with a `stack_alloc()` method that models local function variables flanked by stack redzones (`0xF1` / `0xF3`).
2. **Challenge 2: Memory Quarantine Ring Buffer**: Implement a FIFO quarantine buffer that delays reallocating freed memory blocks for $N$ allocations, maximizing the probability of catching temporal use-after-free bugs.
3. **Challenge 3: Unaligned Access Detection**: Model sub-8-byte tail allocations where shadow bytes encode values from `1` to `7` to detect 1-byte off-by-one errors within the last 8-byte word.

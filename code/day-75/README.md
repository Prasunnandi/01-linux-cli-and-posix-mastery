# Day 75: eBPF Virtual Machine & In-Kernel Verifier Simulator

Welcome to Day 75 of the Linux CLI & POSIX Mastery track! In today's lab, we construct a pure Python implementation of the 11-register 64-bit Extended Berkeley Packet Filter (eBPF) virtual machine, build a static analysis In-Kernel Verifier that explores Control Flow Graphs (CFGs), and model eBPF hash map state sharing.

---

## 1. What Are We Building & Why Does It Matter?

Historically, adding custom monitoring, security policies, or high-speed packet routing to the Linux kernel required writing and loading third-party C kernel modules (`.ko`). However, a single bug in a kernel module can trigger a kernel panic, crashing the entire machine.

**Extended Berkeley Packet Filter (eBPF)** revolutionizes operating system programming by allowing developers to run sandboxed, event-driven bytecode directly inside the kernel without rebooting or writing kernel modules.

Before any eBPF bytecode is permitted to execute, it must pass through the **In-Kernel Verifier**:
1. **Safety Analysis**: The verifier constructs a Directed Acyclic Graph (DAG) of all possible execution paths to mathematically prove that the program will terminate without infinite loops.
2. **Memory Bounds**: It ensures that registers are initialized before use and that memory dereferences never exceed allocated buffer boundaries.
3. **State Sharing via Maps**: Programs store metrics and configurations in high-performance kernel data structures called **eBPF Maps** (`BPF_MAP_TYPE_HASH`, `BPF_MAP_TYPE_ARRAY`), which user space can read and write asynchronously.

In this lab, we build a simulator that enforces these verifier safety checks and executes safe eBPF bytecode in a simulated 64-bit register machine.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python programming techniques used in today's implementation:

### 1. Modeling Control Flow Graphs with Graph Search
The verifier explores all execution paths using Depth-First Search (DFS) with a Python stack (`list`) and visited states tracking (`set` of tuples):
```python
# State is defined by Program Counter (PC) and initialized registers set
state_key = (pc, tuple(sorted(init_regs)))
if state_key in visited_states:
    # A cycle has been detected without state mutation (infinite loop)
    return False, "Unbounded loop detected"
visited_states.add(state_key)
```

### 2. 64-Bit Unsigned Integer Masking
Python integers have arbitrary precision and never overflow automatically. To simulate hardware 64-bit CPU registers, we apply a bitwise mask `& 0xFFFFFFFFFFFFFFFF`:
```python
# Ensure result remains an unsigned 64-bit integer
self.regs[dst] = (self.regs[dst] + imm) & 0xFFFFFFFFFFFFFFFF
```

### 3. Frozenset for Immutable State Hashes
Standard Python `set` objects are mutable and cannot be stored inside other sets. We use `frozenset` to store immutable register initialization snapshots:
```python
stack.append((target_pc, frozenset(curr_init_regs)))
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `ebpf_vm_and_verifier_simulator.py` contains the following architecture:

1. **`BpfInstruction`**: Dataclass representing an 8-byte eBPF instruction with an opcode, destination register (`dst_reg`), source register (`src_reg`), branch offset (`offset`), and 32-bit immediate constant (`imm`).
2. **`EbpfVerifier`**:
   - `verify_program(instructions)`: Parses the instruction list, ensures a valid `BPF_EXIT` instruction exists, traverses all branch paths (`BPF_JA`, `BPF_JEQ_IMM`), tracks register initialization, rejects attempts to read uninitialized registers, and catches unbounded infinite loops.
3. **`EbpfVirtualMachine`**:
   - Maintains eleven 64-bit registers (`regs[0]` through `regs[10]`).
   - `create_hash_map(map_id)`: Initializes an in-kernel hash table.
   - `execute(instructions)`: Evaluates arithmetic operations (`ADD`, `MOV`), executes jumps, and simulates kernel helper calls (`bpf_map_update_elem`, `bpf_map_lookup_elem`).
4. **`main()`**: Executes three distinct scenarios:
   - Program 1: A valid packet-counting program that writes to an eBPF map and exits cleanly.
   - Program 2: An infinite loop (`ja -1`) that is caught and rejected by the verifier.
   - Program 3: A buggy program attempting to read uninitialized register `R4`, which is caught and rejected.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-75/ebpf_vm_and_verifier_simulator.py
```

Expected terminal output:
```text
[+] Initializing eBPF Virtual Machine & Verifier Engine...
[+] Program 1 Verifier: VERIFICATION SUCCESSFUL: Program is mathematically safe to execute
[+] Program 1 VM Execution: Success! Map State: {80: 100}
[+] Program 2 (Infinite Loop): Successfully rejected by verifier! (VERIFIER ERROR: Unbounded loop or recursion detected at PC=0)
[+] Program 3 (Uninitialized Register): Successfully rejected! (VERIFIER ERROR: Read of uninitialized register R4 at PC=0)

[*] All eBPF Virtual Machine & In-Kernel Verifier test assertions passed!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`TypeError: unhashable type: 'set'`**:
   - *Cause*: Attempting to store a mutable `set` inside `visited_states`.
   - *Fix*: Convert the set to an immutable `frozenset` before adding it to a state tuple.
2. **`KeyError: map_id not found`**:
   - *Cause*: An eBPF program attempting to read or write a map that has not been allocated via `create_hash_map()`.
   - *Fix*: Check whether `map_id in self.hash_maps` and return a simulated error code (-1) or null pointer.
3. **`AssertionError: Infinite loop must be rejected`**:
   - *Cause*: Failing to track visited program counter offsets in `EbpfVerifier`.
   - *Fix*: Ensure each visited `(pc, init_regs)` tuple is recorded in `visited_states`.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Division by Zero Guard**: Add a `BPF_DIV_IMM` instruction to the virtual machine and implement a verifier rule that rejects any division instruction with an immediate operand of zero.
2. **Challenge 2: Call Stack Frame Pointer Security**: Model the 512-byte eBPF stack space and verify that accesses relative to frame pointer `R10` remain strictly within `[-512, 0]`.
3. **Challenge 3: Ring Buffer Event Streaming**: Implement a simulated `BPF_MAP_TYPE_RINGBUF` that allows the eBPF VM to output binary log structs to user space.

# Day 69: Seccomp BPF Virtual Machine Simulator

## 1. What Are We Building & Why Does It Matter?
While namespaces isolate what a process can see and cgroups limit what it can consume, neither mechanism restricts how a process interacts directly with the Linux kernel through system calls. The Linux kernel exposes over 450 system calls, many containing legacy drivers, raw socket handlers, and obscure memory interfaces where kernel zero-days are frequently discovered.

**Seccomp-BPF (Secure Computing Mode with Berkeley Packet Filters)** solves this by attaching an in-kernel bytecode filter to a process. Every time a system call is invoked, the Linux kernel passes execution to the cBPF virtual machine, evaluating:
- Target architecture (`arch`).
- System call number (`nr`).
- Memory arguments (`args[0..5]`).

The filter returns an immediate security verdict: `ALLOW`, `KILL_PROCESS`, or `ERRNO` (blocking execution and returning an error like `EPERM`). In this lab, we build an exact classic BPF virtual machine interpreter in pure Python, validating seccomp filter execution.

## 2. Python Concepts for Beginners
Here are the foundational Python concepts demonstrated in this project:

- **Bitwise Instruction Decoding**:
  Extracting opcode classes and jump offsets using bitwise AND:
  ```python
  op_class = inst.code & 0x07
  sub_op = inst.code & 0xF0
  ```
- **Relative Jump PC Offsets**:
  In classic BPF, jump targets (`jt` and `jf`) are relative offsets from the instruction immediately following the jump:
  ```python
  if accumulator == inst.k:
      pc += 1 + inst.jt
  else:
      pc += 1 + inst.jf
  ```
- **Bitmask Packing for Errno Verdicts**:
  Encoding Linux error codes into the upper 16 bits of the return code:
  ```python
  verdict = int(SeccompRet.ERRNO) | errno_code
  ```
- **Accumulator-Based Register Machine**:
  Simulating CPU arithmetic using a single 32-bit register (`accumulator`) and a program counter (`pc`).

## 3. Step-by-Step Code Walkthrough
1. **`BpfOp` & `SeccompRet` Enums**: Encapsulate RFC/Linux BPF opcode constants (`LD`, `JMP`, `RET`) and seccomp return actions (`ALLOW`, `KILL_PROCESS`, `ERRNO`).
2. **`SeccompData` Dataclass**: Models the kernel struct containing syscall number `nr`, architecture token `arch`, and the 6 argument registers.
3. **`BpfInstruction` Dataclass**: Models `struct sock_filter` containing `code`, `jt`, `jf`, and `k`.
4. **`SeccompBpfVm` Class**:
   - `evaluate()`: Simulates the single-accumulator BPF register machine, fetching instructions, executing comparisons, and returning terminal verdicts.
5. **`build_safe_filter()`**: Constructs an industrial BPF program that verifies architecture, permits read/write/close, and blocks dangerous syscalls with `EPERM`.

## 4. How to Run & Expected Output
Execute the test script directly from your terminal:
```bash
python code/day-69/seccomp_bpf_virtual_machine.py
```

Expected terminal output:
```text
=================================================================
Testing Day 69: Seccomp BPF Virtual Machine Simulator
=================================================================
[PASS] Permitted syscall read() evaluated to SECCOMP_RET_ALLOW.
[PASS] Permitted syscall write() evaluated to SECCOMP_RET_ALLOW.
[PASS] Forbidden syscall execve() blocked with SECCOMP_RET_ERRNO (errno=1).
[PASS] Architecture mismatch caught: returned SECCOMP_RET_KILL_PROCESS.

ALL DAY 69 SECCOMP BPF VM TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **Off-by-One Jump Target Calculation**:
  *Cause*: Setting `pc += inst.jt` instead of `pc += 1 + inst.jt`.
  *Fix*: BPF jump offsets are defined relative to the *next* sequential instruction.
- **Multi-Architecture Bypass**:
  *Cause*: Checking syscall number `nr` before verifying `arch == AUDIT_ARCH_X86_64`.
  *Fix*: Always place the architecture validation check at instruction index 0.
- **Infinite Loop in Interpreter**:
  *Cause*: A jump target pointing backward (`inst.jt < 0`).
  *Fix*: Seccomp BPF enforces Directed Acyclic Graphs (DAGs) with strictly forward jumps.
- **Bitwise Masking Truncation**:
  *Cause*: Forgetting to mask 64-bit argument integers with `& 0xFFFFFFFF` when loading into 32-bit registers.
  *Fix*: Cast values with `& 0xFFFFFFFF` to simulate 32-bit CPU words.

## 6. Beginner Exercises & Challenges
1. **Argument Inspection Filter**: Extend the BPF filter to allow `openat()` only if the flags argument does NOT include `O_CREAT`.
2. **SECCOMP_RET_TRAP Handler**: Implement a simulated signal handler that catches `SIGSYS` when a filter returns `TRAP` and logs the offending syscall name.
3. **Disassembler Utility**: Write a helper function that translates a list of `BpfInstruction` objects into human-readable BPF assembly text.
4. **Filter Optimizer**: Implement an instruction reduction optimizer that merges redundant jump targets.

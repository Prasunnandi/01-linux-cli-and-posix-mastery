# Day 72: System Call Interception & strace Simulator

Welcome to Day 72 of the Linux CLI & POSIX Mastery track! In today's lab, we build a pure Python system call interceptor that models the Linux `ptrace(2)` subsystem, decodes x86-64 CPU hardware registers, computes context-switch overhead, and simulates `strace` output formatting and summary statistics.

---

## 1. What Are We Building & Why Does It Matter?

When a process misbehaves—hanging indefinitely, crashing on startup, or failing to write files—system engineers use `strace` to observe the boundary between the application and the Linux kernel.

Under the hood, `strace` uses the `ptrace` system call with the `PTRACE_SYSCALL` flag. For every single system call executed by the target application, the Linux kernel halts the process **twice**:
1. **Syscall-Enter-Stop**: Pauses before kernel execution so the tracer can inspect the syscall number (in register `orig_rax`) and function arguments (`rdi`, `rsi`, `rdx`, `r10`, `r8`, `r9`).
2. **Syscall-Exit-Stop**: Pauses after kernel execution so the tracer can inspect the return value or error code (in register `rax`).

Because each stop causes context switches between the tracee, the kernel, and the tracer, unconstrained tracing introduces a significant performance penalty (often $50\times$ to $100\times$ slowdown). In this lab, we build an end-to-end simulator that models this state machine and demonstrates how to filter calls and generate summary statistics.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python mechanisms implemented in today's lab:

### 1. State Modeling with `enum.Enum`
To represent the distinct execution phases of a traced process without ambiguous string literals, we use Python enumerations:
```python
import enum

class ProcessState(enum.Enum):
    RUNNING = "RUNNING"
    SYSCALL_ENTER_STOP = "SYSCALL_ENTER_STOP"
    KERNEL_EXECUTION = "KERNEL_EXECUTION"
    SYSCALL_EXIT_STOP = "SYSCALL_EXIT_STOP"
```

### 2. Optional Sets for Fast Membership Filtering
When filtering system calls (e.g. `-e trace=write,openat`), Python sets provide average $O(1)$ lookup time:
```python
# Check if filtering is active, and if active, whether the call is in the allowed set
is_filtered = (self.filter_syscalls is None) or (syscall_name in self.filter_syscalls)
```

### 3. Nested Dictionaries for Statistical Aggregation
To accumulate call counts, error tallies, and total elapsed execution time, we maintain a nested dictionary:
```python
if syscall_name not in self.stats:
    self.stats[syscall_name] = {"calls": 0, "errors": 0, "total_time_us": 0.0}

self.stats[syscall_name]["calls"] += 1
if simulated_return_val < 0:
    self.stats[syscall_name]["errors"] += 1
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `syscall_interceptor_and_strace_simulator.py` contains the following components:

1. **`ProcessState`**: Enumerates the states of a traced process across the ptrace lifecycle.
2. **`X86Registers`**: A dataclass modeling x86-64 hardware registers according to the System V AMD64 ABI, preserving the syscall number in `orig_rax` and arguments in `rdi`, `rsi`, `rdx`, `r10`, `r8`, and `r9`.
3. **`StraceSimulator`**:
   - `SYSCALL_MAP`: Maps integer syscall numbers (e.g. 0 for `read`, 1 for `write`, 257 for `openat`) to human-readable names.
   - `trigger_syscall(...)`: Simulates the complete sequence: transitions through `SYSCALL_ENTER_STOP` (logging arguments), executes kernel work, transitions through `SYSCALL_EXIT_STOP` (recording return code), increments the context switch counter by 4, and tracks ptrace latency.
   - `generate_summary()`: Formats an aggregated statistical summary table emulating the `strace -c` command.
4. **`main()`**: Executes positive tests tracing an application opening, reading, writing, and closing files, asserts that exactly 4 context switches occur per syscall, demonstrates filter-based tracing, and validates summary calculations.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-72/syscall_interceptor_and_strace_simulator.py
```

Expected terminal output:
```text
[+] Initializing System Call Interceptor & strace Simulator...

=== Intercepted System Call Trace ===
  [ENTER] openat(0x-64, 0x7ffe0010, 0x0)
  [EXIT ] openat returned 3
  [ENTER] read(0x3, 0x7ffe0050, 0x1000)
  [EXIT ] read returned 128
  [ENTER] write(0x1, 0x7ffe0050, 0x80)
  [EXIT ] write returned 128
  [ENTER] close(0x3, 0x0, 0x0)
  [EXIT ] close returned 0
  [ENTER] read(0x63, 0x7ffe0050, 0x400)
  [EXIT ] read returned -9

[*] Total context switches incurred: 20
[*] Total ptrace latency overhead : 30.0 us
[+] Filtered tracing (-e trace=write) validated successfully!

=== Aggregated strace -c Summary Table ===
Syscall            Calls   Errors  Total Time (us)
--------------------------------------------------
read                   2        1            12.20
openat                 1        0             6.10
write                  1        0             6.10
close                  1        0             6.10

[*] All System Call Interception & strace test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`KeyError: syscall_nr not found`**:
   - *Cause*: Simulating an unknown syscall number without a fallback mapping.
   - *Fix*: Use `self.SYSCALL_MAP.get(syscall_nr, f"sys_{syscall_nr}")` to ensure an informative fallback string is always returned.
2. **`AssertionError: Total context switches must equal 20`**:
   - *Cause*: Failing to account for both stops (2 context switches at entry, 2 context switches at exit).
   - *Fix*: Ensure each system call invocation increments `total_context_switches` by 4.
3. **`ValueError: invalid literal for int() with base 16`**:
   - *Cause*: Attempting to format negative register arguments using `0x{:x}` without two's complement handling.
   - *Fix*: Mask values or format with standard signed integers when displaying negative return codes.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: String Pointer Dereferencing**: Enhance `StraceSimulator` with a simulated memory map that dereferences memory addresses passed in `rsi` and prints the ASCII string (e.g. `openat(..., "/var/log/app.log", ...)`).
2. **Challenge 2: Fault Injection Mode (`-e fault=...`)**: Implement a fault injector that intercepts calls to `read` or `write` at `SYSCALL_ENTER_STOP`, overrides `rax` to `-EIO` (-5), and skips kernel execution to test application error handling.
3. **Challenge 3: Relative Timestamp Profiler (`-r` / `-T`)**: Add relative microsecond timestamps between consecutive system calls and display the duration spent inside each syscall.

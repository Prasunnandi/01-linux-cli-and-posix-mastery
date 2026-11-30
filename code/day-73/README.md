# Day 73: PLT/GOT Dynamic Symbol Tracer & ltrace Simulator

Welcome to Day 73 of the Linux CLI & POSIX Mastery track! In today's lab, we construct a pure Python simulator modeling ELF dynamic linking, the Procedure Linkage Table (PLT), the Global Offset Table (GOT), lazy symbol resolution, and `ltrace` software breakpoint (`INT 3`) interception.

---

## 1. What Are We Building & Why Does It Matter?

While `strace` monitors kernel system calls, most application logic spends the majority of its execution time inside user-space shared libraries (such as `libc.so`, `libssl.so`, or custom dynamic libraries). The `ltrace` utility intercepts calls between the application and these shared libraries.

To achieve Position Independent Execution (PIE) with Address Space Layout Randomization (ASLR), modern ELF binaries use two coordinated mechanisms:
1. **The Global Offset Table (GOT)**: A writable table storing the runtime virtual addresses of external functions.
2. **The Procedure Linkage Table (PLT)**: Executable stubs that jump indirectly through the GOT.

By default, Linux uses **lazy binding**: on the first invocation of a function like `malloc()`, the GOT entry points back to the dynamic linker (`_dl_runtime_resolve`), which locates the real function in memory and updates the GOT. Subsequent calls jump directly to the target function without linker overhead.

`ltrace` intercepts these calls by overwriting the entry point of the PLT stub with an `INT 3` (`0xCC`) software breakpoint. In this lab, we build a simulator that models lazy binding and breakpoint-based parameter logging.

---

## 2. Python Concepts for Beginners

Let's review the core Python concepts implemented in today's code:

### 1. Hexadecimal Formatting with Thresholds
In systems programming, small numbers (like file descriptors and byte lengths) are easier to read as decimal integers, whereas memory addresses should be formatted in hexadecimal. We handle this with inline conditional expressions:
```python
# Format as 0x hex if value is a memory address (>= 0x10000), otherwise decimal
formatted_args = ", ".join(f"0x{a:x}" if a >= 0x10000 else str(a) for a in args)
```

### 2. State Tracking with Dataclasses
We model the ELF tables using `@dataclass` objects to separate metadata from simulator logic:
```python
@dataclass
class GotEntry:
    symbol_name: str
    target_address: int
    is_resolved: bool = False
```

### 3. Binary Byte Literals
In Python, binary opcodes are expressed using byte literals (e.g. `b"\xcc"` for the x86 `INT 3` opcode):
```python
# Software breakpoint opcode (INT 3)
breakpoint_opcode = b"\xcc"
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `plt_got_dynamic_symbol_tracer.py` contains the following components:

1. **`GotEntry` & `PltStub`**: Dataclasses modeling the Global Offset Table entries and Procedure Linkage Table executable stubs.
2. **`ElfDynamicTracer`**:
   - `register_dynamic_symbol(symbol_name, lib_addr, plt_addr)`: Initializes the PLT stub and points the corresponding GOT entry to the PLT resolution stub (modeling unresolved lazy binding state).
   - `attach_ltrace_breakpoint(symbol_name)`: Injects an `INT 3` (`0xCC`) breakpoint at the target PLT stub address.
   - `invoke_library_call(symbol_name, args)`: Simulates the execution flow:
     * Checks if a software breakpoint is present at the stub address, logging function arguments on trap hit.
     * Evaluates the GOT entry: if unresolved, triggers `_dl_runtime_resolve` to patch the GOT with the real library address (incurring 12.0 us overhead); if already resolved, follows the fast-path direct jump (0.05 us overhead).
     * Records call counts and accumulated elapsed times.
   - `generate_summary_report()`: Generates an aggregated summary table formatted like `ltrace -c`.
3. **`main()`**: Registers symbols (`malloc`, `free`, `SSL_read`), verifies initial lazy binding state, executes multiple invocations, validates that GOT patching occurs after the first call, and asserts that all function parameters are intercepted accurately.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-73/plt_got_dynamic_symbol_tracer.py
```

Expected terminal output:
```text
[+] Initializing PLT/GOT Dynamic Symbol Tracer & ltrace Simulator...
[+] Initial GOT table verified: Lazy binding active.
[+] First call to malloc() resolved: GOT entry patched to 0x7fff0010.

=== Intercepted Library Calls (ltrace output) ===
  malloc(1024)
  malloc(2048)
  free(0x7ffe8000)
  SSL_read(3, 0x7ffe9000, 4096)

=== Aggregated ltrace -c Summary Table ===
Function                Calls  Total Time (us)
----------------------------------------------
malloc                      2            14.05
free                        1            13.00
SSL_read                    1            13.00

[*] All PLT/GOT Dynamic Symbol Tracer test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`RuntimeError: Unresolved external reference`**:
   - *Cause*: Calling a function symbol that was never registered in the PLT or dynamic symbol table.
   - *Fix*: Call `register_dynamic_symbol()` for all external functions before invoking them.
2. **`ValueError: Symbol not found in PLT`**:
   - *Cause*: Attempting to attach an ltrace breakpoint to a symbol that does not exist in the PLT table.
   - *Fix*: Ensure the symbol name matches the registered dynamic symbol.
3. **`AssertionError: Initial GOT table verified`**:
   - *Cause*: Setting `is_resolved = True` prematurely upon symbol registration.
   - *Fix*: In lazy binding, GOT entries must point to `plt_addr + 6` with `is_resolved = False` until the function is called for the first time.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Immediate Binding (Full RELRO)**: Add a configuration flag `bind_now = True` that immediately resolves all GOT entries during registration, modeling the `-Wl,-z,now` compiler flag.
2. **Challenge 2: LD_PRELOAD Interposition Engine**: Implement an interposition layer that allows user-defined Python hook functions to override specific symbols before jumping to the underlying shared library.
3. **Challenge 3: Return Value Capture**: Extend `ElfDynamicTracer` to record the simulated return value (e.g. newly allocated pointer address for `malloc`) alongside input arguments.

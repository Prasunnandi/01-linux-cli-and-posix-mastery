"""
PLT/GOT Dynamic Symbol Tracer & ltrace Simulator
Pure Python standard library implementation modeling ELF dynamic linking,
lazy binding (_dl_runtime_resolve), software breakpoint injection (INT 3), and argument decoding.
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple


@dataclass
class GotEntry:
    symbol_name: str
    target_address: int  # Current address in GOT (initially points to PLT resolve stub)
    is_resolved: bool = False


@dataclass
class PltStub:
    symbol_name: str
    stub_address: int
    got_offset: int
    original_opcode: bytes = b"\xff\x25"  # jmp *GOT[symbol]


class ElfDynamicTracer:
    """Simulates dynamic linking via PLT/GOT and ltrace breakpoint interception."""

    def __init__(self):
        # Simulated virtual address space
        self.got_table: Dict[str, GotEntry] = {}
        self.plt_table: Dict[str, PltStub] = {}
        self.shared_library_symbols: Dict[str, int] = {}
        self.active_breakpoints: Dict[int, bytes] = {}  # Address -> original opcode byte
        self.intercepted_calls: List[str] = []
        self.stats: Dict[str, Dict[str, float]] = {}

    def register_dynamic_symbol(self, symbol_name: str, library_runtime_addr: int, plt_addr: int):
        """Registers an external shared library symbol in PLT, GOT, and library address space."""
        self.shared_library_symbols[symbol_name] = library_runtime_addr
        # Initially, GOT entry points back to the PLT resolution stub (lazy binding)
        self.got_table[symbol_name] = GotEntry(
            symbol_name=symbol_name,
            target_address=plt_addr + 6,  # Offset where push $reloc_index resides
            is_resolved=False
        )
        self.plt_table[symbol_name] = PltStub(
            symbol_name=symbol_name,
            stub_address=plt_addr,
            got_offset=0
        )

    def attach_ltrace_breakpoint(self, symbol_name: str):
        """Injects an INT 3 (0xCC) software breakpoint at the entry of the PLT stub."""
        if symbol_name not in self.plt_table:
            raise ValueError(f"Symbol {symbol_name} not found in PLT")
        stub = self.plt_table[symbol_name]
        # Save original first byte of instruction and replace with 0xCC
        self.active_breakpoints[stub.stub_address] = b"\xcc"

    def invoke_library_call(self, symbol_name: str, args: List[int]) -> int:
        """
        Simulates an application calling a dynamic library function through its PLT stub.
        Handles breakpoint interception, lazy binding, and execution.
        """
        if symbol_name not in self.plt_table:
            raise RuntimeError(f"Unresolved external reference: {symbol_name}")

        stub = self.plt_table[symbol_name]
        got = self.got_table[symbol_name]

        # 1. Check for ltrace software breakpoint (0xCC)
        if stub.stub_address in self.active_breakpoints:
            # Trap hit: Decode function arguments from registers (rdi, rsi, rdx...)
            formatted_args = ", ".join(f"0x{a:x}" if a >= 0x10000 else str(a) for a in args)
            log_line = f"{symbol_name}({formatted_args})"
            self.intercepted_calls.append(log_line)

        # 2. Check Global Offset Table (GOT)
        if not got.is_resolved:
            # First invocation: Trigger lazy binding (_dl_runtime_resolve)
            real_addr = self.shared_library_symbols[symbol_name]
            got.target_address = real_addr
            got.is_resolved = True
            resolve_time_us = 12.0  # Dynamic linker symbol search overhead
        else:
            # Subsequent invocation: Fast-path direct jump
            resolve_time_us = 0.05

        # 3. Update execution statistics
        if symbol_name not in self.stats:
            self.stats[symbol_name] = {"calls": 0, "total_time_us": 0.0}
        self.stats[symbol_name]["calls"] += 1
        self.stats[symbol_name]["total_time_us"] += (resolve_time_us + 1.0)

        # Return simulated function result
        return args[0] if args else 0

    def generate_summary_report(self) -> str:
        """Generates ltrace -c aggregated summary report."""
        lines = [
            f"{'Function':<20} {'Calls':>8} {'Total Time (us)':>16}",
            "-" * 46
        ]
        for name, data in sorted(self.stats.items(), key=lambda x: x[1]["calls"], reverse=True):
            lines.append(f"{name:<20} {int(data['calls']):>8} {data['total_time_us']:>16.2f}")
        return "\n".join(lines)


def main():
    print("[+] Initializing PLT/GOT Dynamic Symbol Tracer & ltrace Simulator...")
    tracer = ElfDynamicTracer()

    # Register dynamic symbols from libc and libssl
    tracer.register_dynamic_symbol("malloc", library_runtime_addr=0x7fff0010, plt_addr=0x401020)
    tracer.register_dynamic_symbol("free", library_runtime_addr=0x7fff0090, plt_addr=0x401030)
    tracer.register_dynamic_symbol("SSL_read", library_runtime_addr=0x7fff1500, plt_addr=0x401040)

    # Attach ltrace breakpoints
    tracer.attach_ltrace_breakpoint("malloc")
    tracer.attach_ltrace_breakpoint("free")
    tracer.attach_ltrace_breakpoint("SSL_read")

    # Step 1: Verify initial GOT state (Unresolved, pointing to stub + 6)
    assert tracer.got_table["malloc"].is_resolved is False
    assert tracer.got_table["malloc"].target_address == 0x401020 + 6
    print("[+] Initial GOT table verified: Lazy binding active.")

    # Step 2: First invocation (triggers lazy binding)
    tracer.invoke_library_call("malloc", [1024])
    assert tracer.got_table["malloc"].is_resolved is True
    assert tracer.got_table["malloc"].target_address == 0x7fff0010
    print("[+] First call to malloc() resolved: GOT entry patched to 0x7fff0010.")

    # Step 3: Subsequent invocations (fast-path direct jumps)
    tracer.invoke_library_call("malloc", [2048])
    tracer.invoke_library_call("free", [0x7ffe8000])
    tracer.invoke_library_call("SSL_read", [3, 0x7ffe9000, 4096])

    print("\n=== Intercepted Library Calls (ltrace output) ===")
    for entry in tracer.intercepted_calls:
        print(f"  {entry}")

    assert len(tracer.intercepted_calls) == 4, "All 4 library calls should be intercepted"
    assert "malloc(1024)" in tracer.intercepted_calls[0]
    assert "free(0x7ffe8000)" in tracer.intercepted_calls[2]

    # Step 4: Summary Table
    summary = tracer.generate_summary_report()
    print("\n=== Aggregated ltrace -c Summary Table ===")
    print(summary)

    assert tracer.stats["malloc"]["calls"] == 2
    assert tracer.stats["free"]["calls"] == 1
    assert tracer.stats["SSL_read"]["calls"] == 1

    print("\n[*] All PLT/GOT Dynamic Symbol Tracer test assertions passed successfully!")


if __name__ == "__main__":
    main()

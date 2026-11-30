"""
System Call Interception & strace Simulator
Pure Python standard library implementation modeling ptrace syscall-enter/exit stops,
x86-64 register decoding (orig_rax, rdi, rsi, rdx, rax), and latency amplification tracking.
"""

import enum
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple


class ProcessState(enum.Enum):
    RUNNING = "RUNNING"
    SYSCALL_ENTER_STOP = "SYSCALL_ENTER_STOP"
    KERNEL_EXECUTION = "KERNEL_EXECUTION"
    SYSCALL_EXIT_STOP = "SYSCALL_EXIT_STOP"
    TERMINATED = "TERMINATED"


@dataclass
class SyscallInvocation:
    syscall_nr: int
    name: str
    args: Tuple[int, int, int, int, int, int]
    return_code: int = 0
    duration_us: float = 0.0


@dataclass
class X86Registers:
    orig_rax: int = 0  # Preserved syscall number
    rax: int = 0       # Syscall return code
    rdi: int = 0       # Argument 1
    rsi: int = 0       # Argument 2
    rdx: int = 0       # Argument 3
    r10: int = 0       # Argument 4
    r8: int = 0        # Argument 5
    r9: int = 0        # Argument 6
    rip: int = 0x401000


class StraceSimulator:
    """Simulates ptrace system call interception and strace output formatting."""

    SYSCALL_MAP: Dict[int, str] = {
        0: "read",
        1: "write",
        2: "open",
        3: "close",
        35: "nanosleep",
        202: "futex",
        257: "openat",
    }

    def __init__(self, filter_syscalls: Optional[Set[str]] = None):
        self.filter_syscalls = filter_syscalls
        self.state = ProcessState.RUNNING
        self.regs = X86Registers()
        self.log_entries: List[str] = []
        self.stats: Dict[str, Dict[str, float]] = {}
        self.total_context_switches: int = 0
        self.total_ptrace_overhead_us: float = 0.0

    def trigger_syscall(
        self,
        syscall_nr: int,
        arg1: int = 0,
        arg2: int = 0,
        arg3: int = 0,
        arg4: int = 0,
        arg5: int = 0,
        arg6: int = 0,
        native_duration_us: float = 0.1,
        simulated_return_val: int = 0
    ) -> int:
        """
        Executes a simulated system call traversing both ptrace stops:
        Syscall-Enter-Stop -> Kernel Work -> Syscall-Exit-Stop.
        """
        syscall_name = self.SYSCALL_MAP.get(syscall_nr, f"sys_{syscall_nr}")
        is_filtered = (self.filter_syscalls is None) or (syscall_name in self.filter_syscalls)

        # 1. Syscall Enter Stop (2 context switches)
        self.state = ProcessState.SYSCALL_ENTER_STOP
        self.regs.orig_rax = syscall_nr
        self.regs.rdi = arg1
        self.regs.rsi = arg2
        self.regs.rdx = arg3
        self.regs.r10 = arg4
        self.regs.r8 = arg5
        self.regs.r9 = arg6

        # Incur ptrace context switch overhead (approx 1.5us per context switch)
        self.total_context_switches += 2
        self.total_ptrace_overhead_us += 3.0

        if is_filtered:
            enter_msg = f"{syscall_name}(0x{arg1:x}, 0x{arg2:x}, 0x{arg3:x})"
            self.log_entries.append(f"[ENTER] {enter_msg}")

        # 2. Kernel Execution
        self.state = ProcessState.KERNEL_EXECUTION
        # Kernel sets return value in rax
        self.regs.rax = simulated_return_val

        # 3. Syscall Exit Stop (2 context switches)
        self.state = ProcessState.SYSCALL_EXIT_STOP
        self.total_context_switches += 2
        self.total_ptrace_overhead_us += 3.0

        if is_filtered:
            exit_msg = f"{syscall_name} returned {simulated_return_val}"
            self.log_entries.append(f"[EXIT ] {exit_msg}")

        # 4. Resume normal running state
        self.state = ProcessState.RUNNING

        # Update aggregated telemetry
        if syscall_name not in self.stats:
            self.stats[syscall_name] = {"calls": 0, "errors": 0, "total_time_us": 0.0}
        self.stats[syscall_name]["calls"] += 1
        self.stats[syscall_name]["total_time_us"] += (native_duration_us + 6.0)
        if simulated_return_val < 0:
            self.stats[syscall_name]["errors"] += 1

        return simulated_return_val

    def generate_summary(self) -> str:
        """Generates strace -c style statistical summary table."""
        lines = [
            f"{'Syscall':<15} {'Calls':>8} {'Errors':>8} {'Total Time (us)':>16}",
            "-" * 50
        ]
        for name, data in sorted(self.stats.items(), key=lambda x: x[1]["calls"], reverse=True):
            lines.append(f"{name:<15} {int(data['calls']):>8} {int(data['errors']):>8} {data['total_time_us']:>16.2f}")
        return "\n".join(lines)


def main():
    print("[+] Initializing System Call Interceptor & strace Simulator...")

    # Scenario 1: Unfiltered tracer capturing full lifecycle
    tracer = StraceSimulator()

    # Simulate: openat(AT_FDCWD, "/etc/passwd", O_RDONLY) -> fd 3
    tracer.trigger_syscall(257, arg1=-100, arg2=0x7ffe0010, arg3=0, simulated_return_val=3)

    # Simulate: read(3, buffer, 4096) -> 128 bytes read
    tracer.trigger_syscall(0, arg1=3, arg2=0x7ffe0050, arg3=4096, simulated_return_val=128)

    # Simulate: write(1, buffer, 128) -> 128 bytes written
    tracer.trigger_syscall(1, arg1=1, arg2=0x7ffe0050, arg3=128, simulated_return_val=128)

    # Simulate: close(3) -> 0
    tracer.trigger_syscall(3, arg1=3, simulated_return_val=0)

    # Simulate failing read on bad file descriptor: read(99, buffer, 1024) -> -9 (EBADF)
    tracer.trigger_syscall(0, arg1=99, arg2=0x7ffe0050, arg3=1024, simulated_return_val=-9)

    print("\n=== Intercepted System Call Trace ===")
    for entry in tracer.log_entries:
        print(f"  {entry}")

    # Verify context switches: 5 syscalls * 4 context switches = 20 context switches
    assert tracer.total_context_switches == 20, "Each syscall must trigger 4 context switches"
    assert tracer.total_ptrace_overhead_us == 30.0, "5 syscalls * 6.0us overhead = 30.0us"
    print(f"\n[*] Total context switches incurred: {tracer.total_context_switches}")
    print(f"[*] Total ptrace latency overhead : {tracer.total_ptrace_overhead_us:.1f} us")

    # Scenario 2: System call filtering (-e trace=write)
    filtered_tracer = StraceSimulator(filter_syscalls={"write"})
    filtered_tracer.trigger_syscall(0, arg1=0, simulated_return_val=10)   # read
    filtered_tracer.trigger_syscall(1, arg1=1, simulated_return_val=20)   # write
    filtered_tracer.trigger_syscall(3, arg1=0, simulated_return_val=0)    # close

    assert len(filtered_tracer.log_entries) == 2, "Filtered tracer should only log enter/exit for write"
    assert "write" in filtered_tracer.log_entries[0]
    print("[+] Filtered tracing (-e trace=write) validated successfully!")

    # Verify aggregated summary output
    summary = tracer.generate_summary()
    print("\n=== Aggregated strace -c Summary Table ===")
    print(summary)

    assert tracer.stats["read"]["calls"] == 2
    assert tracer.stats["read"]["errors"] == 1
    assert tracer.stats["write"]["calls"] == 1

    print("\n[*] All System Call Interception & strace test assertions passed successfully!")


if __name__ == "__main__":
    main()

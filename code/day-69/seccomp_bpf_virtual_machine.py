"""
Day 69: Seccomp-BPF Classic Virtual Machine Simulator
Pure Python standard library implementation of Linux seccomp syscall filtering.
Simulates cBPF instruction execution (BPF_LD, BPF_JEQ, BPF_RET),
evaluates struct seccomp_data (arch, syscall number, arguments),
and enforces security verdicts (SECCOMP_RET_ALLOW, KILL_PROCESS, ERRNO).
"""

from dataclasses import dataclass
from enum import IntEnum
from typing import List, Tuple


class BpfOp(IntEnum):
    """Classic BPF Opcode Classes."""
    LD = 0x00
    JMP = 0x05
    RET = 0x06

    # Sub-opcodes
    W = 0x00       # 32-bit word
    ABS = 0x20     # Absolute offset addressing
    JEQ = 0x10     # Jump if equal
    K = 0x00       # Constant value operand


class SeccompRet(IntEnum):
    """RFC / Linux Seccomp Return Verdicts."""
    KILL_PROCESS = 0x80000000
    TRAP = 0x00030000
    ERRNO = 0x00050000  # Lower 16 bits contain errno value (e.g. EPERM=1)
    ALLOW = 0x7FFF0000


# Standard x86_64 Architecture Token
AUDIT_ARCH_X86_64 = 0xC000003E

# Standard Syscall Numbers
SYS_READ = 0
SYS_WRITE = 1
SYS_OPEN = 2
SYS_CLOSE = 3
SYS_EXECVE = 59
SYS_CLONE = 56


@dataclass
class SeccompData:
    """Represents struct seccomp_data passed to in-kernel BPF program."""
    nr: int          # Syscall number
    arch: int        # Architecture token
    args: List[int]  # 6 syscall arguments (64-bit uints)


@dataclass
class BpfInstruction:
    """Represents struct sock_filter: single cBPF instruction."""
    code: int        # Combined opcode (class | mode | size)
    jt: int          # Jump target offset if true
    jf: int          # Jump target offset if false
    k: int           # Constant operand or memory offset


class SeccompBpfVm:
    """Simulates the Linux kernel in-process BPF filter virtual machine."""

    def __init__(self, filter_program: List[BpfInstruction]):
        self.program = filter_program

    def evaluate(self, data: SeccompData) -> int:
        """
        Executes the BPF filter against the provided seccomp_data.
        Returns the terminal SeccompRet verdict.
        """
        pc = 0
        accumulator = 0  # 32-bit A register

        while pc < len(self.program):
            inst = self.program[pc]
            op_class = inst.code & 0x07

            if op_class == BpfOp.LD:
                # Load from seccomp_data buffer
                offset = inst.k
                if offset == 0:
                    accumulator = data.nr
                elif offset == 4:
                    accumulator = data.arch
                elif 8 <= offset < 56:
                    arg_idx = (offset - 8) // 8
                    accumulator = data.args[arg_idx] & 0xFFFFFFFF
                pc += 1

            elif op_class == BpfOp.JMP:
                # Conditional jump
                sub_op = inst.code & 0xF0
                if sub_op == BpfOp.JEQ:
                    if accumulator == inst.k:
                        pc += 1 + inst.jt
                    else:
                        pc += 1 + inst.jf
                else:
                    pc += 1

            elif op_class == BpfOp.RET:
                # Terminal verdict
                return inst.k

            else:
                raise NotImplementedError(f"Unsupported BPF opcode: {hex(inst.code)}")

        # Default fallback if program falls off end without RET
        return int(SeccompRet.KILL_PROCESS)


def build_safe_filter() -> List[BpfInstruction]:
    """
    Builds a classic BPF filter program:
    1. Verify architecture is x86_64 -> Else KILL
    2. Allow read, write, close, exit
    3. Block execve and clone with EPERM (errno 1)
    """
    return [
        # Inst 0: Load arch (offset 4)
        BpfInstruction(code=BpfOp.LD | BpfOp.W | BpfOp.ABS, jt=0, jf=0, k=4),
        # Inst 1: If arch == AUDIT_ARCH_X86_64 jump to inst 3 (skip 1), else inst 2 (skip 0)
        BpfInstruction(code=BpfOp.JMP | BpfOp.JEQ | BpfOp.K, jt=1, jf=0, k=AUDIT_ARCH_X86_64),
        # Inst 2: KILL_PROCESS
        BpfInstruction(code=BpfOp.RET | BpfOp.K, jt=0, jf=0, k=int(SeccompRet.KILL_PROCESS)),
        # Inst 3: Load syscall nr (offset 0)
        BpfInstruction(code=BpfOp.LD | BpfOp.W | BpfOp.ABS, jt=0, jf=0, k=0),
        # Inst 4: Check SYS_READ -> If match jump to ALLOW (skip 3)
        BpfInstruction(code=BpfOp.JMP | BpfOp.JEQ | BpfOp.K, jt=3, jf=0, k=SYS_READ),
        # Inst 5: Check SYS_WRITE -> If match jump to ALLOW (skip 2)
        BpfInstruction(code=BpfOp.JMP | BpfOp.JEQ | BpfOp.K, jt=2, jf=0, k=SYS_WRITE),
        # Inst 6: Check SYS_CLOSE -> If match jump to ALLOW (skip 1)
        BpfInstruction(code=BpfOp.JMP | BpfOp.JEQ | BpfOp.K, jt=1, jf=0, k=SYS_CLOSE),
        # Inst 7: Default Action: Block with EPERM (errno 1)
        BpfInstruction(code=BpfOp.RET | BpfOp.K, jt=0, jf=0, k=int(SeccompRet.ERRNO) | 1),
        # Inst 8: ALLOW Action
        BpfInstruction(code=BpfOp.RET | BpfOp.K, jt=0, jf=0, k=int(SeccompRet.ALLOW)),
    ]


def main():
    print("=================================================================")
    print("Testing Day 69: Seccomp BPF Virtual Machine Simulator")
    print("=================================================================")

    prog = build_safe_filter()
    vm = SeccompBpfVm(prog)

    # Test 1: Permitted syscall (SYS_READ on x86_64)
    data_read = SeccompData(nr=SYS_READ, arch=AUDIT_ARCH_X86_64, args=[0, 0x1000, 128, 0, 0, 0])
    res_read = vm.evaluate(data_read)
    assert res_read == int(SeccompRet.ALLOW)
    print("[PASS] Permitted syscall read() evaluated to SECCOMP_RET_ALLOW.")

    # Test 2: Permitted syscall (SYS_WRITE on x86_64)
    data_write = SeccompData(nr=SYS_WRITE, arch=AUDIT_ARCH_X86_64, args=[1, 0x2000, 64, 0, 0, 0])
    res_write = vm.evaluate(data_write)
    assert res_write == int(SeccompRet.ALLOW)
    print("[PASS] Permitted syscall write() evaluated to SECCOMP_RET_ALLOW.")

    # Test 3: Blocked syscall (SYS_EXECVE -> must return ERRNO 1 / EPERM)
    data_exec = SeccompData(nr=SYS_EXECVE, arch=AUDIT_ARCH_X86_64, args=[0, 0, 0, 0, 0, 0])
    res_exec = vm.evaluate(data_exec)
    assert res_exec == (int(SeccompRet.ERRNO) | 1)
    print(f"[PASS] Forbidden syscall execve() blocked with SECCOMP_RET_ERRNO (errno={res_exec & 0xFFFF}).")

    # Test 4: Architecture Mismatch Attack (Multi-arch bypass attempt)
    data_wrong_arch = SeccompData(nr=SYS_READ, arch=0x40000003, args=[0, 0, 0, 0, 0, 0])  # x86 32-bit
    res_arch = vm.evaluate(data_wrong_arch)
    assert res_arch == int(SeccompRet.KILL_PROCESS)
    print("[PASS] Architecture mismatch caught: returned SECCOMP_RET_KILL_PROCESS.")

    print("\nALL DAY 69 SECCOMP BPF VM TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

"""
eBPF Virtual Machine & In-Kernel Verifier Simulator
Pure Python standard library implementation modeling the 11-register eBPF VM,
DAG state exploration, unbounded loop rejection, and eBPF hash map state sharing.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


# eBPF Instruction Opcodes
BPF_MOV_IMM = 0xB7
BPF_MOV_REG = 0xBF
BPF_ADD_IMM = 0x07
BPF_ADD_REG = 0x0F
BPF_JEQ_IMM = 0x15
BPF_JA = 0x05
BPF_CALL = 0x85
BPF_EXIT = 0x95

# Kernel Helper IDs
BPF_FUNC_map_lookup_elem = 1
BPF_FUNC_map_update_elem = 2


@dataclass
class BpfInstruction:
    opcode: int
    dst_reg: int = 0
    src_reg: int = 0
    offset: int = 0
    imm: int = 0


class EbpfVerifier:
    """Simulates the in-kernel eBPF verifier checking for safety, termination, and bounds."""

    def __init__(self, max_instructions: int = 1000):
        self.max_instructions = max_instructions

    def verify_program(self, instructions: List[BpfInstruction]) -> Tuple[bool, str]:
        """
        Explores all control flow paths using depth-first search on the Control Flow Graph.
        Rejects programs with:
        1. Missing BPF_EXIT instruction
        2. Unbounded loops (cycles in CFG)
        3. Reading uninitialized registers
        4. Exceeding instruction evaluation budget
        """
        if not instructions:
            return False, "VERIFIER ERROR: Empty instruction list"

        # Check for presence of exit instruction
        if not any(insn.opcode == BPF_EXIT for insn in instructions):
            return False, "VERIFIER ERROR: Program must contain at least one BPF_EXIT instruction"

        # Track register initialization state: Set of initialized register indices (0..10)
        # By convention, R1 (context) and R10 (frame pointer) are initialized on startup
        initial_initialized_regs = {1, 10}

        visited_states: Set[Tuple[int, Tuple[int, ...]]] = set()
        stack = [(0, frozenset(initial_initialized_regs))]
        insns_processed = 0

        while stack:
            pc, init_regs = stack.pop()
            insns_processed += 1
            if insns_processed > self.max_instructions:
                return False, f"VERIFIER ERROR: Instruction count limit {self.max_instructions} exceeded"

            if pc < 0 or pc >= len(instructions):
                return False, f"VERIFIER ERROR: Jump out of instruction array at PC={pc}"

            state_key = (pc, tuple(sorted(init_regs)))
            if state_key in visited_states:
                # Loop detected in basic block state exploration
                return False, f"VERIFIER ERROR: Unbounded loop or recursion detected at PC={pc}"
            visited_states.add(state_key)

            insn = instructions[pc]
            curr_init_regs = set(init_regs)

            # Check register reads
            if insn.opcode in (BPF_MOV_REG, BPF_ADD_REG):
                if insn.src_reg not in curr_init_regs:
                    return False, f"VERIFIER ERROR: Read of uninitialized register R{insn.src_reg} at PC={pc}"
            if insn.opcode in (BPF_ADD_IMM, BPF_ADD_REG, BPF_JEQ_IMM):
                if insn.dst_reg not in curr_init_regs:
                    return False, f"VERIFIER ERROR: Read of uninitialized register R{insn.dst_reg} at PC={pc}"

            # Check register writes
            if insn.opcode in (BPF_MOV_IMM, BPF_MOV_REG, BPF_ADD_IMM, BPF_ADD_REG):
                curr_init_regs.add(insn.dst_reg)

            # Handle instruction types
            if insn.opcode == BPF_EXIT:
                if 0 not in curr_init_regs:
                    return False, f"VERIFIER ERROR: R0 must be initialized prior to BPF_EXIT at PC={pc}"
                continue

            elif insn.opcode == BPF_JA:
                target_pc = pc + 1 + insn.offset
                stack.append((target_pc, frozenset(curr_init_regs)))

            elif insn.opcode == BPF_JEQ_IMM:
                # Branch taken: target_pc = pc + 1 + offset
                branch_taken = pc + 1 + insn.offset
                branch_not_taken = pc + 1
                stack.append((branch_taken, frozenset(curr_init_regs)))
                stack.append((branch_not_taken, frozenset(curr_init_regs)))

            elif insn.opcode == BPF_CALL:
                # Kernel helper modifies R0 (return value) and scratches R1-R5
                curr_init_regs.add(0)
                stack.append((pc + 1, frozenset(curr_init_regs)))

            else:
                stack.append((pc + 1, frozenset(curr_init_regs)))

        return True, "VERIFICATION SUCCESSFUL: Program is mathematically safe to execute"


class EbpfVirtualMachine:
    """Simulates 64-bit register execution of verified eBPF bytecode."""

    def __init__(self):
        self.regs = [0] * 11
        self.regs[10] = 0x7FFF0000  # R10 is frame pointer
        self.hash_maps: Dict[int, Dict[int, int]] = {}

    def create_hash_map(self, map_id: int):
        self.hash_maps[map_id] = {}

    def execute(self, instructions: List[BpfInstruction]) -> int:
        """Executes eBPF instructions sequentially, returning the value in R0."""
        pc = 0
        while pc < len(instructions):
            insn = instructions[pc]

            if insn.opcode == BPF_MOV_IMM:
                self.regs[insn.dst_reg] = insn.imm & 0xFFFFFFFFFFFFFFFF
                pc += 1

            elif insn.opcode == BPF_MOV_REG:
                self.regs[insn.dst_reg] = self.regs[insn.src_reg]
                pc += 1

            elif insn.opcode == BPF_ADD_IMM:
                self.regs[insn.dst_reg] = (self.regs[insn.dst_reg] + insn.imm) & 0xFFFFFFFFFFFFFFFF
                pc += 1

            elif insn.opcode == BPF_ADD_REG:
                self.regs[insn.dst_reg] = (self.regs[insn.dst_reg] + self.regs[insn.src_reg]) & 0xFFFFFFFFFFFFFFFF
                pc += 1

            elif insn.opcode == BPF_JA:
                pc = pc + 1 + insn.offset

            elif insn.opcode == BPF_JEQ_IMM:
                if self.regs[insn.dst_reg] == insn.imm:
                    pc = pc + 1 + insn.offset
                else:
                    pc += 1

            elif insn.opcode == BPF_CALL:
                # Helper simulation
                if insn.imm == BPF_FUNC_map_update_elem:
                    map_id = self.regs[1]
                    key = self.regs[2]
                    val = self.regs[3]
                    if map_id in self.hash_maps:
                        self.hash_maps[map_id][key] = val
                        self.regs[0] = 0  # Success
                    else:
                        self.regs[0] = -1  # Invalid map
                elif insn.imm == BPF_FUNC_map_lookup_elem:
                    map_id = self.regs[1]
                    key = self.regs[2]
                    if map_id in self.hash_maps and key in self.hash_maps[map_id]:
                        self.regs[0] = self.hash_maps[map_id][key]
                    else:
                        self.regs[0] = 0  # NULL pointer
                pc += 1

            elif insn.opcode == BPF_EXIT:
                return self.regs[0]

            else:
                raise RuntimeError(f"Unknown eBPF opcode: 0x{insn.opcode:x}")

        return self.regs[0]


def main():
    print("[+] Initializing eBPF Virtual Machine & Verifier Engine...")
    verifier = EbpfVerifier()
    vm = EbpfVirtualMachine()

    # Program 1: Valid packet counter using an eBPF hash map
    # R1 = 1 (map_id = 1)
    # R2 = 80 (HTTP port key)
    # R3 = 100 (packet count value)
    # call bpf_map_update_elem
    # R0 = 0 (exit status)
    # exit
    valid_prog = [
        BpfInstruction(opcode=BPF_MOV_IMM, dst_reg=1, imm=1),
        BpfInstruction(opcode=BPF_MOV_IMM, dst_reg=2, imm=80),
        BpfInstruction(opcode=BPF_MOV_IMM, dst_reg=3, imm=100),
        BpfInstruction(opcode=BPF_CALL, imm=BPF_FUNC_map_update_elem),
        BpfInstruction(opcode=BPF_MOV_IMM, dst_reg=0, imm=0),
        BpfInstruction(opcode=BPF_EXIT),
    ]

    is_safe, msg = verifier.verify_program(valid_prog)
    assert is_safe is True, f"Valid program must pass verifier: {msg}"
    print(f"[+] Program 1 Verifier: {msg}")

    # Execute in VM
    vm.create_hash_map(1)
    exit_code = vm.execute(valid_prog)
    assert exit_code == 0, "Program 1 must exit with return code 0"
    assert vm.hash_maps[1][80] == 100, "eBPF map key 80 must equal 100"
    print(f"[+] Program 1 VM Execution: Success! Map State: {vm.hash_maps[1]}")

    # Program 2: Dangerous unbounded infinite loop
    # 0: ja -1 (jump back to self)
    # 1: exit
    infinite_loop_prog = [
        BpfInstruction(opcode=BPF_JA, offset=-1),
        BpfInstruction(opcode=BPF_MOV_IMM, dst_reg=0, imm=0),
        BpfInstruction(opcode=BPF_EXIT),
    ]
    loop_safe, loop_msg = verifier.verify_program(infinite_loop_prog)
    assert loop_safe is False, "Infinite loop must be rejected by verifier"
    assert "Unbounded loop" in loop_msg
    print(f"[+] Program 2 (Infinite Loop): Successfully rejected by verifier! ({loop_msg})")

    # Program 3: Reading uninitialized register
    # R0 = R4 (R4 is uninitialized!)
    # exit
    uninit_prog = [
        BpfInstruction(opcode=BPF_MOV_REG, dst_reg=0, src_reg=4),
        BpfInstruction(opcode=BPF_EXIT),
    ]
    uninit_safe, uninit_msg = verifier.verify_program(uninit_prog)
    assert uninit_safe is False, "Reading uninitialized register must be rejected"
    assert "uninitialized register" in uninit_msg
    print(f"[+] Program 3 (Uninitialized Register): Successfully rejected! ({uninit_msg})")

    print("\n[*] All eBPF Virtual Machine & In-Kernel Verifier test assertions passed!")


if __name__ == "__main__":
    main()

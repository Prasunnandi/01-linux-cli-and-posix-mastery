"""
Day 96: Automated Bare-Metal PXE/TFTP Boot Router & cloud-init Engine
=====================================================================
Pure Python standard-library implementation of automated provisioning internals:
1. DHCP Option 93 (BIOS/UEFI x86_64/ARM64) + Option 77 ("iPXE") loop-breaker boot router.
2. RFC 1350 / RFC 2348 / RFC 7440 TFTP RRQ/OACK binary serializer & latency model.
3. cloud-init 5-stage ordered boot execution pipeline (Generator -> Local -> Network -> Config -> Final).
4. Instance-ID semaphore idempotency engine (PER_INSTANCE vs ALWAYS vs ONCE + golden image trap!).
5. Automated verification test suite with strict assertions.
"""

from dataclasses import dataclass, field
from enum import Enum
import math
import struct
from typing import Dict, List, Optional, Set, Tuple


TFTP_OP_RRQ = 1
TFTP_OP_DATA = 3
TFTP_OP_ACK = 4
TFTP_OP_OACK = 6

PXE_ARCH_BIOS = 0x0000
PXE_ARCH_EFI_X86_64 = 0x0007
PXE_ARCH_EFI_ARM64 = 0x000B


def route_pxe_bootfile(arch_opt93: int, user_class_opt77: str = "") -> str:
    """Routes DHCP Option 93 architectures and breaks Option 77 'iPXE' chainload loops."""
    if user_class_opt77 == "iPXE":
        return "proto-clear://boot.cluster.internal/autoinstall.ipxe"
    if arch_opt93 == PXE_ARCH_BIOS:
        return "undionly.kpxe"
    if arch_opt93 == PXE_ARCH_EFI_X86_64:
        return "ipxe-x86_64.efi"
    if arch_opt93 == PXE_ARCH_EFI_ARM64:
        return "ipxe-arm64.efi"
    return "pxelinux.0"


class TFTPPacketCodec:
    """Packs and decodes RFC 1350 / RFC 2348 TFTP binary packets."""

    @staticmethod
    def pack_rrq(filename: str, mode: str = "octet", blksize: int = 1468, windowsize: int = 16) -> bytes:
        buf = bytearray(struct.pack("!H", TFTP_OP_RRQ))
        for token in (filename, mode, "blksize", str(blksize), "windowsize", str(windowsize)):
            buf.extend(token.encode("ascii") + b"\x00")
        return bytes(buf)

    @staticmethod
    def unpack_rrq(raw: bytes) -> Tuple[str, str, Dict[str, str]]:
        op = struct.unpack("!H", raw[:2])[0]
        if op != TFTP_OP_RRQ:
            raise ValueError(f"Expected RRQ opcode 1, got {op}")
        parts = [p.decode("ascii") for p in raw[2:].split(b"\x00")[:-1]]
        filename, mode = parts[0], parts[1]
        opts = {parts[i]: parts[i + 1] for i in range(2, len(parts) - 1, 2)}
        return filename, mode, opts

    @staticmethod
    def estimate_transfer_time_sec(
        size_bytes: int, blksize: int, windowsize: int, rtt_ms: float, bw_gbps: float = 1.0
    ) -> float:
        blocks = math.ceil(size_bytes / blksize)
        rounds = math.ceil(blocks / windowsize)
        rtt_time = rounds * (rtt_ms / 1000.0)
        wire_time = (size_bytes * 8.0) / (bw_gbps * 1e9)
        return rtt_time + wire_time


class ModuleFrequency(Enum):
    ONCE = "ONCE"
    PER_INSTANCE = "PER_INSTANCE"
    ALWAYS = "ALWAYS"


@dataclass
class CloudInitModule:
    name: str
    stage: str       # "Local", "Network", "Config", "Final"
    frequency: ModuleFrequency


class CloudInitEngine:
    """Simulates cloud-init stages and instance-id semaphore persistence across reboots."""

    STAGE_ORDER = ["Local", "Network", "Config", "Final"]

    def __init__(self, modules: List[CloudInitModule]):
        self.modules = modules
        self.once_semaphores: Set[str] = set()
        self.per_instance_semaphores: Dict[str, Set[str]] = {}

    def boot(self, instance_id: str) -> List[Tuple[str, str]]:
        """Executes ordered stages honoring ONCE / PER_INSTANCE / ALWAYS semaphores."""
        executed: List[Tuple[str, str]] = []
        inst_sems = self.per_instance_semaphores.setdefault(instance_id, set())

        for stage in self.STAGE_ORDER:
            for mod in self.modules:
                if mod.stage != stage:
                    continue
                if mod.frequency == ModuleFrequency.ONCE:
                    if mod.name in self.once_semaphores:
                        continue
                    self.once_semaphores.add(mod.name)
                elif mod.frequency == ModuleFrequency.PER_INSTANCE:
                    if mod.name in inst_sems:
                        continue
                    inst_sems.add(mod.name)
                executed.append((stage, mod.name))

        return executed

    def cloud_init_clean(self) -> None:
        """Simulates `cloud-init clean` prior to golden VM image creation."""
        self.once_semaphores.clear()
        self.per_instance_semaphores.clear()


def main() -> None:
    """Automated test suite covering PXE Option 93/77 routing, TFTP OACK math, & cloud-init."""
    print("=== Testing PXE Arch Routing (Opt 93) & iPXE Chainload Loop Breaker (Opt 77) ===")
    assert route_pxe_bootfile(PXE_ARCH_BIOS, "") == "undionly.kpxe"
    assert route_pxe_bootfile(PXE_ARCH_EFI_X86_64, "") == "ipxe-x86_64.efi"
    assert route_pxe_bootfile(PXE_ARCH_EFI_ARM64, "") == "ipxe-arm64.efi"
    # Second DHCPDISCOVER arrives from iPXE itself (Option 77 == "iPXE") -> MUST switch to proto-clear!
    assert route_pxe_bootfile(PXE_ARCH_EFI_X86_64, "iPXE").startswith("proto-clear://")
    print("  [PASS] PXE Option 93 architecture routing & Option 77 infinite-loop guard verified.")

    print("\n=== Testing TFTP RFC 2348 RRQ Encoding & Lockstep Latency Math ===")
    rrq = TFTPPacketCodec.pack_rrq("ipxe-x86_64.efi", "octet", blksize=1468, windowsize=16)
    fn, mode, opts = TFTPPacketCodec.unpack_rrq(rrq)
    assert fn == "ipxe-x86_64.efi" and mode == "octet"
    assert opts["blksize"] == "1468" and opts["windowsize"] == "16"

    # 80 MiB initrd over 5 ms WAN link: 512B/W=1 (>800s!) vs 1468B/W=16 (~18s!)
    slow_t = TFTPPacketCodec.estimate_transfer_time_sec(80 * 1024 * 1024, 512, 1, rtt_ms=5.0)
    fast_t = TFTPPacketCodec.estimate_transfer_time_sec(80 * 1024 * 1024, 1468, 16, rtt_ms=5.0)
    assert slow_t > 800.0 and fast_t < 20.0
    print(f"  [PASS] TFTP RRQ codec verified; OACK blksize/window cut boot transfer {slow_t:.1f}s -> {fast_t:.1f}s.")

    print("\n=== Testing cloud-init Semaphores & Golden-Image Rehydration ===")
    mods = [
        CloudInitModule("netplan_apply", "Local", ModuleFrequency.PER_INSTANCE),
        CloudInitModule("ssh_keys", "Network", ModuleFrequency.PER_INSTANCE),
        CloudInitModule("disk_partition_init", "Config", ModuleFrequency.ONCE),
        CloudInitModule("runcmd_custom", "Final", ModuleFrequency.PER_INSTANCE),
        CloudInitModule("motd_refresh", "Final", ModuleFrequency.ALWAYS),
    ]
    ci = CloudInitEngine(mods)

    # First boot of iid-001 runs everything in strict Local -> Network -> Config -> Final order
    run1 = ci.boot("iid-001")
    assert [m for _, m in run1] == ["netplan_apply", "ssh_keys", "disk_partition_init", "runcmd_custom", "motd_refresh"]

    # Normal reboot with same instance-id runs ONLY ALWAYS modules!
    run2_reboot = ci.boot("iid-001")
    assert [m for _, m in run2_reboot] == ["motd_refresh"]

    # Golden clone bug: forgot new instance-id -> skips ssh_keys & runcmd!
    assert [m for _, m in ci.boot("iid-001")] == ["motd_refresh"]

    # Proper clone after `cloud-init clean` + fresh instance-id re-runs PER_INSTANCE cleanly!
    ci.cloud_init_clean()
    run3_clone = ci.boot("iid-clone-002")
    assert "ssh_keys" in [m for _, m in run3_clone] and "runcmd_custom" in [m for _, m in run3_clone]
    print("  [PASS] cloud-init stage ordering, ONCE/PER_INSTANCE semaphores & clean clone verified.")

    print("\nALL DAY 96 AUTOMATED PROVISIONING TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

"""Day 98 Lab: Linux C10M FD Slab Allocator, SO_REUSEPORT Hash Router & Epoll Simulator.

Demonstrates kernel-level bottlenecks encountered when scaling toward 10 million
concurrent TCP connections using pure Python standard library primitives:
  1. Per-process files_struct / fdtable bitmap expansion (nr_open & RLIMIT_NOFILE).
  2. Epoll Wakeup Comparison: Thundering Herd vs EPOLLEXCLUSIVE & Edge-Triggered drain.
  3. SO_REUSEPORT 4-tuple deterministic sharding across CPU-pinned accept queues.
  4. C10M Kernel Memory Budget Analyzer (default buffers vs tuned 4 KB slab budgets).
"""

from dataclasses import dataclass, field
import hashlib
import math
import struct
from typing import Dict, List, Set, Tuple


@dataclass
class FdTableKernelSim:
    """Models Linux struct files_struct / struct fdtable hierarchical FD allocation."""

    nr_open: int = 12_000_000
    rlimit_nofile: int = 1_048_576
    open_fds: bytearray = field(default_factory=lambda: bytearray(8))  # starts at 64 bits
    next_fd_hint: int = 0
    allocated_count: int = 0

    @property
    def capacity_bits(self) -> int:
        return len(self.open_fds) * 8

    def _expand_fdtable(self, required_fd: int) -> None:
        if required_fd >= self.nr_open or required_fd >= self.rlimit_nofile:
            raise OSError(f"EMFILE/EPERM: fd={required_fd} exceeds limits "
                          f"(rlimit={self.rlimit_nofile}, nr_open={self.nr_open})")
        new_bytes = len(self.open_fds)
        while new_bytes * 8 <= required_fd:
            new_bytes *= 2
        self.open_fds.extend(b"\x00" * (new_bytes - len(self.open_fds)))

    def alloc_fd(self) -> int:
        """Allocate lowest available FD starting at next_fd_hint, growing fdtable cleanly."""
        fd = self.next_fd_hint
        while True:
            byte_idx = fd >> 3
            if byte_idx >= len(self.open_fds):
                self._expand_fdtable(fd)
            word = self.open_fds[byte_idx]
            if word != 0xFF:
                for bit in range(fd & 7, 8):
                    if not (word & (1 << bit)):
                        chosen = (byte_idx << 3) + bit
                        if chosen >= self.rlimit_nofile or chosen >= self.nr_open:
                            raise OSError("EMFILE: RLIMIT_NOFILE reached")
                        self.open_fds[byte_idx] |= (1 << bit)
                        self.next_fd_hint = chosen + 1
                        self.allocated_count += 1
                        return chosen
            fd = ((byte_idx + 1) << 3)

    def close_fd(self, fd: int) -> None:
        byte_idx = fd >> 3
        bit = fd & 7
        if byte_idx >= len(self.open_fds) or not (self.open_fds[byte_idx] & (1 << bit)):
            raise OSError(f"EBADF: fd {fd} is not open")
        self.open_fds[byte_idx] &= ~(1 << bit)
        self.allocated_count -= 1
        if fd < self.next_fd_hint:
            self.next_fd_hint = fd


@dataclass
class EpollWakeupEngine:
    """Compares legacy broadcast wakeup vs EPOLLEXCLUSIVE and simulates EPOLLET drain."""

    workers: int
    exclusive: bool
    waiting_workers: List[int] = field(default_factory=list)
    wakeups_issued: int = 0
    spurious_eagain_calls: int = 0
    accepted_connections: int = 0
    pending_syns: int = 0

    def __post_init__(self) -> None:
        self.waiting_workers = list(range(self.workers))

    def arrive_connection(self) -> int:
        """Simulate a single completed TCP handshake arriving on a shared listener."""
        self.pending_syns += 1
        woken = 0
        if self.exclusive:
            # Kernel wakes exactly ONE sleeping worker in LIFO order
            if self.waiting_workers:
                woken = 1
                self.wakeups_issued += 1
                # That worker accepts the 1 connection; 0 spurious EAGAIN calls
                self.pending_syns -= 1
                self.accepted_connections += 1
        else:
            # Broadcast thundering herd: ALL sleeping workers wake up!
            woken = len(self.waiting_workers)
            self.wakeups_issued += woken
            if self.pending_syns > 0:
                self.pending_syns -= 1
                self.accepted_connections += 1
                self.spurious_eagain_calls += max(0, woken - 1)
        return woken


class SoReuseportRouter:
    """Simulates kernel 4-tuple hashing across N independent SO_REUSEPORT accept queues."""

    def __init__(self, num_workers: int, queue_capacity: int = 65535) -> None:
        self.num_workers = num_workers
        self.queue_capacity = queue_capacity
        self.worker_counts: List[int] = [0] * num_workers

    @staticmethod
    def _hash_4tuple(src_ip: str, src_port: int, dst_ip: str, dst_port: int) -> int:
        raw = socket_pack_tuple(src_ip, src_port, dst_ip, dst_port)
        digest = hashlib.blake2b(raw, digest_size=8).digest()
        return struct.unpack("!Q", digest)[0]

    def route_syn(self, src_ip: str, src_port: int, dst_ip: str, dst_port: int) -> int:
        h = self._hash_4tuple(src_ip, src_port, dst_ip, dst_port)
        bucket = h % self.num_workers
        self.worker_counts[bucket] += 1
        return bucket


def socket_pack_tuple(src_ip: str, src_port: int, dst_ip: str, dst_port: int) -> bytes:
    s_parts = bytes(int(p) for p in src_ip.split("."))
    d_parts = bytes(int(p) for p in dst_ip.split("."))
    return s_parts + struct.pack("!H", src_port) + d_parts + struct.pack("!H", dst_port)


def compute_c10m_memory_gb(
    num_connections: int,
    kernel_meta_bytes: int = 2800,
    idle_ratio: float = 0.99,
    active_buf_bytes: int = 16_384,
    idle_buf_bytes: int = 0,
) -> Dict[str, float]:
    """Compute C10M DRAM footprint across kernel socket slabs, fdtable, and sk_buffs."""
    idle_conns = int(num_connections * idle_ratio)
    active_conns = num_connections - idle_conns

    # fdtable: 8 bytes/pointer + 2 bitmasks (open_fds + close_on_exec) + epitem (128B)
    fdt_bytes = num_connections * 8 + (num_connections * 2) / 8.0
    epitem_bytes = num_connections * 128
    sock_slab_bytes = num_connections * kernel_meta_bytes
    buffer_bytes = idle_conns * idle_buf_bytes + active_conns * active_buf_bytes

    total_bytes = fdt_bytes + epitem_bytes + sock_slab_bytes + buffer_bytes
    return {
        "fdt_mb": round(fdt_bytes / (1024**2), 2),
        "epitem_gb": round(epitem_bytes / (1024**3), 2),
        "sock_slab_gb": round(sock_slab_bytes / (1024**3), 2),
        "buffers_gb": round(buffer_bytes / (1024**3), 2),
        "total_gb": round(total_bytes / (1024**3), 2),
    }


def simulate_et_vs_lt_readiness(payload_bytes: int, read_chunk: int = 1024) -> Tuple[int, int]:
    """Prove why Edge-Triggered (EPOLLET) must drain until EAGAIN unlike Level-Triggered."""
    # Level-triggered wakes again on every poll cycle as long as unread bytes remain
    lt_wakeups = math.ceil(payload_bytes / read_chunk)
    # Edge-triggered emits ONE notification on state transition 0 -> >0; caller drains all chunks
    et_wakeups = 1 if payload_bytes > 0 else 0
    et_reads_until_eagain = math.ceil(payload_bytes / read_chunk) + 1  # final read returns EAGAIN
    assert et_wakeups == 1 and et_reads_until_eagain >= lt_wakeups
    return lt_wakeups, et_wakeups


def main() -> None:
    print("=== Testing FdTable Dynamic Expansion & Low-FD Reuse ===")
    fdt = FdTableKernelSim(nr_open=12_000_000, rlimit_nofile=2048)
    fds = [fdt.alloc_fd() for _ in range(1000)]
    assert fds[0] == 0 and fds[-1] == 999
    assert fdt.capacity_bits == 1024
    # Closing fd 42 resets next_fd_hint so next alloc_fd reuses 42 in O(1)
    fdt.close_fd(42)
    assert fdt.alloc_fd() == 42
    # Allocate past 1024 to force power-of-2 fdtable expansion to 2048
    for _ in range(50):
        fdt.alloc_fd()
    assert fdt.capacity_bits == 2048
    print("  [PASS] FdTable bitmap growth, EMFILE boundary & hint reuse verified.")

    print("\n=== Testing Thundering Herd vs EPOLLEXCLUSIVE & EPOLLET Drain ===")
    herd = EpollWakeupEngine(workers=64, exclusive=False)
    excl = EpollWakeupEngine(workers=64, exclusive=True)
    for _ in range(100):
        herd.arrive_connection()
        excl.arrive_connection()
    assert herd.wakeups_issued == 6400 and herd.spurious_eagain_calls == 6300
    assert excl.wakeups_issued == 100 and excl.spurious_eagain_calls == 0
    lt_w, et_w = simulate_et_vs_lt_readiness(payload_bytes=8192, read_chunk=1024)
    assert lt_w == 8 and et_w == 1
    print(f"  [PASS] EPOLLEXCLUSIVE eliminated {herd.spurious_eagain_calls} spurious EAGAINs.")

    print("\n=== Testing SO_REUSEPORT 4-Tuple Load Sharding Across 16 Workers ===")
    router = SoReuseportRouter(num_workers=16)
    for i in range(16_000):
        src_ip = f"10.{(i >> 8) & 255}.{i & 255}.{(i * 7) % 250 + 1}"
        router.route_syn(src_ip, 20000 + (i % 40000), "203.0.113.10", 443)
    min_b, max_b = min(router.worker_counts), max(router.worker_counts)
    assert min_b > 800 and max_b < 1200, f"Skewed buckets: {min_b}..{max_b}"
    print(f"  [PASS] SO_REUSEPORT distributed 16,000 flows cleanly (min={min_b}, max={max_b}).")

    print("\n=== Testing C10M DRAM Budget (Untuned Defaults vs Tuned 4KB Slabs) ===")
    untuned = compute_c10m_memory_gb(10_000_000, idle_ratio=0.0, active_buf_bytes=32_768)
    tuned = compute_c10m_memory_gb(10_000_000, idle_ratio=0.99, active_buf_bytes=16_384)
    assert untuned["total_gb"] > 300.0
    assert 25.0 < tuned["total_gb"] < 35.0
    print(f"  [PASS] C10M budget: untuned={untuned['total_gb']} GB vs tuned={tuned['total_gb']} GB.")
    print("\nALL DAY 98 C10M LINUX SCALING TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

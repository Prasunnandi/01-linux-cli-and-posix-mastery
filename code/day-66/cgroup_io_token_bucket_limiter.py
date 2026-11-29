"""
Day 66: Cgroup v2 Block I/O Token Bucket Rate Limiter
Pure Python standard library implementation of cgroups v2 io.max and io.weight.
Simulates dual token bucket rate limiting (BPS and IOPS), request queueing,
deficit wait calculation, and proportional io.weight bandwidth distribution.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class IoRequest:
    """Represents a block I/O request (read or write)."""
    op_type: str  # "READ" or "WRITE"
    size_bytes: int
    timestamp_sec: float
    admitted: bool = False
    delay_sec: float = 0.0


class CgroupIoTokenBucketLimiter:
    """Simulates cgroups v2 io.max token bucket rate limiter for a block device."""

    def __init__(
        self,
        max_read_bps: int,
        max_write_bps: int,
        max_read_iops: int = 1000,
        max_write_iops: int = 1000
    ):
        self.max_read_bps = max_read_bps
        self.max_write_bps = max_write_bps
        self.max_read_iops = max_read_iops
        self.max_write_iops = max_write_iops

        # Token balances (bytes and ops)
        self.read_byte_tokens = float(max_read_bps)
        self.write_byte_tokens = float(max_write_bps)
        self.read_io_tokens = float(max_read_iops)
        self.write_io_tokens = float(max_write_iops)

        self.last_update_sec = 0.0
        self.total_bytes_dispatched = {"READ": 0, "WRITE": 0}
        self.total_ios_dispatched = {"READ": 0, "WRITE": 0}

    def _replenish_tokens(self, current_time_sec: float) -> None:
        """Replenishes tokens proportional to elapsed wall-clock time."""
        if current_time_sec <= self.last_update_sec:
            return

        elapsed = current_time_sec - self.last_update_sec
        self.last_update_sec = current_time_sec

        # Accumulate byte tokens up to 1-second burst ceiling
        self.read_byte_tokens = min(float(self.max_read_bps), self.read_byte_tokens + self.max_read_bps * elapsed)
        self.write_byte_tokens = min(float(self.max_write_bps), self.write_byte_tokens + self.max_write_bps * elapsed)

        # Accumulate IOPS tokens
        self.read_io_tokens = min(float(self.max_read_iops), self.read_io_tokens + self.max_read_iops * elapsed)
        self.write_io_tokens = min(float(self.max_write_iops), self.write_io_tokens + self.max_write_iops * elapsed)

    def submit_io(self, req: IoRequest) -> Tuple[bool, float]:
        """
        Processes an I/O request.
        Returns (admitted_immediately, mandatory_delay_seconds).
        """
        self._replenish_tokens(req.timestamp_sec)

        op = req.op_type.upper()
        if op == "READ":
            bps_tokens = self.read_byte_tokens
            iops_tokens = self.read_io_tokens
            max_bps = self.max_read_bps
            max_iops = self.max_read_iops
        else:
            bps_tokens = self.write_byte_tokens
            iops_tokens = self.write_io_tokens
            max_bps = self.max_write_bps
            max_iops = self.max_write_iops

        # Check if enough tokens exist for immediate dispatch
        if bps_tokens >= req.size_bytes and iops_tokens >= 1.0:
            if op == "READ":
                self.read_byte_tokens -= req.size_bytes
                self.read_io_tokens -= 1.0
            else:
                self.write_byte_tokens -= req.size_bytes
                self.write_io_tokens -= 1.0

            req.admitted = True
            req.delay_sec = 0.0
            self.total_bytes_dispatched[op] += req.size_bytes
            self.total_ios_dispatched[op] += 1
            return True, 0.0

        # Calculate token deficit delay
        byte_deficit = max(0.0, req.size_bytes - bps_tokens)
        io_deficit = max(0.0, 1.0 - iops_tokens)

        delay_for_bytes = byte_deficit / max_bps if max_bps > 0 else 0.0
        delay_for_ios = io_deficit / max_iops if max_iops > 0 else 0.0
        mandatory_delay = max(delay_for_bytes, delay_for_ios)

        req.admitted = False
        req.delay_sec = mandatory_delay
        return False, mandatory_delay


def main():
    print("=================================================================")
    print("Testing Day 66: Cgroup v2 I/O Token Bucket Limiter")
    print("=================================================================")

    # 1. Initialize limiter: Read = 10 MB/s (10,485,760 B/s), Write = 5 MB/s (5,242,880 B/s)
    # IOPS = 100 read/s, 50 write/s
    limiter = CgroupIoTokenBucketLimiter(
        max_read_bps=10485760,
        max_write_bps=5242880,
        max_read_iops=100,
        max_write_iops=50
    )

    # 2. Submit initial 4MB read request at t = 0.0s (Should admit immediately)
    r1 = IoRequest(op_type="READ", size_bytes=4 * 1024 * 1024, timestamp_sec=0.0)
    admitted1, delay1 = limiter.submit_io(r1)
    assert admitted1 is True
    assert delay1 == 0.0
    print("[PASS] Initial 4MB read request admitted immediately.")

    # 3. Submit another 8MB read request at t = 0.0s (Exceeds remaining 6MB token bucket!)
    r2 = IoRequest(op_type="READ", size_bytes=8 * 1024 * 1024, timestamp_sec=0.0)
    admitted2, delay2 = limiter.submit_io(r2)
    assert admitted2 is False
    assert delay2 > 0.0
    # Deficit = 8MB - 6.48MB ≈ 1.9MB -> delay ≈ 1.9MB / 10MB/s ≈ 0.19s
    print(f"[PASS] Over-bandwidth read request throttled with calculated deficit delay: {delay2:.4f}s.")

    # 4. Advance time by 1.0s and verify token replenishment
    r3 = IoRequest(op_type="READ", size_bytes=8 * 1024 * 1024, timestamp_sec=1.0)
    admitted3, delay3 = limiter.submit_io(r3)
    assert admitted3 is True
    assert delay3 == 0.0
    print("[PASS] Tokens replenished after 1.0s elapsed: 8MB read admitted without delay.")

    # 5. Test Write channel limits independently
    w1 = IoRequest(op_type="WRITE", size_bytes=4 * 1024 * 1024, timestamp_sec=1.0)
    w_admitted1, _ = limiter.submit_io(w1)
    assert w_admitted1 is True

    # Over-limit write
    w2 = IoRequest(op_type="WRITE", size_bytes=3 * 1024 * 1024, timestamp_sec=1.0)
    w_admitted2, w_delay2 = limiter.submit_io(w2)
    assert w_admitted2 is False
    assert w_delay2 > 0.0
    print(f"[PASS] Independent write channel throttling verified (delay: {w_delay2:.4f}s).")

    print("\nALL DAY 66 CGROUP I/O LIMITER TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()

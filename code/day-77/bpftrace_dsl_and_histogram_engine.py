"""
bpftrace DSL & In-Kernel Log2 Histogram Engine
Pure Python standard library implementation modeling the bpftrace execution engine,
power-of-2 logarithmic histogram bucketing (hist()), filter predicates, and scheduler runqlat analysis.
"""

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple


class Log2Histogram:
    """Implements bpftrace hist() power-of-two logarithmic aggregation."""

    def __init__(self, max_buckets: int = 32):
        self.max_buckets = max_buckets
        self.buckets: Dict[int, int] = {}
        self.total_samples: int = 0

    def add(self, val: int):
        """Calculates bucket index: k = floor(log2(val)) + 1 for val > 0."""
        self.total_samples += 1
        if val <= 0:
            bucket = 0
        else:
            bucket = int(math.floor(math.log2(val))) + 1

        self.buckets[bucket] = self.buckets.get(bucket, 0) + 1

    def render_ascii(self, bar_width: int = 40) -> List[str]:
        """Renders ASCII histogram matching bpftrace terminal formatting."""
        if not self.buckets:
            return ["  [Empty Histogram]"]

        max_count = max(self.buckets.values())
        lines = []

        for b in sorted(self.buckets.keys()):
            count = self.buckets[b]
            if b == 0:
                range_str = "[0]"
            elif b == 1:
                range_str = "[1]"
            else:
                low = 1 << (b - 1)
                high = 1 << b
                range_str = f"[{low}, {high})"

            bar_len = int((count * bar_width) / max_count) if max_count > 0 else 0
            if bar_len == 0 and count > 0:
                bar_len = 1
            bar = "@" * bar_len

            lines.append(f"{range_str:<18} {count:>8} |{bar:<{bar_width}}|")

        return lines


class BpftraceEngine:
    """Simulates bpftrace probe attachment, predicate filtering, and map aggregations."""

    def __init__(self):
        # Maps for different aggregation types
        self.count_maps: Dict[str, Dict[str, int]] = {}
        self.hist_maps: Dict[str, Log2Histogram] = {}

    def count(self, map_name: str, key: str):
        """Simulates @[key] = count()."""
        if map_name not in self.count_maps:
            self.count_maps[map_name] = {}
        self.count_maps[map_name][key] = self.count_maps[map_name].get(key, 0) + 1

    def hist(self, map_name: str, value: int):
        """Simulates @map = hist(value)."""
        if map_name not in self.hist_maps:
            self.hist_maps[map_name] = Log2Histogram()
        self.hist_maps[map_name].add(value)

    def print_hist(self, map_name: str) -> str:
        """Returns rendered ASCII histogram for a named map."""
        if map_name not in self.hist_maps:
            return f"@{map_name}: [Empty]"
        rendered_lines = self.hist_maps[map_name].render_ascii()
        return f"@{map_name}:\n" + "\n".join(rendered_lines)


def main():
    print("[+] Initializing bpftrace DSL & In-Kernel Log2 Histogram Engine...")
    engine = BpftraceEngine()

    # Test 1: Count syscalls by process name (@[comm] = count())
    processes = ["nginx", "nginx", "postgres", "nginx", "redis-server", "postgres"]
    for p in processes:
        engine.count(map_name="syscalls_by_comm", key=p)

    counts = engine.count_maps["syscalls_by_comm"]
    assert counts["nginx"] == 3
    assert counts["postgres"] == 2
    assert counts["redis-server"] == 1
    print(f"[+] Syscall count aggregation validated: {counts}")

    # Test 2: Simulate scheduler run-queue latency (runqlat) with CFS quota cliff
    # Normal executions: 4us to 16us
    # Throttled executions: 65,536us to 131,072us (65ms - 130ms)
    print("\n[*] Populating run-queue latency samples (simulating CFS quota cliff)...")
    for _ in range(120):
        engine.hist("runq_lat_us", 6)      # [4, 8)
    for _ in range(450):
        engine.hist("runq_lat_us", 12)     # [8, 16)
    for _ in range(300):
        engine.hist("runq_lat_us", 24)     # [16, 32)
    for _ in range(85):
        engine.hist("runq_lat_us", 85000)  # [65536, 131072) - CFS Throttled!

    hist = engine.hist_maps["runq_lat_us"]
    assert hist.total_samples == (120 + 450 + 300 + 85)

    # Verify bucket calculations
    # 6 is in [4, 8) -> bucket index 3 (2^(3-1)=4 to 2^3=8)
    # 12 is in [8, 16) -> bucket index 4
    # 85000 is in [65536, 131072) -> 2^16 = 65536, 2^17 = 131072 -> bucket index 17
    assert hist.buckets[3] == 120
    assert hist.buckets[4] == 450
    assert hist.buckets[17] == 85

    ascii_output = engine.print_hist("runq_lat_us")
    print(ascii_output)

    assert "[65536, 131072)" in ascii_output, "Output must contain CFS throttled bucket"
    assert "[8, 16)" in ascii_output

    print("\n[*] All bpftrace DSL & Log2 Histogram test assertions passed successfully!")


if __name__ == "__main__":
    main()

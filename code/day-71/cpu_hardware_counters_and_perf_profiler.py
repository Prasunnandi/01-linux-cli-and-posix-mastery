"""
CPU Hardware Counter & PMU Performance Profiler Simulator
Pure Python standard library implementation modeling a hardware PMU,
calculating microarchitectural ratios (IPC, Cache Miss %, AMAT), and sampling hot spots.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class HardwareSample:
    instruction_pointer: int
    symbol: str
    cycle_timestamp: int
    event_type: str


@dataclass
class PMUCounters:
    cycles: int = 0
    instructions: int = 0
    cache_references: int = 0
    cache_misses: int = 0
    branches: int = 0
    branch_misses: int = 0

    @property
    def ipc(self) -> float:
        """Instructions Per Cycle."""
        return (self.instructions / self.cycles) if self.cycles > 0 else 0.0

    @property
    def cpi(self) -> float:
        """Cycles Per Instruction."""
        return (self.cycles / self.instructions) if self.instructions > 0 else 0.0

    @property
    def cache_miss_rate(self) -> float:
        """Cache miss percentage."""
        return (self.cache_misses / self.cache_references) if self.cache_references > 0 else 0.0

    @property
    def branch_miss_rate(self) -> float:
        """Branch misprediction percentage."""
        return (self.branch_misses / self.branches) if self.branches > 0 else 0.0

    def compute_amat(self, t_l1: float = 4.0, t_dram: float = 200.0) -> float:
        """Average Memory Access Time in cycles: AMAT = t_L1 + (Miss_Rate * t_DRAM)."""
        return t_l1 + (self.cache_miss_rate * t_dram)


class PerfProfilerEngine:
    """Simulates the Linux perf subsystem with counting and sampling capabilities."""

    def __init__(self, sample_period: int = 1000):
        self.counters = PMUCounters()
        self.sample_period = sample_period
        self.samples: List[HardwareSample] = []
        self._sample_accumulator = 0
        self.symbol_table: Dict[int, str] = {}

    def register_symbol(self, address: int, name: str):
        self.symbol_table[address] = name

    def execute_instruction(
        self,
        address: int,
        is_memory_access: bool = False,
        is_cache_miss: bool = False,
        is_branch: bool = False,
        is_branch_miss: bool = False,
        cycles_consumed: int = 1
    ):
        """Simulates CPU retirement of an instruction and updates PMU hardware counters."""
        self.counters.instructions += 1
        self.counters.cycles += cycles_consumed

        if is_memory_access:
            self.counters.cache_references += 1
            if is_cache_miss:
                self.counters.cache_misses += 1
                # Memory stall adds 150 cycles
                self.counters.cycles += 150

        if is_branch:
            self.counters.branches += 1
            if is_branch_miss:
                self.counters.branch_misses += 1
                # Pipeline flush stall adds 18 cycles
                self.counters.cycles += 18

        # Sampling trigger on counter overflow
        self._sample_accumulator += 1
        if self._sample_accumulator >= self.sample_period:
            self._sample_accumulator = 0
            sym = self.symbol_table.get(address, f"sub_{address:08x}")
            sample = HardwareSample(
                instruction_pointer=address,
                symbol=sym,
                cycle_timestamp=self.counters.cycles,
                event_type="CYCLES"
            )
            self.samples.append(sample)

    def generate_report(self) -> Dict[str, float]:
        """Generate macro-level architectural metrics."""
        return {
            "cycles": float(self.counters.cycles),
            "instructions": float(self.counters.instructions),
            "ipc": round(self.counters.ipc, 3),
            "cpi": round(self.counters.cpi, 3),
            "cache_miss_pct": round(self.counters.cache_miss_rate * 100.0, 2),
            "branch_miss_pct": round(self.counters.branch_miss_rate * 100.0, 2),
            "amat_cycles": round(self.counters.compute_amat(), 2),
        }

    def generate_top_hotspots(self) -> List[Tuple[str, int, float]]:
        """Summarize sampling profile into function hot spots sorted by sample frequency."""
        if not self.samples:
            return []
        tally: Dict[str, int] = {}
        for s in self.samples:
            tally[s.symbol] = tally.get(s.symbol, 0) + 1

        total = len(self.samples)
        results = []
        for sym, count in sorted(tally.items(), key=lambda x: x[1], reverse=True):
            pct = round((count / total) * 100.0, 2)
            results.append((sym, count, pct))
        return results


def main():
    print("[+] Initializing CPU Hardware Counter & Perf Profiler Simulator...")
    profiler = PerfProfilerEngine(sample_period=500)

    # Register application function addresses
    profiler.register_symbol(0x401000, "fast_math_kernel")
    profiler.register_symbol(0x402000, "cache_thrashing_db_lookup")
    profiler.register_symbol(0x403000, "branchy_parser")

    # Workload 1: Efficient vectorized arithmetic (High IPC, 0 cache misses)
    for _ in range(5000):
        profiler.execute_instruction(
            address=0x401000,
            is_memory_access=False,
            cycles_consumed=1
        )

    # Workload 2: Memory-bound database scan (Severe cache misses)
    for _ in range(5000):
        profiler.execute_instruction(
            address=0x402000,
            is_memory_access=True,
            is_cache_miss=True,
            cycles_consumed=2
        )

    # Workload 3: Unpredictable branches (Branch mispredictions)
    for i in range(5000):
        profiler.execute_instruction(
            address=0x403000,
            is_branch=True,
            is_branch_miss=(i % 5 == 0),  # 20% branch misses
            cycles_consumed=1
        )

    report = profiler.generate_report()
    print("\n=== Architectural PMU Telemetry Report ===")
    for k, v in report.items():
        print(f"  {k:18s}: {v}")

    # Validations
    assert report["instructions"] == 15000, "Total retired instructions must equal 15,000"
    assert report["ipc"] < 0.2, "IPC should be severely depressed by memory stalls (< 0.20 IPC)"
    assert report["cache_miss_pct"] == 100.0, "Workload 2 had 100% cache misses"
    assert report["branch_miss_pct"] == 20.0, "Workload 3 had 20% branch misses"
    assert report["amat_cycles"] == 204.0, "AMAT should equal 4 + 1.0 * 200 = 204 cycles"

    # Profile Hotspots
    hotspots = profiler.generate_top_hotspots()
    print("\n=== Sampling Hotspot Breakdown ===")
    for sym, count, pct in hotspots:
        print(f"  {sym:30s} -> {count:3d} samples ({pct:5.1f}%)")

    assert len(hotspots) == 3, "All three functions must appear in the profile"
    print("\n[*] All CPU Hardware Counter & Perf Profiler test assertions passed!")


if __name__ == "__main__":
    main()

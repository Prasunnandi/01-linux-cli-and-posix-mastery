# Day 71: CPU Hardware Counters & PMU Performance Profiler Simulator

Welcome to Day 71 of the Linux CLI & POSIX Mastery track! In today's lab, we build a pure Python performance profiler that simulates CPU hardware Performance Monitoring Units (PMUs), computes microarchitectural efficiency metrics (Instructions Per Cycle, Cache Miss %, Average Memory Access Time), and generates statistical sampling profiles.

---

## 1. What Are We Building & Why Does It Matter?

When an application runs slowly, high-level timers (like measuring elapsed seconds) cannot explain **why** the CPU is struggling. A function might execute few instructions but spend millions of clock cycles stalled waiting for data to arrive from main memory (DRAM), or suffer pipeline flushes from branch mispredictions.

Modern processors provide on-chip **Performance Monitoring Units (PMUs)** containing hardware counter registers. The Linux `perf` tool reads these counters to diagnose:
1. **Instructions Per Cycle (IPC)**: Whether the CPU is retiring instructions rapidly ($> 2.0$) or stalling on memory/locks ($< 0.5$).
2. **Cache Miss Ratios**: How frequently data requests miss the fast L1/L2 caches and require high-latency DRAM trips.
3. **Statistical Sampling (`perf record`)**: Periodically sampling the Instruction Pointer (RIP) to identify exactly which functions consume the most CPU cycles without slowing down production applications.

In this lab, we build a simulator that tracks these microarchitectural hardware events and generates a diagnostic report.

---

## 2. Python Concepts for Beginners

Let's explore the key Python programming techniques used in this lab:

### 1. Python Properties for Dynamic Computed Attributes
Instead of writing separate getter functions like `get_ipc()`, Python's `@property` decorator allows methods to be accessed like ordinary attributes while evaluating dynamically:
```python
@dataclass
class PMUCounters:
    cycles: int = 0
    instructions: int = 0

    @property
    def ipc(self) -> float:
        # Dynamically calculate IPC whenever accessed, guarding against division by zero
        return (self.instructions / self.cycles) if self.cycles > 0 else 0.0
```

### 2. Frequency Tallying with Dictionaries
To aggregate statistical samples into a top-functions ranking, we use standard Python dictionaries with `.get()`:
```python
tally: Dict[str, int] = {}
for sample in self.samples:
    # Increment count for this symbol, defaulting to 0 if not previously seen
    tally[sample.symbol] = tally.get(sample.symbol, 0) + 1
```

### 3. Sorting Dictionaries by Value
To rank hotspots from highest sample count to lowest, we sort dictionary items using a lambda key function:
```python
# Sort items by count (index 1 of each tuple) in descending order
sorted_hotspots = sorted(tally.items(), key=lambda item: item[1], reverse=True)
```

---

## 3. Step-by-Step Code Walkthrough

Our implementation in `cpu_hardware_counters_and_perf_profiler.py` contains the following components:

1. **`HardwareSample`**: A dataclass representing an NMI interrupt sample, storing the instruction pointer address, symbol name, timestamp, and event type.
2. **`PMUCounters`**: Encapsulates raw counter registers (`cycles`, `instructions`, `cache_references`, `cache_misses`, `branches`, `branch_misses`) and exposes properties for:
   - `ipc`: Ratio of retired instructions to CPU clock cycles.
   - `cache_miss_rate`: Fraction of memory references that miss on-chip caches.
   - `branch_miss_rate`: Percentage of conditional branches mispredicted.
   - `compute_amat(t_l1, t_dram)`: Calculates Average Memory Access Time in clock cycles.
3. **`PerfProfilerEngine`**:
   - `register_symbol(address, name)`: Maps instruction pointer addresses to human-readable function symbols.
   - `execute_instruction(...)`: Simulates instruction retirement, updates hardware counters, models memory/pipeline stall cycles, and triggers statistical sampling every `sample_period` instructions.
   - `generate_report()`: Formats architectural metrics into a dictionary.
   - `generate_top_hotspots()`: Aggregates samples into a sorted frequency distribution.
4. **`main()`**: Executes three simulated workloads (compute-bound, memory-stalled, and branchy), verifies derived mathematical metrics with assertions, and prints the profile report.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-71/cpu_hardware_counters_and_perf_profiler.py
```

Expected terminal output:
```text
[+] Initializing CPU Hardware Counter & Perf Profiler Simulator...

=== Architectural PMU Telemetry Report ===
  cycles            : 788000.0
  instructions      : 15000.0
  ipc               : 0.019
  cpi               : 52.533
  cache_miss_pct    : 100.0
  branch_miss_pct   : 20.0
  amat_cycles       : 204.0

=== Sampling Hotspot Breakdown ===
  fast_math_kernel               ->  10 samples ( 33.3%)
  cache_thrashing_db_lookup      ->  10 samples ( 33.3%)
  branchy_parser                 ->  10 samples ( 33.3%)

[*] All CPU Hardware Counter & Perf Profiler test assertions passed!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`ZeroDivisionError: division by zero`**:
   - *Cause*: Accessing `ipc` or `cache_miss_rate` before any cycles or memory references have been simulated.
   - *Fix*: Always use conditional expressions `(instructions / cycles) if cycles > 0 else 0.0`.
2. **`KeyError: address not in symbol_table`**:
   - *Cause*: Attempting to sample an unregistered instruction pointer address.
   - *Fix*: Use `self.symbol_table.get(address, f"sub_{address:08x}")` to provide a fallback hexadecimal label.
3. **`AssertionError: IPC should be severely depressed`**:
   - *Cause*: Not applying stall cycles during simulated cache misses or branch mispredictions.
   - *Fix*: Ensure memory stalls add DRAM latency (e.g. 150 cycles) and branch mispredictions add pipeline flush latency (e.g. 18 cycles).

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Configurable Sampling Event**: Extend `PerfProfilerEngine` to support sampling on specific hardware events (e.g. overflow every 100 cache misses instead of every 1000 instructions).
2. **Challenge 2: ASCII Flamegraph Visualizer**: Write a formatting function that prints a hierarchical ASCII tree of sampled functions representing call-stack nesting.
3. **Challenge 3: Multi-Core False Sharing Detector**: Model two concurrent CPU cores updating adjacent memory addresses within the same 64-byte simulated cache line and calculate the resulting coherency invalidation stall cycles.

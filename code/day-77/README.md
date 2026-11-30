# Day 77: bpftrace DSL & In-Kernel Log2 Histogram Engine

Welcome to Day 77 of the Linux CLI & POSIX Mastery track! In today's lab, we construct a pure Python simulation of the `bpftrace` execution engine, implementing in-kernel map aggregations (`count()`, `hist()`), power-of-two logarithmic bucketing, and scheduler run-queue latency (`runqlat`) analysis.

---

## 1. What Are We Building & Why Does It Matter?

While writing raw eBPF bytecode in C or BCC requires substantial boilerplate, `bpftrace` provides a high-level scripting language that allows engineers to diagnose kernel bottlenecks using powerful one-liners.

A critical design principle of `bpftrace` is **in-kernel aggregation**:
1. If an event occurs 1,000,000 times per second, traditional tools copy all 1,000,000 event records to user space, wasting memory bandwidth and CPU cycles.
2. In `bpftrace`, the eBPF program updates an in-kernel map (e.g. incrementing a counter or bucketing a histogram). Only the compact aggregated summary is retrieved when tracing terminates.
3. The `hist()` function groups measurements into **power-of-two logarithmic buckets** ($[1, 2)$, $[2, 4)$, $[4, 8)$, $\dots$, $[65536, 131072)$). This allows a tiny array of 32 or 64 integers to capture latencies ranging from single nanoseconds to hours with logarithmic fidelity.

In this lab, we implement the mathematical logarithmic bucketing algorithm and ASCII visualization engine used by `bpftrace`.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python programming techniques used in today's lab:

### 1. Logarithmic Bucket Indexing with `math.log2()`
To map an arbitrary positive integer into its corresponding power-of-two bucket, we take the base-2 logarithm and round down to the nearest integer:
```python
import math

if val <= 0:
    bucket = 0
else:
    # floor(log2(val)) calculates the highest power of 2 less than or equal to val
    bucket = int(math.floor(math.log2(val))) + 1
```

### 2. Bitwise Shifts to Compute Power-of-Two Ranges
Instead of slow exponentiation (`2 ** b`), bitwise left shift (`1 << b`) computes powers of two instantly:
```python
# Compute lower bound 2^(b - 1) and upper bound 2^b
low = 1 << (b - 1)
high = 1 << b
range_str = f"[{low}, {high})"
```

### 3. Proportional ASCII Bar Formatting
To render clean terminal distribution charts, we calculate each bucket's bar length proportional to the maximum bucket count:
```python
# Scale bar length between 0 and bar_width (e.g. 40 characters)
bar_len = int((count * bar_width) / max_count)
bar = "@" * bar_len
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `bpftrace_dsl_and_histogram_engine.py` contains the following architecture:

1. **`Log2Histogram`**:
   - `add(val)`: Calculates the logarithmic bucket index using `math.log2()` and increments the bucket counter.
   - `render_ascii(bar_width)`: Formats the distribution table with range labels (e.g. `[8, 16)`), sample counts, and proportional ASCII bars (`@@@@`).
2. **`BpftraceEngine`**:
   - `count(map_name, key)`: Simulates `@map[key] = count()`, tracking event frequency across categories.
   - `hist(map_name, value)`: Simulates `@map = hist(value)`, routing measurements into a `Log2Histogram`.
   - `print_hist(map_name)`: Returns the formatted multi-line ASCII output string.
3. **`main()`**:
   - Executes positive tests for syscall frequency counting by process name.
   - Populates run-queue latency samples modeling a Kubernetes CFS quota cliff, where throttled processes stall in the $[65536, 131072)$ microsecond bucket.
   - Asserts mathematical bucket assignments and verifies ASCII formatting.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-77/bpftrace_dsl_and_histogram_engine.py
```

Expected terminal output:
```text
[+] Initializing bpftrace DSL & In-Kernel Log2 Histogram Engine...
[+] Syscall count aggregation validated: {'nginx': 3, 'postgres': 2, 'redis-server': 1}

[*] Populating run-queue latency samples (simulating CFS quota cliff)...
@runq_lat_us:
[4, 8)                  120 |@@@@@@@@@@                              |
[8, 16)                 450 |@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@|
[16, 32)                300 |@@@@@@@@@@@@@@@@@@@@@@@@@@              |
[65536, 131072)          85 |@@@@@@@                                 |

[*] All bpftrace DSL & Log2 Histogram test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`ValueError: math domain error`**:
   - *Cause*: Calling `math.log2(0)` or `math.log2(-1)`.
   - *Fix*: Always check `if val <= 0` and route non-positive measurements into bucket 0.
2. **`ZeroDivisionError: division by zero in bar formatting`**:
   - *Cause*: Formatting an empty histogram where `max_count == 0`.
   - *Fix*: Guard with `if not self.buckets: return [" [Empty Histogram]"]`.
3. **`AssertionError: CFS throttled bucket missing`**:
   - *Cause*: Passing latency values outside the expected power-of-two range.
   - *Fix*: Verify that $85,000\mu s$ falls between $65,536$ ($2^{16}$) and $131,072$ ($2^{17}$).

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Linear Histogram (`lhist()`)**: Implement a `LinearHistogram` class that groups values into uniform steps (e.g. `lhist(status_code, 200, 600, 50)`).
2. **Challenge 2: Statistical Quantile Calculator**: Add a method to `Log2Histogram` that estimates the $p50$, $p90$, and $p99$ percentiles based on the cumulative bucket distributions.
3. **Challenge 3: Kernel Stack Aggregation**: Extend `BpftraceEngine` to support call stack aggregation (`@[kstack] = count()`) and format indented stack frames.

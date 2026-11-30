# Day 76: BCC Event Tracer & System Telemetry Simulator

Welcome to Day 76 of the Linux CLI & POSIX Mastery track! In today's lab, we construct a pure Python event telemetry simulator that models the core tools of the BPF Compiler Collection (BCC): `execsnoop` for short-lived process storm detection, `opensnoop` for file I/O latency, and `biosnoop` for block device queuing and service time analysis.

---

## 1. What Are We Building & Why Does It Matter?

Standard Linux performance utilities like `top`, `ps`, and `iostat` rely on periodic sampling intervals (e.g. once every 1 to 5 seconds). Consequently, they suffer from two major visibility blind spots:
1. **Short-Lived Fleeting Processes**: If a script spawns thousands of child processes that execute for 2 milliseconds each and immediately terminate, `top` never observes them, even though they consume $100\%$ CPU in kernel fork/exec overhead.
2. **I/O Tail-Latency Outliers**: Averaging disk activity over 5 seconds conceals individual I/O requests that stall on physical flash memory for 50 milliseconds.

The BPF Compiler Collection (BCC) solves these problems using in-kernel event-driven instrumentation:
- **`execsnoop`**: Traces `execve(2)` system calls as they happen, capturing PID, parent PID, and full arguments.
- **`opensnoop`**: Traces `openat(2)` calls, revealing failing file lookups (`ENOENT`) and latency.
- **`biosnoop`**: Traces disk I/O at the block layer, breaking down software queue wait time vs physical disk controller service time.

In this lab, we build a simulator that captures these event streams and detects performance anomalies.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python programming techniques used in today's implementation:

### 1. Modeling Heterogeneous Event Streams with Dataclasses
Each BCC tool produces a distinct event schema. We use Python `@dataclass` objects to define structured types for execution, file, and block events:
```python
@dataclass
class BioEvent:
    timestamp_s: float
    comm: str
    pid: int
    disk_name: str
    is_write: bool
    queue_time_us: float
    service_time_us: float
```

### 2. Grouping Events with Dictionaries of Lists
To detect runaway process storms originating from a single parent process, we group events by parent PID (`ppid`):
```python
ppid_counts: Dict[int, List[ExecEvent]] = {}
for ev in self.exec_events:
    if ev.ppid not in ppid_counts:
        ppid_counts[ev.ppid] = []
    ppid_counts[ev.ppid].append(ev)
```

### 3. Queue Depth Calculations with Little's Law
We implement Little's Law ($L = \lambda \times W$), multiplying arrival rate (IOPS) by average total wait duration in seconds:
```python
avg_sec = sum(ev.total_latency_us for ev in self.bio_events) / (len(self.bio_events) * 1_000_000.0)
queue_depth = arrival_rate_iops * avg_sec
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `bcc_event_tracer_simulator.py` contains the following components:

1. **`ExecEvent`**, **`OpenEvent`**, and **`BioEvent`**: Dataclasses representing telemetry emitted by `execsnoop`, `opensnoop`, and `biosnoop`.
2. **`BccTracerEngine`**:
   - `record_exec(...)`: Records process invocations with command-line arguments.
   - `record_open(...)`: Records file open requests, return file descriptors, error codes, and open latency.
   - `record_bio(...)`: Records block I/O operations, sector numbers, bytes transferred, queue time, and hardware service time.
   - `detect_process_storms(threshold_rate)`: Scans recorded process executions to detect runaway parent processes spawning excessive child processes.
   - `calculate_storage_queue_depth(arrival_rate_iops)`: Applies Little's Law to calculate average queue depth.
   - `generate_biosnoop_report()`: Formats block I/O events into a tabular report, flagging latency outliers ($\ge 10\text{ ms}$) with an asterisk (`*`).
3. **`main()`**: Executes tests simulating a runaway cron script spawning 60 processes, detects a failed SSL certificate open, validates block I/O latency formatting, and verifies Little's Law calculations.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-76/bcc_event_tracer_simulator.py
```

Expected terminal output:
```text
[+] Initializing BCC Event Tracer Simulator (execsnoop, opensnoop, biosnoop)...
[+] execsnoop: Caught process storm! PPID 9100 spawned 60 processes (grep).
[+] opensnoop: Caught failed open on '/etc/nginx/ssl/cert.pem' (errno=2).

=== Simulated biosnoop Telemetry Report ===
TIME(s)  COMM         PID    DISK     T   SECTOR     BYTES    QUE(ms)  LAT(ms)
------------------------------------------------------------------------------
102.00   postgres     4500   nvme0n1  W   12000      4096       0.01    0.12  
102.10   postgres     4500   nvme0n1  W   12008      4096       0.01   45.00 *

[*] Little's Law Queue Depth at 1,000 IOPS: 22.57 concurrent requests

[*] All BCC Event Tracer test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`ZeroDivisionError: division by zero in Little's Law`**:
   - *Cause*: Calling `calculate_storage_queue_depth()` before any block I/O events have been recorded.
   - *Fix*: Guard with `if not self.bio_events: return 0.0`.
2. **`KeyError: ppid not found`**:
   - *Cause*: Accessing `ppid_counts[ev.ppid]` without initializing the list.
   - *Fix*: Check membership or use `collections.defaultdict(list)`.
3. **`AssertionError: Caught process storm failed`**:
   - *Cause*: Using a threshold higher than the number of simulated events.
   - *Fix*: Ensure the test loop spawns more child processes than `threshold_rate`.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Failed Execsnoop Tracker**: Extend `ExecEvent` to track return codes and alert when a script repeatedly fails with `-ENOENT` (executable not found in PATH).
2. **Challenge 2: Heatmap Distribution of Disk Latency**: Write a summary function that buckets block I/O latency into power-of-two microsecond ranges (e.g. $[0, 64)$, $[64, 128)$, $[128, 256)$).
3. **Challenge 3: Real-Time Rate Window**: Implement a sliding 1-second time window for `detect_process_storms` so that events spanning across multiple minutes are not misidentified as a single instantaneous storm.

# Day 66: Cgroup v2 Block I/O Token Bucket Limiter

## 1. What Are We Building & Why Does It Matter?
In shared infrastructure, a single container performing aggressive disk reads or unbuffered writes can exhaust storage controller queues, starving latency-sensitive databases.

Control Groups v2 redesigned the block I/O controller (`io`) to provide unified rate-limiting for modern block devices. The `io.max` interface regulates storage through dual **Token Bucket** limits:
1. **Bytes Per Second (BPS)**: Limits total throughput in bytes per second (`rbps` and `wbps`).
2. **Operations Per Second (IOPS)**: Limits transaction frequency in I/O operations per second (`riops` and `wiops`).

When an I/O request exceeds the current token balance, the kernel places the block request (`struct bio`) onto a delayed submission queue and calculates an exact deficit delay time. In this lab, we build a pure Python continuous token bucket rate limiter simulating block device bandwidth and IOPS throttling.

## 2. Python Concepts for Beginners
Here are the key Python programming techniques used in this project:

- **Continuous Rate Token Replenishment**:
  Instead of incrementing tokens with discrete timer ticks, we compute elapsed time $\Delta t$ on each request and replenish tokens continuously:
  ```python
  elapsed = current_time - last_update_time
  tokens = min(burst_ceiling, tokens + rate * elapsed)
  ```
- **Deficit Delay Calculation**:
  Calculating the exact waiting time needed to accumulate the missing tokens:
  ```python
  deficit = requested_amount - available_tokens
  delay = deficit / rate
  ```
- **Dataclasses with Operation Type Selectors**:
  Modeling block operations cleanly with typed metadata:
  ```python
  from dataclasses import dataclass

  @dataclass
  class IoRequest:
      op_type: str  # "READ" or "WRITE"
      size_bytes: int
      timestamp_sec: float
      admitted: bool = False
      delay_sec: float = 0.0
  ```
- **Dictionary Lookups for Channel Multiplexing**:
  Tracking per-channel metrics without duplicate conditional branches:
  ```python
  self.total_bytes_dispatched[op] += req.size_bytes
  ```

## 3. Step-by-Step Code Walkthrough
1. **`IoRequest` Dataclass**: Captures I/O parameters (`op_type`, `size_bytes`, `timestamp_sec`, `admitted`, and `delay_sec`).
2. **`CgroupIoTokenBucketLimiter`**:
   - Initialized with distinct read/write byte rates and IOPS limits.
   - `_replenish_tokens()`: Calculates elapsed wall-clock seconds and updates token buckets up to a 1-second burst ceiling.
   - `submit_io()`: Evaluates requests against both byte and IOPS balances. If tokens are sufficient, admits the request and decrements tokens; otherwise, computes the required delay to accumulate the deficit.

## 4. How to Run & Expected Output
Run the unit test script directly from your terminal:
```bash
python code/day-66/cgroup_io_token_bucket_limiter.py
```

Expected terminal output:
```text
=================================================================
Testing Day 66: Cgroup v2 I/O Token Bucket Limiter
=================================================================
[PASS] Initial 4MB read request admitted immediately.
[PASS] Over-bandwidth read request throttled with calculated deficit delay: 0.1916s.
[PASS] Tokens replenished after 1.0s elapsed: 8MB read admitted without delay.
[PASS] Independent write channel throttling verified (delay: 0.3355s).

ALL DAY 66 CGROUP I/O LIMITER TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **`ZeroDivisionError` on Deficit Calculation**:
  *Cause*: Dividing by `max_bps` when bandwidth is configured as unlimited ($0$).
  *Fix*: Check `if max_bps > 0` before calculating delay.
- **Negative Token Deficit**:
  *Cause*: Forgetting to clamp deficit with `max(0.0, requested - tokens)`.
  *Fix*: Only compute delay when the requested size exceeds available tokens.
- **Cross-Channel Contamination**:
  *Cause*: Deducting read bytes from the write token bucket.
  *Fix*: Maintain isolated state variables for read and write channels.
- **Floating Point Inaccuracies**:
  *Cause*: Using small float step sizes resulting in `delay < 0.000001`.
  *Fix*: Round delays or use exact integer nanoseconds when porting to production kernels.

## 6. Beginner Exercises & Challenges
1. **FIFO Request Queue Simulator**: Implement an asynchronous queue where throttled requests are held and automatically dispatched when their calculated delay expires.
2. **Proportional `io.weight` Scheduler**: Build a multi-cgroup fair queueing simulator that distributes available drive IOPS according to relative weight ratios.
3. **Latency Target Throttler (`io.latency`)**: Implement an adaptive controller that throttles background batch jobs whenever the average read latency of high-priority database I/O exceeds $5	ext{ms}$.
4. **Burst Bucket Multiplier**: Add a configurable burst multiplier allowing temporary burst speeds up to $2	imes$ the steady-state BPS limit for the first $500	ext{ms}$.

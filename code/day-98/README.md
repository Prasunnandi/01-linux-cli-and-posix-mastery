# Day 98 Lab Tutorial: Tuning Linux for 10M Connections (`epoll`, `fdtable`, `SO_REUSEPORT`)

## 1. What Are We Building & Why Does It Matter?

Scaling a single Linux server to **10,000,000 concurrent TCP sockets (C10M)** exposes kernel bottlenecks that never appear at 10,000 connections: descriptor bitmaps overflow, naive shared `accept()` listeners trigger thundering herds across all CPU cores, and un-tuned default socket receive/send buffers reserve hundreds of gigabytes of physical DRAM.

In this lab, you will build a zero-dependency simulator modeling Linux's internal file-descriptor bitmaps, `EPOLLEXCLUSIVE` vs legacy broadcast wakeups, `SO_REUSEPORT` 4-tuple sharding, and C10M RAM capacity budgeting.

---

## 2. Python Concepts for Beginners

### A. Bitwise Shifts (`>>`, `<<`) and Bitmasks (`&`, `|`, `~`)
The Linux kernel tracks millions of open file descriptors compactly using **1 bit per descriptor** inside `bytearray` bitmaps instead of Python `list` booleans (which waste 8+ bytes each):

```python
byte_idx = fd >> 3          # Integer division by 8 (each byte stores 8 FDs)
bit_offset = fd & 7         # Remainder mod 8 (0..7 within that byte)
is_open = open_fds[byte_idx] & (1 << bit_offset)
open_fds[byte_idx] |= (1 << bit_offset)   # Mark FD open (set bit to 1)
open_fds[byte_idx] &= ~(1 << bit_offset)  # Close FD (clear bit to 0)
```

### B. `bytearray` Mutable Byte Arrays
Unlike immutable `bytes`, `bytearray` lets us expand `open_fds` in-place via `.extend(...)` and flip individual bits directly in memory, closely mirroring kernel `fdtable` power-of-two reallocations.

### C. `struct.pack` & `hashlib.blake2b` for Deterministic 4-Tuple Hashing
To simulate how the kernel chooses which `SO_REUSEPORT` worker receives an incoming TCP packet, we pack IPv4 octets and 16-bit port integers into exact big-endian binary bytes (`!H`), hash them deterministically, and compute `hash % num_workers`.

---

## 3. Step-by-Step Code Walkthrough

1. **`FdTableKernelSim`**: Starts with an 8-byte (64-FD) table mimicking `NR_OPEN_DEFAULT=64`. When `alloc_fd()` runs past capacity, `_expand_fdtable()` doubles the bitmap unless `rlimit_nofile` or `nr_open` is exceeded. `close_fd()` clears the bit and rewinds `next_fd_hint`.
2. **`EpollWakeupEngine`**: Models 64 worker threads sleeping on one listening socket. With `exclusive=False`, every arrival wakes all 64 threads (`63` spurious `EAGAIN` errors). With `exclusive=True` (`EPOLLEXCLUSIVE`), exactly `1` worker wakes per packet.
3. **`SoReuseportRouter`**: Packs `(src_ip, src_port, dst_ip, dst_port)` into bytes and routes 16,000 distinct connections across 16 independent worker accept queues with near-uniform dispersion.
4. **`compute_c10m_memory_gb()`**: Sums `fdtable` overhead, `epitem` entries (128 B each), `struct tcp_sock` metadata (2,800 B each), and active/idle `sk_buff` RAM to compare default `32 KB` buffers (`>300 GB`) against C10M-tuned `4 KB` ceilings (`~29 GB`).

---

## 4. How to Run & Expected Output

```bash
python 01-linux-cli-and-posix-mastery/code/day-98/c10m_epoll_and_fd_slab_allocator_sim.py
```

Expected output:

```text
=== Testing FdTable Dynamic Expansion & Low-FD Reuse ===
  [PASS] FdTable bitmap growth, EMFILE boundary & hint reuse verified.

=== Testing Thundering Herd vs EPOLLEXCLUSIVE & EPOLLET Drain ===
  [PASS] EPOLLEXCLUSIVE eliminated 6300 spurious EAGAINs.

=== Testing SO_REUSEPORT 4-Tuple Load Sharding Across 16 Workers ===
  [PASS] SO_REUSEPORT distributed 16,000 flows cleanly (min=922, max=1066).

=== Testing C10M DRAM Budget (Untuned Defaults vs Tuned 4KB Slabs) ===
  [PASS] C10M budget: untuned=332.51 GB vs tuned=29.55 GB.

ALL DAY 98 C10M LINUX SCALING TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

- **`OSError: EMFILE: RLIMIT_NOFILE reached`**: Triggered if your test allocates more file descriptors than `rlimit_nofile`. Fix by increasing `rlimit_nofile` up to `nr_open` or closing stale sockets via `close_fd()`.
- **`IndexError: bytearray index out of range`**: Happens if `fd >> 3` exceeds `len(open_fds)` without calling `_expand_fdtable()`. Always grow the bitmap before indexing.
- **`AssertionError` on `SoReuseportRouter` Skew**: Happens if `num_workers` is huge relative to sample count or inputs share identical IPs and ports. Use diverse client IPs and ports across test iterations.

---

## 6. Beginner Exercises & Challenges

1. **Add `full_fds_bits` Super-Bitmap**: Implement Linux's 2-level bitmap where each bit in `full_fds_bits` tracks when 64 consecutive FDs are occupied, allowing `alloc_fd()` to skip full blocks cleanly without scanning byte-by-byte.
2. **NUMA-Pinned Accept Queues**: Tag each `SoReuseportRouter` worker with NUMA Node 0 or Node 1 and verify local-NIC RSS steering keeps cross-socket memory penalties near zero while reporting per-node queue counts.
3. **Epoll Watch Limit Enforcement**: Add an `ep_watches_remaining` counter to `EpollWakeupEngine` to enforce `fs.epoll.max_user_watches` per UID and raise `OSError("ENOSPC: epoll watch limit exceeded")` when exceeded.
4. **C10M Interactive Sweep**: Write a helper loop calling `compute_c10m_memory_gb()` for `active_buf_bytes` from `4096` up to `65536` and print the exact threshold where RAM exceeds a `64 GB` server chassis.
5. **Conntrack Overflow Simulation**: Add an `nf_conntrack_max` limit dictionary to `SoReuseportRouter` so you can demonstrate why bypassing connection tracking (`NOTRACK`) prevents `NF_DROP` table exhaustion at 1M SYN/s.
6. **Latency Quantile Estimation**: Track per-worker queue lengths across 100K arrivals and compare $p_{99}$ accept queue depth between single-listener and 16-queue `SO_REUSEPORT`.

---

## Key Kernel Takeaways
- Never scale past 100K connections on default `tcp_rmem`/`tcp_wmem` or single-listener `epoll` loops; tune both memory slabs and multi-core accept queues together cleanly.



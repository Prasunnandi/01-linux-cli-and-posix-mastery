# Day 92 Lab: Zero-Downtime Blue-Green Rollout & FD Handoff Engine

## 1. What Are We Building & Why Does It Matter?

Naively restarting production services via `systemctl restart` tears down the listening socket momentarily, triggering bursts of client `RST` rejections (`ECONNREFUSED`) and aborting in-flight responses. Similarly, swapping application deployments via `ln -sfn` leaves a microsecond `ENOENT` window between `unlink` and `symlink`. Zero-downtime rollouts solve both problems at the kernel layer: inheriting or passing the live TCP listening descriptor (`SCM_RIGHTS`), setting `net.ipv4.tcp_migrate_req=1` with `SO_REUSEPORT`, draining long-lived workers behind `TimeoutStopSec`, and replacing paths atomically with `rename(2)` (`os.replace()`).

In this lab, we implement a rollout verification suite simulating `SO_REUSEPORT` accept-queue stranding, executing an actual live loopback TCP socket handoff via `os.dup()`/`socket.fromfd()` with zero client disconnects, and stress-testing concurrent file readers across an atomic swap.

---

## 2. Python Concepts for Beginners

### A. Live Socket Duplication with `os.dup()` and `socket.fromfd()`

Just like `SCM_RIGHTS` transfers kernel socket ownership into a new worker process, `os.dup(srv.fileno())` creates a second file descriptor pointing to the **exact same kernel socket object**. Even after calling `srv.close()`, the underlying TCP port and queued connections stay alive on `green_sock`!

```python
green_fd = os.dup(srv.fileno())
green_sock = socket.fromfd(green_fd, socket.AF_INET, socket.SOCK_STREAM)
os.close(green_fd)  # fromfd duplicates once more internally, so close intermediate fd cleanly
```

### B. Atomic Pointer Updates via `os.replace()`

Python's `os.replace(src, dst)` maps directly to POSIX `rename(2)` (or `ReplaceFile` on Windows), updating directory pointers atomically so concurrent readers never observe missing files (`FileNotFoundError`).

### C. Background Verification Threads with `threading.Event`

Using `stop_flag = threading.Event()` lets a continuous reader stress-test thread run concurrently alongside `os.replace()`, terminating deterministically when `stop_flag.set()` fires.

---

## 3. Step-by-Step Code Walkthrough

1. **`RolloutQueueSimulator`**:
   - Contrasts `NAIVE_RESTART` (6 dropped SYNs), unpatched `SO_REUSEPORT` (`tcp_migrate_req=False` drops 6 orphaned connections inside Blue's queue), `SO_REUSEPORT` with `tcp_migrate_req=True` (`0` drops), and shared-queue `SCM_RIGHTS` (`0` drops).

2. **`test_live_socket_inheritance_handoff()`**:
   - Binds a real TCP server on `127.0.0.1`, connects a real client sending `PING_V2\n`, duplicates ownership onto `green_sock`, **closes the original Blue socket completely**, and proves `green_sock.accept()` serves `PONG_GREEN\n` cleanly!

3. **`test_atomic_filesystem_pointer_swap()`**:
   - Runs a high-frequency reader loop continuously opening `"current"` while performing an `os.replace()` cutover from `BLUE_V1` to `GREEN_V2`, verifying zero `ENOENT` or torn reads.

4. **`GracefulWorker.drain()`**:
   - Quantifies how `TimeoutStopSec = 30.0s` gracefully completes $p_{99}$ requests while capping shutdown time for stalled 45s streams.

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-92/blue_green_fd_passing_and_rollout_engine.py
```

### Expected Output

```text
=== Testing Zero-Drop Listen Queue: Naive vs SO_REUSEPORT vs SCM_RIGHTS ===
  [PASS] Queue stranding RSTs reproduced; tcp_migrate_req=1 & SCM_RIGHTS achieved 0 drops.

=== Testing Real Loopback Socket FD Handoff (os.dup / socket.fromfd) ===
  [PASS] Real TCP client survived Blue socket close and completed I/O cleanly on Green.

=== Testing Concurrent Atomic Pointer Swap (Zero ENOENT Window) ===
  [PASS] High-frequency concurrent reader experienced zero ENOENT errors during swap.

=== Testing Graceful Worker Drain Under TimeoutStopSec ===
  [PASS] Graceful drain accounting verified cleanly (4 drained, 1 reaped at 30s deadline).

ALL DAY 92 BLUE-GREEN ZERO-DOWNTIME TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. File Descriptor Leaks with `socket.fromfd()`
- **Cause**: Calling `socket.fromfd(fd, ...)` without closing the raw `fd` returned by `os.dup()`. `fromfd` duplicates the FD again internally!
- **Fix**: Always call `os.close(green_fd)` immediately after wrapping it in `socket.fromfd(...)`.

### B. `PermissionError` During `os.replace()` on Windows
- **Cause**: On Windows, attempting to overwrite a target file while another reader thread currently holds an open file handle can raise `PermissionError` unless retry-aware or on POSIX inode semantics.
- **Fix**: Keep reader opens tight or open/close quickly in `with open(...)` blocks (or test cross-process POSIX `renameat2`). Note in `test_atomic_filesystem_pointer_swap()`, if Windows temporarily holds `cur`, verify sharing flags cleanly.

### C. `BlockingIOError` on Non-Blocking Accepted Sockets
- **Cause**: Accepting a socket while parent had `setblocking(False)` leaves accepted client sockets non-blocking or blocking unexpectedly across OSes.
- **Fix**: Explicitly invoke `conn.setblocking(True)` or set a clean `timeout` immediately after `accept()`.

---

## 6. Beginner Exercises & Challenges

1. **HTTP/2 `GOAWAY` Dual-Phase Graceful Drain**:
   Modify `GracefulWorker` to send an immediate `GOAWAY` notice (`max_stream_id`) before waiting 2 RTTs for in-flight streams to close, reducing aborted uploads on slow mobile clients.

2. **Canary Error-Budget Traffic Shifting (1% -> 10% -> 100%)**:
   Build a `CanaryRolloutController` splitting incoming connections probabilistically between Blue and Green and triggering instant automatic rollback back to Blue if Green's 5xx error ratio exceeds `0.5%`.

3. **Real UNIX Domain `socket.send_fds()` Wrapper (POSIX Linux/macOS)**:
   Implement a POSIX wrapper around `socket.send_fds()` / `recv_fds()` passing live listening sockets between independent child worker subprocesses cleanly!

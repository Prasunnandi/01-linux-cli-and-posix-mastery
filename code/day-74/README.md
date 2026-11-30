# Day 74: Kernel Function Graph Tracer & ftrace Simulator

Welcome to Day 74 of the Linux CLI & POSIX Mastery track! In today's lab, we build a pure Python simulator of the Linux kernel's `ftrace` subsystem, specifically modeling the `function_graph` tracer, shadow return stack (`ret_stack`) management, hierarchical self-time calculations, and in-kernel latency threshold filtering.

---

## 1. What Are We Building & Why Does It Matter?

While `strace` tracks system call entry and exit at the boundary of user space, it cannot see what occurs inside the Linux kernel. If `sys_read()` takes 50 milliseconds to complete, `strace` reports that 50 ms elapsed, but cannot explain whether time was spent inside the Virtual Filesystem (VFS) layer, waiting on an ext4 disk lock, or spinning on a spinlock.

The Linux kernel's built-in **ftrace** subsystem provides complete visibility into kernel function execution. Its most powerful tracer, **`function_graph`**:
1. Hooks both function entry and function return by maintaining a per-task **shadow return stack**.
2. Renders an indented call tree showing which kernel functions called which child functions.
3. Computes cumulative duration ($\Delta t$) and **self-time** (time spent exclusively in a function excluding its children).
4. Enables high-performance in-kernel threshold filtering (`tracing_thresh`), discarding fast executions and logging only calls that cause latency anomalies.

In this lab, we build a software simulator implementing these core ftrace concepts.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python programming techniques used in this lab:

### 1. Shadow Stack Management with Lists as LIFO Stacks
To track nested function execution, we use standard Python lists as Last-In-First-Out (LIFO) stacks with `.append()` and `.pop()`:
```python
# Push on function entry
self.shadow_stack.append(ShadowStackFrame(func_name, entry_time, depth))

# Pop on function return
frame = self.shadow_stack.pop()
duration = return_time - frame.entry_time
```

### 2. Hierarchical Self-Time Tracking
To compute the self-time of a parent function, we accumulate the durations of all its direct child functions and subtract them from the parent's total execution time:
```python
# Inform parent frame of child duration
if self.shadow_stack:
    self.shadow_stack[-1].child_durations_us += duration_us

# Self-time is total time minus all child times
self_time_us = max(0.0, duration_us - frame.child_durations_us)
```

### 3. Threshold Filtering
In systems engineering, filtering data before writing to logs prevents buffer overruns:
```python
# If duration is below threshold, return None immediately without logging
if duration_us < self.latency_thresh_us:
    return None
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `ftrace_function_graph_call_tree.py` contains the following components:

1. **`ShadowStackFrame`**: Dataclass representing an active stack frame on the shadow return stack, storing the function name, entry timestamp, nesting depth, and accumulated child duration.
2. **`GraphTraceEvent`**: Encapsulates a completed trace event with CPU core ID, function name, indentation depth, duration, self-time, and whether the function was a leaf.
3. **`FtraceFunctionGraphEngine`**:
   - `graph_entry(cpu_id, func_name, timestamp_us)`: Pushes a new frame to `shadow_stack` if below `max_graph_depth`.
   - `graph_return(cpu_id, timestamp_us)`: Pops the frame, computes duration, updates the parent frame's child duration tally, checks `latency_thresh_us`, and renders the formatted event.
   - `_format_event(event)`: Produces ASCII output matching ftrace conventions (e.g. `2)   1.200 us | generic_file_read_iter();`), including latency alert flags (`*` for $\ge 10\mu s$, `!` for $\ge 100\mu s$).
4. **`main()`**: Simulates a nested VFS file read call stack, verifies hierarchical self-time calculations, tests latency threshold filtering on a simulated slow routing lookup, and asserts output formatting.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-74/ftrace_function_graph_call_tree.py
```

Expected terminal output:
```text
[+] Initializing Kernel Function Graph Tracer Simulator...

=== Simulated ftrace function_graph Output ===
 2)     1.200 us |       generic_file_read_iter();
 2)     3.000 us |     } /* ext4_file_read_iter */
 2)     4.500 us |   } /* vfs_read */
 2)     5.500 us | } /* sys_read */

[+] Hierarchical self-time and cumulative duration verified!

[*] Testing Latency Threshold Filter (tracing_thresh = 10.0 us)...
[+] Threshold filter caught slow kernel event:  1) *  48.200 us | fib_table_lookup();

[*] All Kernel Function Graph Tracer test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`IndexError: pop from empty list`**:
   - *Cause*: Calling `graph_return()` when `shadow_stack` is empty (mismatched entry/return calls).
   - *Fix*: Always verify `if not self.shadow_stack: return None` before popping.
2. **`ValueError: Negative self-time`**:
   - *Cause*: Inaccurate float rounding causing child durations to slightly exceed total duration.
   - *Fix*: Use `max(0.0, duration_us - frame.child_durations_us)` to prevent floating-point underflow.
3. **`AssertionError: Duration >= 10us must be flagged with '*'`**:
   - *Cause*: Formatting threshold logic using strict inequality (`> 10.0`) instead of `>= 10.0`.
   - *Fix*: Align latency flags with ftrace conventions: `*` for $\ge 10\mu s$, `!` for $\ge 100\mu s$.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Ring Buffer Overrun Simulator**: Model a circular ring buffer with a fixed byte capacity (e.g. 64 KiB) and simulate event dropping when events arrive faster than user space can consume them.
2. **Challenge 2: Multi-CPU Event Interleaver**: Extend the engine to interleave trace events across 4 simulated CPU cores sorted by event timestamp.
3. **Challenge 3: Regex Subsystem Filter**: Add a `set_ftrace_filter` method supporting glob matching (e.g. `vfs_*` or `tcp_*`) so only matching functions enter the shadow stack.

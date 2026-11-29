# Day 61: PID Namespace Hierarchy & Virtualization

## 1. What Are We Building & Why Does It Matter?
In standard Linux systems, process identifiers (PIDs) are allocated from a single global kernel counter. If an application crashes or runs out of resources, an administrator can view all processes across the entire machine. In a multi-tenant cloud environment or containerized architecture, allowing untrusted workloads to see, inspect, or signal host processes poses a severe security risk.

The PID namespace (`CLONE_NEWPID`) virtualizes the process table. When a container is launched inside a new PID namespace, its primary process is assigned **PID 1** (acting as the localized `init` or `child_reaper`), completely isolated from host processes.

Furthermore, PID namespaces are hierarchical: a process possesses a PID inside its own namespace, plus corresponding PIDs in each parent namespace up to the host root. If PID 1 inside a namespace terminates, the kernel automatically delivers `SIGKILL` to every other process inside that namespace. In this lab, we implement an exact simulator of hierarchical PID virtualization and cascading termination in pure Python.

## 2. Python Concepts for Beginners
Here are the foundational Python programming techniques used in this project:

- **Object-Oriented Trees**:
  Namespaces form a parent-child tree. We model this by giving each `PidNamespace` a reference to its `parent` and a list of `children_namespaces`:
  ```python
  class PidNamespace:
      def __init__(self, level: int, parent=None):
          self.level = level
          self.parent = parent
          self.processes = {}
  ```
- **Dataclasses for State Encapsulation**:
  Python's `@dataclass` decorator generates clean `__init__` and `__repr__` methods automatically:
  ```python
  from dataclasses import dataclass
  @dataclass
  class Process:
      name: str
      pid_vector: list
      is_alive: bool = True
  ```
- **Mutable Reference Lists for Counters**:
  Passing an integer inside a single-element list `[1000]` allows functions to mutate the shared counter across multiple namespace calls without global variables:
  ```python
  host_pid = counter[0]
  counter[0] += 1
  ```

## 3. Step-by-Step Code Walkthrough
1. **`Process` Class**: Tracks the process name, its `pid_vector` (mapping its PID at each depth level), and its active execution status (`is_alive`).
2. **`PidNamespace.spawn_process()`**:
   - Assigns the local PID sequentially starting from 1.
   - Designates the first spawned task (`local_pid == 1`) as the `child_reaper`.
   - Records the global host PID and links the process into the namespace dictionary.
3. **`PidNamespace.get_visible_pids()`**: Returns a sorted list of local PIDs that are currently active, filtering out terminated processes and hiding parent host processes.
4. **`PidNamespace.kill_process()`**:
   - Marks the target process as terminated (`is_alive = False`).
   - If `local_pid == 1` is terminated, it executes the kernel cascading termination rule, killing every other process in that namespace.

## 4. How to Run & Expected Output
Execute the simulator script directly from your terminal:
```bash
python code/day-61/pid_namespace_tree_simulator.py
```

Expected terminal output:
```text
=================================================================
Testing Day 61: PID Namespace Tree Simulator
=================================================================
[PASS] Host root namespace initialized. Visible PIDs: [1, 1000]
[PASS] Container PID 1 (local PID 1) maps to Host PID 1001.
[PASS] Container isolated view confirmed: [1, 2, 3]
[PASS] Terminating normal worker PID 2 left container PID 1 and 3 running.
[PASS] Terminating container PID 1 triggered cascading SIGKILL across all tasks.

ALL DAY 61 PID NAMESPACE TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **`IndexError: list index out of range` on PID Vector**:
  *Cause*: Attempting to access `pid_vector[level]` when the vector was initialized with insufficient depth slots.
  *Fix*: Initialize the vector with `[0] * (self.level + 1)` so all levels from 0 to current are pre-allocated.
- **Dangling Terminated Processes in Views**:
  *Cause*: Forgetting to filter out processes where `is_alive is False`.
  *Fix*: Ensure list comprehensions explicitly check `if p.is_alive`.
- **Failure to Cascade on PID 1**:
  *Cause*: Checking `proc.pid_vector[0] == 1` instead of `local_pid == 1`.
  *Fix*: In nested namespaces, the child reaper is always local PID 1, even though its host PID might be 1001.

## 6. Beginner Exercises & Challenges
1. **Multi-Level Nesting**: Extend the test suite to spawn a Level 2 container inside the Level 1 container and verify that PID 1 inside Level 2 translates to three distinct PIDs across the hierarchy.
2. **Orphan Re-Parenting**: When a non-PID 1 process forks a child and then terminates, implement re-parenting so the orphan process is adopted by the namespace's `child_reaper`.
3. **Namespace Signal Permissions**: Write a function `can_signal(caller, target)` that returns `True` if and only if the caller resides in the same namespace or an ancestor namespace of the target.

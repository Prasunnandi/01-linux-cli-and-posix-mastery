# Day 68: OverlayFS Whiteout & Copy-on-Write Simulator

## 1. What Are We Building & Why Does It Matter?
Container images (like Ubuntu or Alpine on Docker Hub) consist of multiple immutable, read-only tarball layers. When starting 50 containers from the same image, duplicating 2GB of filesystem blocks for each instance would consume 100GB of storage and waste minutes of CPU I/O time.

The Linux kernel solves this via **OverlayFS**—a union filesystem that merges multiple directory trees into a single unified mount point:
- **`lowerdir`**: One or more read-only base image layers.
- **`upperdir`**: A single read-write layer where container modifications are stored.
- **`workdir`**: A private directory on the same filesystem as upperdir, used for atomic staging.
- **`merged`**: The composite directory presented to the container process.

When a file in `lowerdir` is modified, OverlayFS executes **Copy-on-Write (CoW)**: the file is copied into `upperdir` before changes are applied, leaving the lower layer completely untouched. When a file in `lowerdir` is deleted, OverlayFS cannot delete the read-only file; instead, it creates a special **whiteout device (`char 0:0`)** in `upperdir` that masks the file from the merged view. In this lab, we build an exact OverlayFS engine and whiteout masking simulator in pure Python.

## 2. Python Concepts for Beginners
Here are the essential Python techniques used in this project:

- **Dictionary-Based Inode Tables**:
  Representing filesystem layers as dictionaries mapping paths to `OverlayEntry` objects:
  ```python
  self.upper_layer: dict[str, OverlayEntry] = {}
  ```
- **Sentinel Flags for Kernel Whiteout Nodes**:
  Modeling `char 0:0` device nodes with boolean flags (`is_whiteout = True`).
- **Set Operations for Directory Merging**:
  Using Python `set` operations to compute visible entries while filtering out masked whiteouts:
  ```python
  visible = set(upper.keys()) | set(lower.keys()) - masked_whiteouts
  ```
- **Multi-Layer Precedence Lookup**:
  Iterating sequentially through layers from highest priority (upper) down through lower layers:
  ```python
  for lower in self.lower_layers:
      if path in lower:
          return lower[path]
  ```

## 3. Step-by-Step Code Walkthrough
1. **`OverlayEntry` Dataclass**: Captures filename, text content, directory flag, and `is_whiteout` indicator.
2. **`OverlayFsEngine` Class**:
   - `lookup()`: Searches `upperdir` first; if an entry is a whiteout, returns `None` immediately. Otherwise searches `lower_layers` in top-to-bottom priority order.
   - `write_file()`: Implements Copy-on-Write by storing the new or modified file exclusively in `upper_layer`.
   - `delete_file()`: If a file exists in `lowerdir`, generates an `OverlayEntry(is_whiteout=True)` in `upper_layer` to mask it.
   - `list_merged_dir()`: Consolidates entries across all layers, suppressing masked files.

## 4. How to Run & Expected Output
Run the unit test script directly from your terminal:
```bash
python code/day-68/overlayfs_whiteout_and_cow_simulator.py
```

Expected terminal output:
```text
=================================================================
Testing Day 68: OverlayFS Whiteout & Copy-on-Write Simulator
=================================================================
[PASS] Initial merged view correctly reflects lower layer content.
[PASS] Copy-on-Write (CoW) verified: Upper layer modified, lower layer immutable.
[PASS] New file created exclusively in upper layer.
[PASS] Whiteout (char 0:0) successfully masked lower layer file from merged view.

ALL DAY 68 OVERLAYFS TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **Accidental Mutation of Lower Layer**:
  *Cause*: Modifying the dictionary entry inside `self.lower_layers` directly during a write.
  *Fix*: Writes must create new entries exclusively inside `self.upper_layer`.
- **Deleted File Reappearing in Merged View**:
  *Cause*: Forgetting to record a whiteout entry when deleting a file present in `lowerdir`.
  *Fix*: When `path in lower_layers`, insert an entry with `is_whiteout = True` into `upper_layer`.
- **`KeyError` during Layer Traversal**:
  *Cause*: Accessing dictionary keys without checking membership.
  *Fix*: Use `path in layer` checks or `.get()` calls.
- **Ghost Files after Layer Reordering**:
  *Cause*: Changing the order of `lower_layers` without updating the merged index.
  *Fix*: Always maintain lower layers in strictly descending priority order.

## 6. Beginner Exercises & Challenges
1. **Multi-Lower Stacking**: Extend `OverlayFsEngine` to support a list of 5 stacked lower layers (`lowerdir=l5:l4:l3:l2:l1`) with correct precedence.
2. **Opaque Directory Marker**: Implement the `trusted.overlay.opaque` extended attribute to hide all lower directory contents when an entire folder is deleted.
3. **Storage Quota Accounting**: Implement a helper that computes the exact disk bytes consumed by `upperdir` versus the deduplicated bytes shared across `lowerdir`.
4. **Hardlink Preservation Simulator**: Add inode number tracking to preserve POSIX hardlink semantics across Copy-on-Write operations.

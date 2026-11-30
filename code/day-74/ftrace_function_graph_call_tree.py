"""
Kernel Function Graph Tracer & ftrace Simulator
Pure Python standard library implementation modeling Linux ftrace function_graph tracing,
shadow return stack management, self-time calculation, and latency threshold filtering.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class ShadowStackFrame:
    func_name: str
    entry_time_us: float
    depth: int
    child_durations_us: float = 0.0


@dataclass
class GraphTraceEvent:
    cpu_id: int
    func_name: str
    depth: int
    duration_us: float
    self_time_us: float
    is_leaf: bool = False


class FtraceFunctionGraphEngine:
    """Simulates the Linux kernel ftrace function_graph tracer."""

    def __init__(self, max_graph_depth: int = 16, latency_thresh_us: float = 0.0):
        self.max_graph_depth = max_graph_depth
        self.latency_thresh_us = latency_thresh_us
        self.shadow_stack: List[ShadowStackFrame] = []
        self.recorded_events: List[GraphTraceEvent] = []
        self.rendered_output_lines: List[str] = []

    def graph_entry(self, cpu_id: int, func_name: str, timestamp_us: float):
        """Simulates function entry: pushes return address onto task ret_stack."""
        depth = len(self.shadow_stack)
        if depth >= self.max_graph_depth:
            # Over max depth, drop event
            return

        frame = ShadowStackFrame(
            func_name=func_name,
            entry_time_us=timestamp_us,
            depth=depth
        )
        self.shadow_stack.append(frame)

    def graph_return(self, cpu_id: int, timestamp_us: float) -> Optional[GraphTraceEvent]:
        """Simulates function return: pops ret_stack, computes execution duration."""
        if not self.shadow_stack:
            return None

        frame = self.shadow_stack.pop()
        duration_us = timestamp_us - frame.entry_time_us
        self_time_us = max(0.0, duration_us - frame.child_durations_us)

        # Notify parent frame of child duration
        if self.shadow_stack:
            self.shadow_stack[-1].child_durations_us += duration_us

        # Apply latency threshold filter (discard sub-threshold fast events)
        if duration_us < self.latency_thresh_us:
            return None

        is_leaf = (frame.child_durations_us == 0.0)
        event = GraphTraceEvent(
            cpu_id=cpu_id,
            func_name=frame.func_name,
            depth=frame.depth,
            duration_us=round(duration_us, 3),
            self_time_us=round(self_time_us, 3),
            is_leaf=is_leaf
        )
        self.recorded_events.append(event)
        self._format_event(event)
        return event

    def _format_event(self, event: GraphTraceEvent):
        """Formats event matching ftrace function_graph ASCII layout."""
        indent = "  " * event.depth
        flag = "  "
        if event.duration_us >= 100.0:
            flag = "! "  # Exceeds 100us
        elif event.duration_us >= 10.0:
            flag = "* "  # Exceeds 10us

        time_str = f"{event.duration_us:7.3f} us"
        if event.is_leaf:
            line = f" {event.cpu_id}) {flag}{time_str} | {indent}{event.func_name}();"
        else:
            line = f" {event.cpu_id}) {flag}{time_str} | {indent}}} /* {event.func_name} */"
        self.rendered_output_lines.append(line)

    def render_trace(self) -> str:
        """Returns the full rendered ftrace log output."""
        return "\n".join(self.rendered_output_lines)


def main():
    print("[+] Initializing Kernel Function Graph Tracer Simulator...")

    # Scenario 1: Unfiltered function graph tracing
    engine = FtraceFunctionGraphEngine(max_graph_depth=8, latency_thresh_us=0.0)

    # Simulate VFS read execution path
    # sys_read()
    #   -> vfs_read()
    #       -> ext4_file_read_iter()
    #           -> generic_file_read_iter() [leaf]
    engine.graph_entry(cpu_id=2, func_name="sys_read", timestamp_us=100.0)
    engine.graph_entry(cpu_id=2, func_name="vfs_read", timestamp_us=100.2)
    engine.graph_entry(cpu_id=2, func_name="ext4_file_read_iter", timestamp_us=100.5)
    engine.graph_entry(cpu_id=2, func_name="generic_file_read_iter", timestamp_us=101.0)

    # Return from generic_file_read_iter (duration: 1.2us)
    engine.graph_return(cpu_id=2, timestamp_us=102.2)

    # Return from ext4_file_read_iter (duration: 3.0us)
    engine.graph_return(cpu_id=2, timestamp_us=103.5)

    # Return from vfs_read (duration: 4.5us)
    engine.graph_return(cpu_id=2, timestamp_us=104.7)

    # Return from sys_read (duration: 5.5us)
    engine.graph_return(cpu_id=2, timestamp_us=105.5)

    print("\n=== Simulated ftrace function_graph Output ===")
    rendered = engine.render_trace()
    print(rendered)

    assert len(engine.recorded_events) == 4, "All 4 functions must be recorded"
    leaf_event = engine.recorded_events[0]
    assert leaf_event.func_name == "generic_file_read_iter"
    assert leaf_event.is_leaf is True
    assert leaf_event.duration_us == 1.2

    root_event = engine.recorded_events[-1]
    assert root_event.func_name == "sys_read"
    assert root_event.duration_us == 5.5
    # Self-time: total 5.5us minus child vfs_read 4.5us = 1.0us
    assert root_event.self_time_us == 1.0
    print("\n[+] Hierarchical self-time and cumulative duration verified!")

    # Scenario 2: Latency Threshold Filtering (tracing_thresh = 10.0 us)
    print("\n[*] Testing Latency Threshold Filter (tracing_thresh = 10.0 us)...")
    filter_engine = FtraceFunctionGraphEngine(latency_thresh_us=10.0)

    # Function A: Fast execution (2.0 us) -> Discarded
    filter_engine.graph_entry(cpu_id=1, func_name="fast_crypto_hash", timestamp_us=200.0)
    res_fast = filter_engine.graph_return(cpu_id=1, timestamp_us=202.0)
    assert res_fast is None, "Fast event (<10us) must be discarded by threshold filter"

    # Function B: Slow execution (48.2 us) -> Recorded with flag '*'
    filter_engine.graph_entry(cpu_id=1, func_name="fib_table_lookup", timestamp_us=200.0)
    res_slow = filter_engine.graph_return(cpu_id=1, timestamp_us=248.2)
    assert res_slow is not None, "Slow event (>=10us) must be captured"
    assert res_slow.duration_us == 48.2

    print(f"[+] Threshold filter caught slow kernel event: {filter_engine.render_trace()}")
    assert "*" in filter_engine.rendered_output_lines[0], "Duration >= 10us must be flagged with '*'"

    print("\n[*] All Kernel Function Graph Tracer test assertions passed successfully!")


if __name__ == "__main__":
    main()

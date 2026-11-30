"""
BCC Event Tracer & System Telemetry Simulator
Pure Python standard library implementation modeling BCC tools:
execsnoop (process storm detection), opensnoop (file I/O latency), and biosnoop (queue vs service time).
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class ExecEvent:
    timestamp_s: float
    comm: str
    pid: int
    ppid: int
    return_code: int
    args: List[str]


@dataclass
class OpenEvent:
    timestamp_s: float
    comm: str
    pid: int
    fd: int
    error_code: int
    path: str
    latency_us: float


@dataclass
class BioEvent:
    timestamp_s: float
    comm: str
    pid: int
    disk_name: str
    is_write: bool
    sector: int
    byte_count: int
    queue_time_us: float
    service_time_us: float

    @property
    def total_latency_us(self) -> float:
        return self.queue_time_us + self.service_time_us


class BccTracerEngine:
    """Simulates the eBPF/BCC event collection and telemetry aggregation engine."""

    def __init__(self):
        self.exec_events: List[ExecEvent] = []
        self.open_events: List[OpenEvent] = []
        self.bio_events: List[BioEvent] = []

    def record_exec(self, ts: float, comm: str, pid: int, ppid: int, ret: int, args: List[str]):
        """Records an execve tracepoint event (execsnoop)."""
        self.exec_events.append(ExecEvent(ts, comm, pid, ppid, ret, args))

    def record_open(self, ts: float, comm: str, pid: int, fd: int, err: int, path: str, lat_us: float):
        """Records an openat tracepoint event (opensnoop)."""
        self.open_events.append(OpenEvent(ts, comm, pid, fd, err, path, lat_us))

    def record_bio(
        self,
        ts: float,
        comm: str,
        pid: int,
        disk: str,
        is_write: bool,
        sector: int,
        bytes_len: int,
        queue_us: float,
        service_us: float
    ):
        """Records a block I/O completion event (biosnoop)."""
        self.bio_events.append(BioEvent(ts, comm, pid, disk, is_write, sector, bytes_len, queue_us, service_us))

    def detect_process_storms(self, threshold_rate: float = 50.0) -> List[Tuple[int, int, str]]:
        """
        Analyzes execsnoop events to detect runaway process storms.
        Returns list of (ppid, exec_count, sample_comm).
        """
        ppid_counts: Dict[int, List[ExecEvent]] = {}
        for ev in self.exec_events:
            if ev.ppid not in ppid_counts:
                ppid_counts[ev.ppid] = []
            ppid_counts[ev.ppid].append(ev)

        findings = []
        for ppid, events in ppid_counts.items():
            if len(events) >= threshold_rate:
                sample_comm = events[0].comm
                findings.append((ppid, len(events), sample_comm))
        return findings

    def calculate_storage_queue_depth(self, arrival_rate_iops: float) -> float:
        """Calculates average storage queue depth using Little's Law: L = lambda * W."""
        if not self.bio_events:
            return 0.0
        avg_total_sec = sum(ev.total_latency_us for ev in self.bio_events) / (len(self.bio_events) * 1_000_000.0)
        return arrival_rate_iops * avg_total_sec

    def generate_biosnoop_report(self) -> List[str]:
        """Formats block I/O events, flagging latency outliers (>= 10 ms)."""
        lines = [
            f"{'TIME(s)':<8} {'COMM':<12} {'PID':<6} {'DISK':<8} {'T':<3} {'SECTOR':<10} {'BYTES':<7} {'QUE(ms)':>8} {'LAT(ms)':>8}",
            "-" * 78
        ]
        for b in self.bio_events:
            t = "W" if b.is_write else "R"
            que_ms = b.queue_time_us / 1000.0
            lat_ms = b.service_time_us / 1000.0
            flag = "*" if b.total_latency_us >= 10000.0 else " "
            lines.append(
                f"{b.timestamp_s:<8.2f} {b.comm:<12} {b.pid:<6} {b.disk_name:<8} {t:<3} "
                f"{b.sector:<10} {b.byte_count:<7} {que_ms:>7.2f} {lat_ms:>7.2f} {flag}"
            )
        return lines


def main():
    print("[+] Initializing BCC Event Tracer Simulator (execsnoop, opensnoop, biosnoop)...")
    tracer = BccTracerEngine()

    # 1. Simulate execsnoop events (Simulate a rogue cron job spawning 60 processes in 1 second)
    parent_cron_pid = 9100
    for i in range(60):
        tracer.record_exec(
            ts=100.0 + (i * 0.01),
            comm="grep",
            pid=20000 + i,
            ppid=parent_cron_pid,
            ret=0,
            args=["grep", "-i", "error", "/var/log/app.log"]
        )

    storms = tracer.detect_process_storms(threshold_rate=50.0)
    assert len(storms) == 1, "Must detect exactly 1 runaway process storm"
    ppid, count, comm = storms[0]
    assert ppid == parent_cron_pid
    assert count == 60
    print(f"[+] execsnoop: Caught process storm! PPID {ppid} spawned {count} processes ({comm}).")

    # 2. Simulate opensnoop events (Detect configuration lookup failure)
    tracer.record_open(101.0, "nginx", 8810, fd=3, err=0, path="/etc/nginx/nginx.conf", lat_us=15.0)
    tracer.record_open(101.1, "nginx", 8810, fd=-1, err=2, path="/etc/nginx/ssl/cert.pem", lat_us=8.0)

    failed_opens = [ev for ev in tracer.open_events if ev.error_code != 0]
    assert len(failed_opens) == 1, "Must detect 1 failed file open"
    assert failed_opens[0].path == "/etc/nginx/ssl/cert.pem"
    assert failed_opens[0].error_code == 2  # ENOENT
    print(f"[+] opensnoop: Caught failed open on '{failed_opens[0].path}' (errno={failed_opens[0].error_code}).")

    # 3. Simulate biosnoop events (Detect disk hardware latency spike)
    tracer.record_bio(102.0, "postgres", 4500, "nvme0n1", is_write=True, sector=12000, bytes_len=4096, queue_us=10.0, service_us=120.0)
    tracer.record_bio(102.1, "postgres", 4500, "nvme0n1", is_write=True, sector=12008, bytes_len=4096, queue_us=15.0, service_us=45000.0) # 45 ms stall!

    report_lines = tracer.generate_biosnoop_report()
    print("\n=== Simulated biosnoop Telemetry Report ===")
    for line in report_lines:
        print(line)

    # Validate Little's Law calculation
    # Average total latency: (130us + 45015us) / 2 = 22572.5us = 0.0225725 seconds
    # If arrival rate is 1000 IOPS, queue depth L = 1000 * 0.0225725 = 22.57
    queue_depth = tracer.calculate_storage_queue_depth(arrival_rate_iops=1000.0)
    print(f"\n[*] Little's Law Queue Depth at 1,000 IOPS: {queue_depth:.2f} concurrent requests")
    assert 22.0 < queue_depth < 23.0

    print("\n[*] All BCC Event Tracer test assertions passed successfully!")


if __name__ == "__main__":
    main()

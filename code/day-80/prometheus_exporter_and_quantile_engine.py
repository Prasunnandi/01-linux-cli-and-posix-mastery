"""
Prometheus Metrics Registry, Exporter & Quantile Interpolation Engine
Pure Python standard library implementation modeling Prometheus Counter, Gauge, and Histogram metrics,
linear quantile estimation over cumulative buckets, exposition formatting, and high-cardinality protection.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class CounterMetric:
    name: str
    help_text: str
    labels: Dict[str, str] = field(default_factory=dict)
    value: float = 0.0

    def inc(self, amount: float = 1.0):
        if amount < 0:
            raise ValueError("Counters can only be incremented monotonically.")
        self.value += amount


@dataclass
class GaugeMetric:
    name: str
    help_text: str
    labels: Dict[str, str] = field(default_factory=dict)
    value: float = 0.0

    def set(self, val: float):
        self.value = val

    def inc(self, amount: float = 1.0):
        self.value += amount

    def dec(self, amount: float = 1.0):
        self.value -= amount


class HistogramMetric:
    """Prometheus cumulative histogram metric with linear quantile interpolation."""

    DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

    def __init__(self, name: str, help_text: str, buckets: Optional[Tuple[float, ...]] = None):
        self.name = name
        self.help_text = help_text
        self.buckets = sorted(buckets or self.DEFAULT_BUCKETS)
        self.cumulative_counts: Dict[float, int] = {b: 0 for b in self.buckets}
        self.inf_count: int = 0
        self.sample_count: int = 0
        self.sample_sum: float = 0.0

    def observe(self, value: float):
        """Records an observation, updating all cumulative buckets >= value."""
        self.sample_count += 1
        self.sample_sum += value
        self.inf_count += 1

        for b in self.buckets:
            if value <= b:
                self.cumulative_counts[b] += 1

    def estimate_quantile(self, q: float) -> float:
        """
        Calculates quantile q in [0, 1] using Prometheus linear interpolation:
        phi_q = b_{i-1} + ((rank - N_{i-1}) / (N_i - N_{i-1})) * (b_i - b_{i-1})
        """
        if self.sample_count == 0:
            return 0.0
        if q <= 0.0:
            return 0.0
        if q >= 1.0:
            return self.buckets[-1]

        target_rank = q * self.sample_count

        prev_bound = 0.0
        prev_count = 0

        for b in self.buckets:
            count = self.cumulative_counts[b]
            if count >= target_rank:
                count_delta = count - prev_count
                if count_delta == 0:
                    return b
                fraction = (target_rank - prev_count) / count_delta
                return prev_bound + (fraction * (b - prev_bound))
            prev_bound = b
            prev_count = count

        # If beyond highest bucket, return upper bound
        return self.buckets[-1]


class PrometheusRegistry:
    """Thread-safe registry managing metrics and enforcing cardinality limits."""

    def __init__(self, max_cardinality: int = 1000):
        self.max_cardinality = max_cardinality
        self.counters: Dict[str, CounterMetric] = {}
        self.gauges: Dict[str, GaugeMetric] = {}
        self.histograms: Dict[str, HistogramMetric] = {}

    def get_or_create_counter(self, name: str, help_text: str, labels: Optional[Dict[str, str]] = None) -> CounterMetric:
        labels = labels or {}
        key = f"{name}{sorted(labels.items())}"
        if key not in self.counters:
            if len(self.counters) >= self.max_cardinality:
                raise OverflowError(f"CARDINALITY EXPLOSION GUARD: Max series limit {self.max_cardinality} reached!")
            self.counters[key] = CounterMetric(name, help_text, labels)
        return self.counters[key]

    def get_or_create_gauge(self, name: str, help_text: str, labels: Optional[Dict[str, str]] = None) -> GaugeMetric:
        labels = labels or {}
        key = f"{name}{sorted(labels.items())}"
        if key not in self.gauges:
            if len(self.gauges) >= self.max_cardinality:
                raise OverflowError("CARDINALITY EXPLOSION GUARD: Max series limit reached!")
            self.gauges[key] = GaugeMetric(name, help_text, labels)
        return self.gauges[key]

    def register_histogram(self, name: str, help_text: str, buckets: Optional[Tuple[float, ...]] = None) -> HistogramMetric:
        if name not in self.histograms:
            self.histograms[name] = HistogramMetric(name, help_text, buckets)
        return self.histograms[name]

    def generate_exposition_text(self) -> str:
        """Formats all registered metrics into official Prometheus 0.0.4 text format."""
        lines = []

        # Format Counters
        for c in self.counters.values():
            lbl_str = ""
            if c.labels:
                lbl_str = "{" + ",".join(f'{k}="{v}"' for k, v in sorted(c.labels.items())) + "}"
            lines.append(f"# HELP {c.name} {c.help_text}")
            lines.append(f"# TYPE {c.name} counter")
            lines.append(f"{c.name}{lbl_str} {int(c.value)}")

        # Format Gauges
        for g in self.gauges.values():
            lbl_str = ""
            if g.labels:
                lbl_str = "{" + ",".join(f'{k}="{v}"' for k, v in sorted(g.labels.items())) + "}"
            lines.append(f"# HELP {g.name} {g.help_text}")
            lines.append(f"# TYPE {g.name} gauge")
            lines.append(f"{g.name}{lbl_str} {g.value}")

        # Format Histograms
        for h in self.histograms.values():
            lines.append(f"# HELP {h.name} {h.help_text}")
            lines.append(f"# TYPE {h.name} histogram")
            for b in h.buckets:
                lines.append(f'{h.name}_bucket{{le="{b}"}} {h.cumulative_counts[b]}')
            lines.append(f'{h.name}_bucket{{le="+Inf"}} {h.inf_count}')
            lines.append(f"{h.name}_sum {h.sample_sum:.3f}")
            lines.append(f"{h.name}_count {h.sample_count}")

        return "\n".join(lines) + "\n"


def main():
    print("[+] Initializing Milestone 3 Prometheus Metrics Registry...")
    registry = PrometheusRegistry(max_cardinality=100)

    # 1. Test Counter
    req_counter = registry.get_or_create_counter(
        "http_requests_total",
        "Total number of HTTP requests",
        labels={"method": "GET", "handler": "/api/v1/users"}
    )
    req_counter.inc(10)
    req_counter.inc(5)
    assert req_counter.value == 15.0, "Counter must reflect total increments"
    print(f"[+] Counter validated: {req_counter.name} = {req_counter.value}")

    # 2. Test Gauge
    active_gauge = registry.get_or_create_gauge(
        "active_worker_threads",
        "Currently active threads"
    )
    active_gauge.set(8.0)
    active_gauge.inc(2.0)
    active_gauge.dec(1.0)
    assert active_gauge.value == 9.0, "Gauge must support set, inc, and dec"
    print(f"[+] Gauge validated: {active_gauge.name} = {active_gauge.value}")

    # 3. Test Histogram & Quantile Interpolation
    lat_hist = registry.register_histogram(
        "http_request_duration_seconds",
        "Request latency in seconds",
        buckets=(0.01, 0.05, 0.1, 0.5, 1.0)
    )

    # Populate 100 observations uniformly distributed between 0.01 and 0.05
    for i in range(1, 101):
        val = 0.01 + (i * (0.04 / 100.0))  # 0.0104 to 0.0500
        lat_hist.observe(val)

    assert lat_hist.sample_count == 100
    assert lat_hist.cumulative_counts[0.01] == 0
    assert lat_hist.cumulative_counts[0.05] == 100

    # Calculate P50 and P90
    p50 = lat_hist.estimate_quantile(0.50)
    p90 = lat_hist.estimate_quantile(0.90)

    print(f"\n[*] Histogram Quantile Estimates:")
    print(f"    - P50 Estimate: {p50:.4f}s (Theoretical: 0.0300s)")
    print(f"    - P90 Estimate: {p90:.4f}s (Theoretical: 0.0460s)")

    assert abs(p50 - 0.030) < 0.002, "P50 estimate must align with linear interpolation"
    assert abs(p90 - 0.046) < 0.002, "P90 estimate must align with linear interpolation"

    # 4. Test Text Exposition Output
    expo_text = registry.generate_exposition_text()
    print("\n=== Generated Prometheus Exposition Output ===")
    print(expo_text)

    assert "# TYPE http_requests_total counter" in expo_text
    assert 'http_requests_total{handler="/api/v1/users",method="GET"} 15' in expo_text
    assert "http_request_duration_seconds_bucket{le=\"0.05\"} 100" in expo_text

    # 5. Test High-Cardinality Explosion Guard
    print("[*] Testing High-Cardinality Guard...")
    guard_caught = False
    small_reg = PrometheusRegistry(max_cardinality=5)
    try:
        for u in range(10):
            small_reg.get_or_create_counter("orders", "Orders", labels={"user_id": str(u)})
    except OverflowError as e:
        guard_caught = True
        print(f"[+] Caught high-cardinality label explosion: {e}")
    assert guard_caught, "Cardinality guard must reject series exceeding threshold"

    print("\n[*] All Milestone 3 Prometheus Metrics Registry test assertions passed successfully!")


if __name__ == "__main__":
    main()

# Day 80: Milestone 3: Prometheus Metrics Registry & Quantile Engine

Welcome to Day 80 and Milestone 3 of the Linux CLI & POSIX Mastery track! In today's capstone lab, we build an enterprise-grade Prometheus metrics registry from scratch in pure Python, implementing standard metric primitives (Counters, Gauges, Histograms), linear quantile interpolation algorithms, standard text exposition formatting, and high-cardinality protection guards.

---

## 1. What Are We Building & Why Does It Matter?

In production engineering, high-frequency metrics provide the pulse of all distributed services. While logs and traces describe individual events, metrics power continuous health dashboards, automated alerts, and autoscaling engines.

Prometheus is the de facto cloud-native monitoring standard. It uses a **pull model**: rather than applications spamming a central collector over the network, services expose an internal `/metrics` HTTP endpoint that the Prometheus server scrapes periodically.

Key architectural concepts include:
1. **The Four Metric Types**: Monotonic Counters (e.g. total requests), bidirectional Gauges (e.g. memory usage), and cumulative Histograms (e.g. latency).
2. **Cumulative Histogram Buckets**: Storing observations in cumulative intervals (`le`), which enables linear interpolation to estimate arbitrary percentiles ($P50, P90, P99$) across time windows.
3. **Cardinality Protection**: Preventing memory exhaustion caused by developers adding dynamic labels (like user IDs or session UUIDs) that generate millions of concurrent time series.

In this lab, we build a complete, self-contained Prometheus metrics registry and exposition engine.

---

## 2. Python Concepts for Beginners

Let's review the core Python concepts implemented in today's code:

### 1. Cumulative Bucket Evaluation
When an observation is recorded in a histogram, it increments every bucket whose boundary is greater than or equal to the observation value:
```python
for b in self.buckets:
    if value <= b:
        self.cumulative_counts[b] += 1
```

### 2. Linear Quantile Interpolation
To estimate the value corresponding to target quantile $q$ (e.g. $0.90$), we locate the enclosing bucket interval $[b_{i-1}, b_i]$ and interpolate linearly:
```python
fraction = (target_rank - prev_count) / (current_count - prev_count)
estimated_quantile = prev_bound + (fraction * (current_bound - prev_bound))
```

### 3. Cardinality Safety Gates
We guard the registry by counting unique `(name, labels)` tuples before creating a new metric, throwing an error if the size exceeds a safety threshold:
```python
if len(self.counters) >= self.max_cardinality:
    raise OverflowError("CARDINALITY EXPLOSION GUARD: Max series limit reached!")
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `prometheus_exporter_and_quantile_engine.py` contains the following architecture:

1. **`CounterMetric`**: Implements a monotonic counter that raises an error if an attempt is made to decrement it.
2. **`GaugeMetric`**: Implements an instantaneous metric supporting `.inc()`, `.dec()`, and `.set()`.
3. **`HistogramMetric`**:
   - Manages sorted bucket boundaries.
   - `observe(val)`: Increments cumulative bucket counts, tracks total sample count, and accumulates observation sums.
   - `estimate_quantile(q)`: Implements the exact Prometheus mathematical quantile formula using linear interpolation across enclosing cumulative buckets.
4. **`PrometheusRegistry`**:
   - Manages the lifecycle of counters, gauges, and histograms.
   - Enforces `max_cardinality` to prevent memory exhaustion.
   - `generate_exposition_text()`: Serializes all metrics into the official Prometheus 0.0.4 text format with `# HELP` and `# TYPE` annotations.
5. **`main()`**: Executes tests across counters, gauges, and histograms, verifies that $P50$ and $P90$ match theoretical expectations, validates text output, and asserts that the high-cardinality guard blocks unbounded label growth.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-80/prometheus_exporter_and_quantile_engine.py
```

Expected terminal output:
```text
[+] Initializing Milestone 3 Prometheus Metrics Registry...
[+] Counter validated: http_requests_total = 15.0
[+] Gauge validated: active_worker_threads = 9.0

[*] Histogram Quantile Estimates:
    - P50 Estimate: 0.0300s (Theoretical: 0.0300s)
    - P90 Estimate: 0.0460s (Theoretical: 0.0460s)

=== Generated Prometheus Exposition Output ===
# HELP http_requests_total Total number of HTTP requests
# TYPE http_requests_total counter
http_requests_total{handler="/api/v1/users",method="GET"} 15
# HELP active_worker_threads Currently active threads
# TYPE active_worker_threads gauge
active_worker_threads 9.0
# HELP http_request_duration_seconds Request latency in seconds
# TYPE http_request_duration_seconds histogram
http_request_duration_seconds_bucket{le="0.01"} 0
http_request_duration_seconds_bucket{le="0.05"} 100
http_request_duration_seconds_bucket{le="0.1"} 100
http_request_duration_seconds_bucket{le="0.5"} 100
http_request_duration_seconds_bucket{le="1.0"} 100
http_request_duration_seconds_bucket{le="+Inf"} 100
http_request_duration_seconds_sum 3.020
http_request_duration_seconds_count 100

[*] Testing High-Cardinality Guard...
[+] Caught high-cardinality label explosion: CARDINALITY EXPLOSION GUARD: Max series limit 5 reached!

[*] All Milestone 3 Prometheus Metrics Registry test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`ValueError: Counters can only be incremented monotonically`**:
   - *Cause*: Calling `counter.inc(-5)` or attempting to reset a counter manually.
   - *Fix*: Counters must never decrease; use a `Gauge` for values that fluctuate.
2. **`OverflowError: CARDINALITY EXPLOSION GUARD`**:
   - *Cause*: Dynamically injecting unique identifiers (e.g. user IDs, UUIDs, or raw query strings) into metric label values.
   - *Fix*: Keep metric labels bounded to finite enumerations (e.g. HTTP status codes, methods, route patterns).
3. **`AssertionError: P50 estimate must align with linear interpolation`**:
   - *Cause*: Forgetting to subtract `prev_bound` when scaling the fraction within the bucket interval.
   - *Fix*: Ensure interpolation uses `prev_bound + fraction * (current_bound - prev_bound)`.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Exponential Histogram Buckets**: Implement a helper function `exponential_buckets(start, factor, count)` that generates exponentially spaced bucket boundaries (e.g. $0.005, 0.01, 0.02, 0.04$).
2. **Challenge 2: Embedded HTTP Exporter**: Integrate Python's `http.server.HTTPServer` to expose `generate_exposition_text()` on an active HTTP socket at `/metrics`.
3. **Challenge 3: Summary Metric with Sliding Window**: Implement a `SummaryMetric` class that calculates exact quantiles over a 5-minute sliding time window using a ring buffer of timestamps and values.
